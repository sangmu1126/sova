"""Transparent completion only for the registered, idempotent order contract."""

import asyncio
from collections import deque
import ssl
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest

from sova.qualification import order_gateway as gateway
from sova.qualification.http_orders import order_response
from sova.qualification.order_intake import PostgresOrderIntake
from sova.qualification.requests import OrderIntent

TOKEN = "b" * 32
HEADERS = {
    "authorization": "Bearer " + TOKEN, "x-qualification-tenant": "tenant",
    "x-qualification-run": "trial", "idempotency-key": "order-key",
}
ORDER = {"customer": "customer", "amount": "12.34"}
RECEIPT = ORDER | {"idempotency_key": "order-key", "order_id": 7, "result": "confirmed"}


def test_intake_only_gateway_has_no_order_write_route_or_upstream_credential(monkeypatch):
    intake = PostgresOrderIntake(lambda: None, tenant="tenant", run="trial")
    accepted = {"state": "accepted", "acceptance_id": "a" * 32}
    monkeypatch.setattr(intake, "accept", lambda intent: accepted)

    with pytest.raises(ValueError, match="no upstream credential"):
        gateway.order_gateway(bearer_token="c" * 32, intake=intake, client_token=TOKEN,
                              client_customer="customer", tenant="tenant", run="trial")

    app = gateway.order_gateway(intake=intake, client_token=TOKEN, client_customer="customer",
                                tenant="tenant", run="trial")
    with TestClient(app) as client:
        assert client.post("/orders", headers=HEADERS, json=ORDER).status_code == 404
        assert client.post("/order-intake", headers=HEADERS, json=ORDER | {"customer": "other"}).status_code == 403
        response = client.post("/order-intake", headers=HEADERS, json=ORDER)
        assert response.status_code == 202 and response.headers["location"] == "/order-intake/" + "a" * 32


@pytest.fixture
def protocol(monkeypatch):
    monkeypatch.setattr(gateway, "RETRY_INTERVAL_SECONDS", 0)
    replies, requests = deque(), []

    def upstream(request):
        requests.append(request)
        reply = replies.popleft()
        if reply is None:
            raise httpx.ReadTimeout("Ambiguous transport outcome", request=request)
        return reply

    app = gateway.order_gateway("https://active.example.test", ca_file=ssl.get_default_verify_paths().cafile,
                                bearer_token=TOKEN, tenant="tenant", run="trial",
                                transport=httpx.MockTransport(upstream))
    with TestClient(app) as client:
        yield client, replies, requests


def test_lost_response_is_resolved_in_one_client_call(protocol):
    client, pending, requests = protocol
    pending.extend([None, httpx.Response(200, headers={"x-sova-side": "target"}, json=RECEIPT)])
    response = client.post("/orders", headers=HEADERS, json=ORDER)
    assert response.status_code == 200 and response.json() == RECEIPT
    assert response.headers["x-sova-order-waited"] == "true"
    assert [item.method for item in requests] == ["POST", "GET"]
    assert requests[1].url.params["idempotency_key"] == "order-key"


def test_replays_only_after_a_trusted_lookup_404(protocol):
    client, pending, requests = protocol
    pending.extend([httpx.Response(503), httpx.Response(404, headers={"x-sova-side": "target"}),
                    httpx.Response(200, headers={"x-sova-side": "target"}, json=RECEIPT)])
    response = client.post("/orders", headers=HEADERS, json=ORDER)
    assert response.status_code == 200
    assert [item.method for item in requests] == ["POST", "GET", "POST"]
    assert all(item.headers["idempotency-key"] == "order-key" for item in requests)


@pytest.mark.parametrize("reply", [
    httpx.Response(404),
    httpx.Response(302, headers={"location": "https://unregistered.example.test/orders"}),
    httpx.Response(200, headers={"x-sova-side": "source"}, json=RECEIPT | {"customer": "other"}),
])
def test_untrusted_reply_cannot_trigger_a_write_or_grant_a_receipt(protocol, reply):
    client, pending, requests = protocol
    pending.extend([httpx.Response(503), reply])
    assert client.post("/orders", headers=HEADERS, json=ORDER).status_code == 502
    assert [item.method for item in requests] == ["POST", "GET"]


def test_scope_and_ambiguous_input_are_refused_before_any_upstream_call(protocol):
    client, _, requests = protocol
    assert client.post("/orders", json=ORDER).status_code == 401
    assert client.post("/orders", headers=HEADERS | {"x-qualification-run": "other"}, json=ORDER).status_code == 403
    assert client.post("/orders", headers=HEADERS | {"x-qualification-tenant": "other"}, json=ORDER).status_code == 403
    duplicate = list(HEADERS.items()) + [("idempotency-key", "other")]
    assert client.post("/orders", headers=duplicate, json=ORDER).status_code == 422
    assert not requests


def test_long_upstream_retry_hint_does_not_extend_the_request_budget(protocol):
    client, pending, requests = protocol
    pending.append(httpx.Response(503, headers={"retry-after": "60"}))
    assert client.post("/orders", headers=HEADERS, json=ORDER).status_code == 503
    assert [item.method for item in requests] == ["POST"]


@pytest.mark.parametrize("status, malformed", [(200, False), (404, False), (200, True)])
@pytest.mark.parametrize("delay", [0.1, 1.1])
def test_order_attempt_does_not_use_an_upstream_response_delivered_after_its_deadline(
        monkeypatch, status, malformed, delay):
    async def exercise():
        loop = asyncio.get_running_loop()
        real_time = loop.time
        elapsed = 0.0
        monkeypatch.setattr(loop, "time", lambda: real_time() + elapsed)

        async def upstream(_request):
            result = loop.create_future()

            def finish():
                nonlocal elapsed
                elapsed += delay
                data = {"content": b"{"} if malformed else {"json": RECEIPT}
                result.set_result(httpx.Response(status, headers={"x-sova-side": "target"}, **data))

            loop.call_soon(finish)
            return await result

        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            return await order_response(client, "https://active.example.test", bearer_token=TOKEN,
                                        tenant="tenant", run="trial",
                                        intent=OrderIntent("gateway", "customer", "order-key", "12.34"),
                                        method="GET", timeout=1)

    if delay >= 1:
        expected = (503, None, None, None)
    elif malformed:
        expected = (500, None, None, None)
    else:
        expected = (status, "target", RECEIPT if status == 200 else None, None)
    assert asyncio.run(exercise()) == expected


def test_gateway_does_not_confirm_an_order_after_the_request_budget(monkeypatch):
    elapsed = 0.0
    methods = []
    monkeypatch.setattr(gateway, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + elapsed))

    async def upstream(*_args, method, **_kwargs):
        nonlocal elapsed
        methods.append(method)
        elapsed += gateway.DEADLINE_SECONDS + 0.1
        return 200, "target", RECEIPT, None

    monkeypatch.setattr(gateway, "order_response", upstream)
    app = gateway.order_gateway("https://active.example.test", ca_file=ssl.get_default_verify_paths().cafile,
                                bearer_token=TOKEN, tenant="tenant", run="trial")
    with TestClient(app) as client:
        response = client.post("/orders", headers=HEADERS, json=ORDER)
    assert response.status_code == 503 and response.json() == {"error": "order completion not confirmed"}
    assert methods == ["POST"]


def test_shared_outage_has_one_probe_per_interval_while_orders_wait(monkeypatch):
    monkeypatch.setattr(gateway, "RETRY_INTERVAL_SECONDS", 0.04)

    async def exercise():
        stopped = asyncio.Event()
        methods, recovered = [], False

        async def upstream(request):
            if not recovered:
                methods.append(request.method)
                stopped.set()
                return httpx.Response(503)
            if request.method == "GET":
                return httpx.Response(404, headers={"x-sova-side": "target"})
            return httpx.Response(200, headers={"x-sova-side": "target"},
                                  json=RECEIPT | {"idempotency_key": request.headers["idempotency-key"]})

        app = gateway.order_gateway("https://active.example.test", ca_file=ssl.get_default_verify_paths().cafile,
                                    bearer_token=TOKEN, tenant="tenant", run="trial", capacity=32,
                                    transport=httpx.MockTransport(upstream))
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://test-gateway",
        ) as client:
            def order(i):
                return client.post("/orders", headers=HEADERS | {"idempotency-key": f"order-{i}"}, json=ORDER)

            first = asyncio.create_task(order(0))
            await asyncio.wait_for(stopped.wait(), timeout=1)
            await asyncio.sleep(0.01)
            pending = [asyncio.create_task(order(i)) for i in range(1, 17)]
            await asyncio.sleep(0.13)
            recovered = True
            results = await asyncio.wait_for(asyncio.gather(first, *pending), timeout=2)
            assert {response.status_code for response in results} == {200}
            assert {response.json()["idempotency_key"] for response in results} == {f"order-{i}" for i in range(17)}
            assert all(response.headers["x-sova-order-waited"] == "true" for response in results)
        assert methods[0] == "POST" and 1 <= methods[1:].count("GET") <= 4
        assert "POST" not in methods[1:]

    asyncio.run(exercise())


def test_a_late_failure_cannot_reopen_the_outage_after_readback():
    async def exercise():
        window = gateway._UpstreamRetryWindow()
        deadline = time.monotonic() + 2
        first, _, _ = await window.admit(deadline)
        delayed, _, _ = await window.admit(deadline)
        await window.finish(first, probe=False, retry_in=0, recovered=False)
        recovery, probe, _ = await window.admit(deadline)
        assert probe
        await window.finish(recovery, probe=True, retry_in=None, recovered=True)
        await window.finish(delayed, probe=False, retry_in=10, recovered=False)
        _, probe, waited = await window.admit(deadline)
        assert not probe and not waited

    asyncio.run(exercise())


def test_a_local_connection_wait_does_not_consume_the_upstream_attempt(monkeypatch):
    monkeypatch.setattr(gateway, "UPSTREAM_CONNECTIONS", 1)
    monkeypatch.setattr(gateway, "ATTEMPT_SECONDS", 0.2)

    async def exercise():
        active, peak, methods = 0, 0, []

        async def upstream(request):
            nonlocal active, peak
            methods.append(request.method)
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0.09)
                return httpx.Response(200, headers={"x-sova-side": "target"},
                    json=RECEIPT | {"idempotency_key": request.headers["idempotency-key"]})
            finally:
                active -= 1

        app = gateway.order_gateway("https://active.example.test", ca_file=ssl.get_default_verify_paths().cafile,
                                    bearer_token=TOKEN, tenant="tenant", run="trial",
                                    transport=httpx.MockTransport(upstream))
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://test-gateway",
        ) as client:
            responses = await asyncio.gather(*(client.post("/orders", json=ORDER,
                headers=HEADERS | {"idempotency-key": f"order-{i}"}) for i in range(4)))
        assert {response.status_code for response in responses} == {200}
        assert peak == 1 and methods == ["POST"] * 4

    asyncio.run(exercise())


def test_status_backlog_preserves_durable_admission_capacity(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, Lock

    receipt_id = "a" * 32
    entered, release = Event(), Event()
    lock = Lock()
    readers = 0
    intake = gateway.PostgresOrderIntake(lambda: None, tenant="tenant", run="trial")
    pending = {"acceptance_id": receipt_id, "state": "accepted"}

    def status(*_):
        nonlocal readers
        with lock:
            readers += 1
            if readers == 4:
                entered.set()
        assert release.wait(5)
        return pending

    monkeypatch.setattr(intake, "status", status)
    monkeypatch.setattr(intake, "accept", lambda _: pending)
    client_token = "c" * 32
    app = gateway.order_gateway(
        "https://active.example.test", ca_file=ssl.get_default_verify_paths().cafile, bearer_token=TOKEN,
        tenant="tenant", run="trial", intake=intake, client_token=client_token,
    )
    headers = HEADERS | {"authorization": "Bearer " + client_token, "x-order-customer": "customer"}
    path = "/order-intake/" + receipt_id
    with TestClient(app) as client, ThreadPoolExecutor(4) as threads:
        assert client.post("/order-intake/status", json={"acceptance_ids": [receipt_id]},
                           headers=headers).status_code == 405
        lookups = [threads.submit(client.get, path, headers=headers) for _ in range(4)]
        try:
            assert entered.wait(3)
            blocked = client.get(path, headers=headers)
            assert blocked.status_code == 503 and blocked.headers["retry-after"] == "1"
            accepted = client.post("/order-intake", json=ORDER, headers=headers)
            assert accepted.status_code == 202 and accepted.headers["retry-after"] == "1"
        finally:
            release.set()
        assert all(future.result(timeout=3).headers["retry-after"] == "1" for future in lookups)


def test_intake_only_waits_within_the_queue_budget_and_never_writes_after_timeout(monkeypatch):
    from threading import Event

    monkeypatch.setattr(gateway, "INTAKE_ACTIVE_ADMISSIONS", 1)
    monkeypatch.setattr(gateway, "INTAKE_WAITING_ADMISSIONS", 1)
    monkeypatch.setattr(gateway, "INTAKE_QUEUE_WAIT_SECONDS", .25)
    entered, release = Event(), Event()
    written = []
    intake = gateway.PostgresOrderIntake(lambda: None, tenant="tenant", run="trial")

    def persist(intent):
        written.append(intent.idempotency_key)
        if intent.idempotency_key == "active":
            entered.set()
            assert release.wait(3)
        return {"acceptance_id": "a" * 32, "state": "accepted"}

    monkeypatch.setattr(intake, "accept", persist)
    client_token = "c" * 32
    app = gateway.order_gateway(
        "https://active.example.test", ca_file=ssl.get_default_verify_paths().cafile, bearer_token=TOKEN,
        tenant="tenant", run="trial", intake=intake, client_token=client_token,
    )
    headers = HEADERS | {"authorization": "Bearer " + client_token}

    async def exercise():
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://test",
        ) as client:
            def submit(key):
                return client.post("/order-intake", json=ORDER, headers=headers | {"idempotency-key": key})

            active = asyncio.create_task(submit("active"))
            try:
                assert await asyncio.to_thread(entered.wait, 1)
                queued = asyncio.create_task(submit("queued"))
                async with asyncio.timeout(1):
                    while not app.state.intake_queue.locked():
                        await asyncio.sleep(.001)
                refused = await submit("outside")
                timed_out = await queued
                assert refused.status_code == timed_out.status_code == 503
                assert refused.json()["error"] == "order intake capacity reached"
                assert timed_out.json()["error"] == "order intake wait exceeded"
            finally:
                release.set()
            assert (await active).status_code == 202
            assert (await submit("next")).status_code == 202
            assert written == ["active", "next"]

    asyncio.run(exercise())


def test_expired_intake_is_refused_when_its_slot_wakes_before_the_timeout_callback(monkeypatch):
    monkeypatch.setattr(gateway, "INTAKE_ACTIVE_ADMISSIONS", 1)
    written = []
    intake = PostgresOrderIntake(lambda: None, tenant="tenant", run="trial")

    def persist(intent):
        written.append(intent.idempotency_key)
        return {"acceptance_id": "a" * 32, "state": "accepted"}

    monkeypatch.setattr(intake, "accept", persist)
    app = gateway.order_gateway(intake=intake, client_token=TOKEN, client_customer="customer",
                                tenant="tenant", run="trial")

    async def exercise():
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://test",
        ) as client:
            loop = asyncio.get_running_loop()
            read_time = loop.time
            elapsed = 0.0
            monkeypatch.setattr(loop, "time", lambda: read_time() + elapsed)
            admissions = app.state.intake_admissions
            acquire = admissions.acquire
            await acquire()

            def release_after_deadline():
                nonlocal elapsed
                elapsed += gateway.INTAKE_QUEUE_WAIT_SECONDS + 0.1
                admissions.release()

            async def acquire_after_deadline():
                loop.call_soon(release_after_deadline)
                return await acquire()

            with monkeypatch.context() as delayed:
                delayed.setattr(admissions, "acquire", acquire_after_deadline)
                expired = await client.post("/order-intake", json=ORDER, headers=HEADERS)
            assert expired.status_code == 503 and expired.headers["retry-after"] == "1"
            assert expired.json()["error"] == "order intake wait exceeded"
            assert written == []
            next_headers = HEADERS | {"idempotency-key": "next"}
            response = await client.post("/order-intake", json=ORDER, headers=next_headers)
            assert response.status_code == 202 and written == ["next"]

    asyncio.run(exercise())
