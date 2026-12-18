"""Keep HTTP attempt counts independent from pending-order waiters."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
from hashlib import sha256
import json
import sys
from threading import Event, get_ident
from types import SimpleNamespace

import httpx
import pytest
import qualification_intake_client as intake_client
import qualification_intake_edge as intake_edge
import qualification_linux_intake as linux_intake
from sova.qualification.requests import OrderIntent, RequestJournal

from qualification_intake_client import (
    StatusLookup,
    cpu_counter_delta,
    launch_offered_slots,
    linux_cpu_cgroup,
    linux_cpu_counters,
    linux_thread_cpu_counters,
    observe_collection_windows,
    observe_intake,
    poll_status_batches,
    readback_first_uploads,
    retain_missed_uploads,
)
from qualification_native_postgres import intake_cpu_layout


def test_http2_wheel_input_is_pinned_before_clients_start(monkeypatch, tmp_path):
    payload = b"wheel fixture"
    lock = tmp_path / "requirements.txt"
    lock.write_text(f"h2==4.4.1 --hash=sha256:{sha256(payload).hexdigest()}\n")
    wheel = tmp_path / "h2-4.4.1-py3-none-any.whl"
    wheel.write_bytes(payload)
    monkeypatch.setattr(intake_edge, "HTTP2_REQUIREMENTS", lock)
    assert intake_edge.pinned_http2_wheels(tmp_path) == (
        {wheel.name: payload}, sha256(lock.read_bytes()).hexdigest(),
    )
    wheel.write_bytes(b"changed wheel")
    with pytest.raises(ValueError, match="differs from the qualification pin"):
        intake_edge.pinned_http2_wheels(tmp_path)


def test_required_http2_refuses_http1_before_offering_orders(monkeypatch):
    class WrongProtocol:
        def __init__(self, *, http2=False, **kwargs):
            self.http2 = http2

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def get(self, *args, **kwargs):
            assert self.http2
            return httpx.Response(200, json={"status": "ok"}, extensions={"http_version": b"HTTP/1.1"})

    monkeypatch.setattr(httpx, "AsyncClient", WrongProtocol)
    with pytest.raises(RuntimeError, match="prewarmed writer"):
        asyncio.run(observe_intake(
            "https://localhost", tls=True, headers={}, count=1, interval=.0625,
            accepted=lambda: None, confirmed=lambda _: None, writer_slots=2,
            prewarm_writer=True, edge_protocol="http2",
        ))


def test_missed_upload_retention_keeps_missing_and_longest_samples_at_capacity():
    measurements = [{"offered_slot": slot, "first_upload_delay_ms": 100 + slot} for slot in range(48)]
    # Exact deadline is successful. Equal delays keep the earlier slot first.
    measurements.extend((
        {"offered_slot": 48, "first_upload_delay_ms": 62.5},
        {"offered_slot": 49, "first_upload_delay_ms": None},
        {"offered_slot": 50, "first_upload_delay_ms": 147},
        {"offered_slot": 51, "first_upload_delay_ms": None},
    ))
    selected = retain_missed_uploads(reversed(measurements), 62.5)
    assert [row["offered_slot"] for row in selected] == [49, 51, 47, 50, *range(46, 18, -1)]
    assert retain_missed_uploads([measurements[48]], 62.5) == []


def test_intake_cpu_layout_separates_journal_workers_from_services_and_publishers():
    available = [0, 1, 3, 4, 8, 9, 10, 12]
    assert intake_cpu_layout(available, 4, 4, reserve_journal=False) == ([0, 1, 3, 4], [8, 9, 10, 12], None)
    assert intake_cpu_layout(available, 4, 4, reserve_journal=True) == ([0, 1, 3], [8, 9, 10, 12], 4)
    with pytest.raises(ValueError, match="at least three service CPUs"):
        intake_cpu_layout(available[:-1], 4, 4, reserve_journal=True)
    with pytest.raises(ValueError, match="one load client per reserved CPU"):
        intake_cpu_layout(available, 2, 4, reserve_journal=True)


def test_intake_reads_linux_cpu_counters_from_owned_client(tmp_path):
    thread, group = (tmp_path / name for name in ("schedstat", "cpu.stat"))
    assert linux_cpu_counters(thread=thread, group=group) == {}
    thread.write_text("1001 203 14\n")
    group.write_text("usage_usec 1213\nnr_periods 20\nnr_throttled 3\nthrottled_usec 21\n")
    assert linux_cpu_counters(thread=thread, group=group) == {
        "event_loop_run_ns": 1001, "event_loop_wait_ns": 203, "event_loop_scheduling_periods": 14,
        "cgroup_usage_us": 1213, "cgroup_throttled_periods": 3, "cgroup_throttled_us": 21,
    }
    baseline = linux_thread_cpu_counters(thread)
    thread.write_text("1200 100 17\n")
    assert cpu_counter_delta(baseline, linux_thread_cpu_counters(thread)) == {"run_ns": 199, "scheduling_periods": 3}
    thread.write_text("malformed counters\n")
    group.write_text("usage_usec -1213\nnr_throttled 3\nthrottled_usec unknown\n")
    assert linux_cpu_counters(thread=thread, group=group) == {"cgroup_throttled_periods": 3}


def test_collection_overlap_is_clipped_and_eviction_is_unavailable(monkeypatch):
    import qualification_intake_client

    hooks = SimpleNamespace(callbacks=[])
    monkeypatch.setattr(qualification_intake_client, "gc", hooks)
    clock = iter([2_000_000, 4_000_000, 6_000_000, 9_000_000, 11_000_000, 13_000_000])
    with observe_collection_windows(clock=lambda: next(clock), limit=2) as overlap:
        callback, = hooks.callbacks
        callback("stop", {})  # collection started before registration
        for _ in range(2):
            callback("start", {})
            callback("stop", {})
        assert overlap(3_000_000, 8_000_000) == 3
        callback("start", {})
        callback("stop", {})
        assert overlap(3_000_000, 8_000_000) is None
        assert overlap(4_000_000, 12_000_000) == 4
        assert overlap(9_000_000, 11_000_000) == 0
    assert hooks.callbacks == []


@pytest.mark.parametrize(("text", "relative"), [
    ("0::/\n", "cpu.stat"), ("0::/user.slice/run.scope\n", "user.slice/run.scope/cpu.stat"),
    ("0::/../host\n", None), ("2:cpu:/test\n", None),
])
def test_intake_selects_only_its_unified_linux_cgroup(tmp_path, text, relative):
    membership = tmp_path / "cgroup"
    membership.write_text(text)
    assert linux_cpu_cgroup(membership=membership, root=tmp_path) == (tmp_path / relative if relative else None)


@pytest.mark.parametrize("last, message", [((5, 40_000), None), ((70_000_000, 80_000_000), "no common offset"),
                                          ((0, 40_000_000), "uncertainty exceeds 30 ms")])
def test_linux_clock_calibration_keeps_all_samples_and_never_expands_the_bound(tmp_path, monkeypatch, last, message):
    requested = []

    def sample(directory, shard, phase, probe, phase_deadline):
        assert directory == tmp_path and (shard, phase) == (0, "before")
        assert phase_deadline > linux_intake.time.monotonic_ns()
        requested.append(probe)
        return (0, 40_000_000) if probe < 5 else last

    monkeypatch.setattr(linux_intake, "_clock_sample", sample)
    if message:
        with pytest.raises(RuntimeError, match=message):
            linux_intake.client_clock_offsets(tmp_path, 1, "before")
        assert len(requested) == (6 if message == "no common offset" else 12)
    else:
        assert linux_intake.client_clock_offsets(tmp_path, 1, "before") == [last]
        assert requested == list(range(6))


@pytest.mark.parametrize("dispatch", [
    None,
    pytest.param("queued", marks=pytest.mark.skipif(sys.version_info < (3, 14), reason="explicit task start needs Python 3.14")),
    pytest.param("eager", marks=pytest.mark.skipif(sys.version_info < (3, 14), reason="explicit task start needs Python 3.14")),
])
def test_offered_slots_use_absolute_shard_times_while_first_request_is_pending(dispatch):
    async def exercise():
        loop = asyncio.get_running_loop()
        release = asyncio.Event()
        rows = []
        started_in_callback = []
        start = loop.time() + .01
        slots = range(1, 7, 2)

        async def submit(number, due, awake):
            rows.append((number, due, awake, loop.time()))
            if number == 1:
                await release.wait()
            elif number == 5:
                release.set()

        class ObservedTasks(asyncio.TaskGroup):
            def create_task(self, coro, **kwargs):
                before = len(rows)
                task = super().create_task(coro, **kwargs)
                started_in_callback.append(len(rows) > before)
                return task

        async with asyncio.timeout(2), ObservedTasks() as group:
            await launch_offered_slots(group, submit, slots, start=start, interval=.01, offer_dispatch=dispatch)
        assert [row[0] for row in rows] == list(slots)
        assert all(due == start + number * .01 and due <= awake <= launched
                   for number, due, awake, launched in rows)
        assert started_in_callback == [dispatch == "eager"] * len(slots)

    asyncio.run(exercise())


def test_writer_transport_times_the_first_request_without_changing_its_exchange(monkeypatch):
    async def exercise():
        boundaries = []
        request = httpx.Request("POST", "https://test.invalid/order-intake")
        response = httpx.Response(202)

        async def trace(event, _details):
            boundaries.append(event)

        async def send(_transport, incoming):
            assert incoming is request
            boundaries.append("wire")
            return response

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
        async with intake_client.MeasuredWriterTransport(trust_env=False) as transport:
            request.extensions["trace"] = trace
            assert await transport.handle_async_request(request) is response
            assert boundaries == ["sova.writer_transport.entered", "wire"]

            request.extensions.clear()
            assert await transport.handle_async_request(request) is response
            assert boundaries == ["sova.writer_transport.entered", "wire", "wire"]

    asyncio.run(exercise())


@pytest.mark.parametrize("fresh_connections", [True, False])
def test_writer_pool_keeps_each_probe_open_and_requires_distinct_tls_before_offering(monkeypatch, fresh_connections):
    active = 0
    peak = 0
    offers_started = False
    limits = []

    class Client:
        def __init__(self, **kwargs):
            limits.append(kwargs["limits"])

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        @asynccontextmanager
        async def stream(self, method, url, *, extensions):
            nonlocal active, peak
            assert (method, url) == ("GET", "https://localhost/healthz")
            active += 1
            peak = max(peak, active)
            try:
                if fresh_connections or active == 1:
                    await extensions["trace"]("connection.start_tls.complete", {})
                yield httpx.Response(200, json={"status": "ok"})
            finally:
                active -= 1

    async def start():
        nonlocal offers_started
        assert active == 0
        offers_started = True
        return asyncio.get_running_loop().time()

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    args = {"tls": True, "headers": {}, "count": 0, "interval": .0625, "accepted": lambda: None,
            "confirmed": lambda _: None, "client_count": 4, "prewarm_writer": True,
            "prewarm_writer_pool": True, "synchronize_start": start, "writer_keepalive_seconds": 60}
    with pytest.raises(ValueError, match="prewarmed writer pool"):
        asyncio.run(observe_intake("https://localhost", **(args | {"prewarm_writer_pool": False})))
    with pytest.raises(ValueError, match="5 to 60 second bound"):
        asyncio.run(observe_intake("https://localhost", **(args | {"writer_keepalive_seconds": 61})))
    if fresh_connections:
        assert asyncio.run(observe_intake("https://localhost", **args)) == ({}, {})
    else:
        with pytest.raises(RuntimeError, match="distinct TLS connection"):
            asyncio.run(observe_intake("https://localhost", **args))
    assert active == 0
    assert (limits[0].keepalive_expiry, limits[1].keepalive_expiry) == (60, 5)
    assert peak == (4 if fresh_connections else 2)
    assert offers_started is fresh_connections


@pytest.mark.parametrize("protocol", ["http11", "http2"])
@pytest.mark.parametrize("single_writer_connection", [False, True])
def test_first_upload_breakdown_uses_the_same_timestamp_as_the_journal(monkeypatch, protocol, single_writer_connection):
    connection_limits = []

    class Client:
        def __init__(self, *, limits, **kwargs):
            connection_limits.append(limits)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def post(self, url, *, extensions, **kwargs):
            trace = extensions["trace"]
            await trace(f"{protocol}.send_request_headers.started", {})
            await trace(f"{protocol}.send_request_headers.complete", {})
            await trace(f"{protocol}.send_request_body.started", {})
            await trace(f"{protocol}.send_request_body.complete", {})
            await trace(f"{protocol}.send_request_body.complete", {})
            await trace(f"{protocol}.receive_response_headers.started", {})
            await trace(f"{protocol}.receive_response_headers.complete", {})
            return httpx.Response(400, json={"error": "test refusal"})

    async def exercise():
        loop = asyncio.get_running_loop()
        clock_reads, recorded = [], []

        def timestamp():
            clock_reads.append(round(loop.time() * 1_000_000_000) + 10_000_000)
            return clock_reads[-1]

        def begin_offered(_intent, *, offered_ns, before_commit):
            before_commit()
            return "attempt"

        journal = SimpleNamespace(begin_offered=begin_offered, upload_timestamp=timestamp,
                                  finish=lambda attempt, **kwargs: recorded.append(kwargs["upload_sent_ns"]))
        timings, _ = await observe_intake("https://localhost", tls=True, headers={}, count=1, interval=.0625,
                                          accepted=lambda: None, confirmed=lambda order: None, journal=journal,
                                          client_count=4, single_writer_connection=single_writer_connection)
        timing = timings["cutover-000"]
        expected = 1 if single_writer_connection else 4
        writer, status = connection_limits
        assert writer.max_connections == writer.max_keepalive_connections == timing["writer_connection_limit"] == expected
        assert writer.keepalive_expiry == timing["writer_keepalive_seconds"] == 5
        assert status.max_connections == 2
        assert len(clock_reads) == 1 and recorded == clock_reads
        assert 0 <= timing["first_journal_transaction_wall_ms"] <= timing["first_journal_commit_ms"]
        assert timing["first_journal_queue_ms"] is timing["first_journal_resume_ms"] is None
        assert timing["journal_worker_after_commit_ms"] is timing["journal_worker_to_loop_ms"] is None
        assert timing["journal_loop_to_task_ms"] is None
        assert timing["other_writer_calls_at_first_post"] == 0
        assert timing["first_response_headers_ms"] >= 0
        assert timing["first_upload_delay_ms"] == pytest.approx(
            timing["launch_delay_ms"] + timing["first_upload_from_launch_ms"], abs=.001, rel=0,
        )
        assert timing["first_upload_http_body_ms"] >= 9
        assert timing["first_upload_http_send_ms"] == pytest.approx(
            timing["first_upload_http_headers_ms"] + timing["first_upload_http_body_gap_ms"]
            + timing["first_upload_http_body_ms"],
            abs=.001, rel=0,
        )

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    asyncio.run(exercise())


@pytest.mark.parametrize("slots", [1, 2])
def test_scheduled_writer_measures_wait_before_the_transport(monkeypatch, slots):
    async def exercise():
        queued, release = asyncio.Event(), asyncio.Event()
        calls = []

        class ObservedSlots(asyncio.BoundedSemaphore):
            async def acquire(self):
                if self.locked():
                    queued.set()
                return await super().acquire()

        class Client:
            def __init__(self, *, limits, **kwargs):
                self.limits = limits

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return None

            async def post(self, url, *, headers, extensions, **kwargs):
                assert self.limits.max_connections == self.limits.max_keepalive_connections == slots
                calls.append(headers["idempotency-key"])
                await extensions["trace"]("http11.send_request_headers.started", {})
                await release.wait()
                await extensions["trace"]("http11.send_request_body.complete", {})
                return httpx.Response(400, json={"error": "test refusal"})

        monkeypatch.setattr(httpx, "AsyncClient", Client)
        monkeypatch.setattr(intake_client.asyncio, "BoundedSemaphore", ObservedSlots)
        async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
            workload = tasks.create_task(observe_intake(
                "https://localhost", tls=True, headers={}, count=slots + 1, interval=.001,
                accepted=lambda: None, confirmed=lambda _: None, writer_slots=slots,
            ))
            await queued.wait()
            assert calls == [f"cutover-{i:03d}" for i in range(slots)]
            await asyncio.sleep(.01)
            release.set()

        timings, _ = workload.result()
        deferred = timings[f"cutover-{slots:03d}"]
        wait = deferred["first_upload_writer_slot_wait_ms"]
        assert len(calls) == slots + 1 and wait >= 10
        assert deferred["first_upload_writer_initial_slot_holders"] == slots
        assert 10 <= deferred["first_upload_writer_initial_holder_overlap_ms"] <= wait
        assert timings["cutover-000"]["first_upload_writer_initial_slot_holders"] == 0
        assert timings["cutover-000"]["first_upload_writer_initial_holder_overlap_ms"] == 0
        assert deferred["first_upload_client_call_to_transport_ms"] == pytest.approx(
            wait + deferred["first_upload_writer_slot_to_transport_ms"], abs=.001, rel=0,
        )
        assert deferred["first_upload_delay_ms"] >= wait

    asyncio.run(exercise())


@pytest.mark.parametrize("scheduler_available", [True, False])
def test_journal_worker_keeps_the_loop_responsive_and_commits_before_sending(monkeypatch, tmp_path, scheduler_available):
    path = tmp_path / "captured.sqlite"
    release = Event()
    sent = []

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def post(self, url, *, extensions, **kwargs):
            # The intent and attempt must already be visible to another connection.
            with closing(RequestJournal(path, read_only=True)) as reader:
                assert reader.db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1
                assert reader.db.execute("SELECT count(*) FROM offers").fetchone()[0] == 1
            sent.append(url)
            await extensions["trace"]("http11.send_request_body.complete", {})
            return httpx.Response(400, json={"error": "test refusal"})

    async def exercise(worker, journal):
        loop = asyncio.get_running_loop()
        waiting = asyncio.Event()
        begin = journal.begin_offered
        scheduler_reads = iter((1000, 81000))

        def scheduler_sample():
            assert get_ident() != loop_thread
            return {"wait_ns": next(scheduler_reads)} if scheduler_available else {}

        def overlap(start_ns, end_ns):
            assert get_ident() != loop_thread and start_ns < end_ns
            return 0.0

        def delayed_begin(intent, *, offered_ns, before_commit):
            assert get_ident() != loop_thread
            loop.call_soon_threadsafe(waiting.set)
            if not release.wait(2):
                raise TimeoutError("The event loop could not run while the journal worker waited")

            def check_boundary():
                assert journal.db.in_transaction
                assert journal.db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1
                with closing(RequestJournal(path, read_only=True)) as reader:
                    assert reader.db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 0
                before_commit()

            return begin(intent, offered_ns=offered_ns, before_commit=check_boundary)

        loop_thread = get_ident()
        monkeypatch.setattr(intake_client, "linux_thread_cpu_counters", scheduler_sample)
        journal.begin_offered = delayed_begin
        async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
            workload = tasks.create_task(observe_intake("https://localhost", tls=True, headers={}, count=1,
                interval=.0625, accepted=lambda: None, confirmed=lambda _: None, journal=journal, journal_worker=worker,
                journal_collection_overlap=overlap))
            try:
                await waiting.wait()
                assert sent == []
            finally:
                release.set()
        timing = workload.result()[0]["cutover-000"]
        assert timing["first_upload_delay_ms"] is not None and len(sent) == 1
        assert 0 <= timing["wake_to_launch_ms"] <= timing["first_journal_wake_to_enqueue_ms"] + .000001
        stages = (timing["first_journal_queue_ms"], timing["first_journal_transaction_wall_ms"],
                  timing["first_journal_resume_ms"])
        assert all(stage >= 0 for stage in stages)
        assert timing["first_journal_commit_ms"] == pytest.approx(sum(stages), abs=.000001, rel=0)
        before_commit, commit = (timing["first_journal_before_commit_ms"], timing["first_journal_sqlite_commit_ms"])
        assert 0 <= before_commit and 0 <= commit
        assert timing["first_journal_transaction_wall_ms"] == pytest.approx(before_commit + commit, abs=.000001, rel=0)
        assert 0 <= timing["first_journal_commit_thread_cpu_ms"] <= timing["first_journal_thread_cpu_ms"]
        delivery = (timing["journal_worker_after_commit_ms"], timing["journal_worker_to_loop_ms"],
                    timing["journal_loop_to_task_ms"])
        assert all(stage >= 0 for stage in delivery)
        assert timing["first_journal_resume_ms"] == pytest.approx(sum(delivery), abs=.000001, rel=0)
        assert timing["first_journal_worker_gc_ms"] == 0
        assert timing["first_journal_runnable_wait_ms"] == (0.08 if scheduler_available else None)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: Client())
    with ThreadPoolExecutor(max_workers=1) as worker:
        journal = worker.submit(RequestJournal.create, path, run_id="run", tenant_id="tenant",
                                profile_digest="a" * 64, capture_uploads=True).result()
        try:
            asyncio.run(exercise(worker, journal))
            snapshot = worker.submit(journal.snapshot).result()
        finally:
            worker.submit(journal.close).result()
    assert snapshot["attempts"][0]["started_ns"] <= snapshot["uploads"][0]["sent_ns"] <= snapshot["outcomes"][0]["ended_ns"]


def test_first_posts_record_other_writer_calls_without_serializing_arrivals(monkeypatch):
    async def exercise():
        second_posted = asyncio.Event()

        class Client:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return None

            async def post(self, url, *, headers, **kwargs):
                if headers["idempotency-key"] == "cutover-000":
                    await second_posted.wait()
                else:
                    second_posted.set()
                return httpx.Response(400, json={"error": "test refusal"})

        monkeypatch.setattr(httpx, "AsyncClient", Client)
        async with asyncio.timeout(2):
            timings, _ = await observe_intake("https://localhost", tls=True, headers={}, count=2, interval=.01,
                                              accepted=lambda: None, confirmed=lambda order: None)
        assert timings["cutover-000"]["other_writer_calls_at_first_post"] == 0
        assert timings["cutover-001"]["other_writer_calls_at_first_post"] == 1

    asyncio.run(exercise())


def test_native_first_upload_readback_uses_exact_times_and_first_attempts():
    offers = [{"request_id": key, "clock_id": key, "offered_ns": 1_000_000} for key in ("on-time", "late")]
    attempts = [{"request_id": key, "clock_id": key, "started_ns": 2_000_000, "kind": "submit", "attempt_id": key}
                for key in ("on-time", "late")]
    attempts.append(attempts[1] | {"attempt_id": "retry", "started_ns": 64_000_000})
    uploads = [{"attempt_id": "late", "sent_ns": 63_500_001}, {"attempt_id": "on-time", "sent_ns": 63_500_000}]
    journal = {"offers": offers, "attempts": attempts, "uploads": uploads}
    assert readback_first_uploads(journal, count=2, interval_ns=62_500_000) == {
        "within_interval": 1, "maximum_delay_ns": 62_500_001,
    }
    with pytest.raises(ValueError, match="observed first upload"):
        readback_first_uploads(journal | {"uploads": [uploads[1], {"attempt_id": "retry", "sent_ns": 64_000_001}]},
                               count=2, interval_ns=62_500_000)
    with pytest.raises(ValueError, match="same clock"):
        readback_first_uploads(journal | {"offers": [offers[0] | {"clock_id": "another"}, offers[1]]},
                               count=2, interval_ns=62_500_000)


def test_batch_counts_one_dispatched_request_if_its_first_waiter_cancels():
    async def exercise():
        first, second = "a" * 32, "b" * 32
        started, release = asyncio.Event(), asyncio.Event()
        attempts = []
        body = {"orders": [{"acceptance_id": key, "customer": "buyer"} for key in (first, second)]}

        async def respond(request):
            assert json.loads(request.content) == {"acceptance_ids": [first, second]}
            started.set()
            await release.wait()
            return httpx.Response(200, json=body)

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False) as client:
            queue = asyncio.Queue()
            first_waiter, second_waiter = (asyncio.get_running_loop().create_future() for _ in range(2))
            queue.put_nowait(StatusLookup(first, "first", first_waiter))
            queue.put_nowait(StatusLookup(second, "second", second_waiter))
            poller = asyncio.create_task(poll_status_batches(
                queue, client, "https://intake.fixture", {"x-order-customer": "buyer"},
                lambda order, size: attempts.append((order, size)),
            ))
            try:
                await asyncio.wait_for(started.wait(), timeout=2)
                assert attempts == [("first", 2)]
                first_waiter.cancel()
                release.set()
                response, row = await asyncio.wait_for(second_waiter, timeout=2)
                assert response.status_code == 200 and row["acceptance_id"] == second
            finally:
                poller.cancel()
                await asyncio.gather(poller, return_exceptions=True)

    asyncio.run(exercise())


def test_full_status_batch_dispatches_without_waiting_for_the_window(monkeypatch):
    monkeypatch.setattr(intake_client, "MAX_STATUS_IDS", 2)

    async def exercise():
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue()
        ids = ("a" * 32, "b" * 32, "c" * 32)
        waiters = [loop.create_future() for _ in ids]
        waiters[0].cancel()
        for key, future in zip(ids, waiters, strict=True):
            queue.put_nowait(StatusLookup(key, key, future))
        calls = []

        async def respond(url, *, headers, json):
            assert json == {"acceptance_ids": list(ids[1:])}
            return httpx.Response(200, json={"orders": [{"acceptance_id": key, "customer": "buyer"} for key in ids[1:]]})

        poller = asyncio.create_task(poll_status_batches(queue, SimpleNamespace(post=respond), "https://intake.fixture",
            {"x-order-customer": "buyer"}, lambda order, size: calls.append((order, size)), wait_ms=500))
        try:
            await asyncio.sleep(0)
            assert calls == [(ids[1], 2)] and all(future.done() for future in waiters)
        finally:
            poller.cancel()
            await asyncio.gather(poller, return_exceptions=True)

    asyncio.run(exercise())


@pytest.mark.parametrize("lose_response", [False, True])
def test_one_status_request_shares_two_full_journal_commits(tmp_path, lose_response):
    async def exercise(journal):
        acceptance_ids = ("a" * 32, "b" * 32)
        intents = [OrderIntent(order, "buyer", order, "12.34") for order in ("first", "second")]
        for intent in intents:
            journal.request(intent)
            journal.begin(intent.request_id)
        statements = []
        journal.db.set_trace_callback(statements.append)
        started, release = asyncio.Event(), asyncio.Event()

        async def respond(request):
            assert json.loads(request.content) == {"acceptance_ids": list(acceptance_ids)}
            with closing(RequestJournal(journal.path, read_only=True)) as reader:
                assert [row["request_id"] for row in reader.snapshot()["attempts"] if row["kind"] == "lookup"] == [
                    intent.request_id for intent in intents
                ]
            assert statements.count("COMMIT") == 1
            started.set()
            await release.wait()
            if lose_response:
                raise httpx.ReadError("fixture disconnect", request=request)
            return httpx.Response(200, json={"orders": [
                {"acceptance_id": key, "customer": intent.customer,
                 "idempotency_key": intent.idempotency_key, "state": "accepted",
                 "expires_at": "2026-12-18T00:00:00Z"}
                for key, intent in zip(acceptance_ids, intents, strict=True)
            ]})

        async def journal_call(method, *args):
            return method(*args)

        queue = asyncio.Queue()
        waiters = [asyncio.get_running_loop().create_future() for _ in intents]
        for key, intent, waiter in zip(acceptance_ids, intents, waiters, strict=True):
            queue.put_nowait(StatusLookup(key, intent.request_id, waiter, intent))
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False) as client:
            poller = asyncio.create_task(poll_status_batches(
                queue, client, "https://intake.fixture", {"x-order-customer": "buyer"}, lambda *_: None,
                journal=journal, journal_call=journal_call,
            ))
            try:
                await asyncio.wait_for(started.wait(), timeout=2)
                waiters[0].cancel()
                release.set()
                await asyncio.wait_for(waiters[1], timeout=2)
                with closing(RequestJournal(journal.path, read_only=True)) as reader:
                    outcomes = reader.snapshot()["outcomes"]
                assert statements.count("COMMIT") == 2
                if lose_response:
                    assert [row["error"] for row in outcomes] == ["transport_error", "transport_error"]
                else:
                    assert [row["receipt"]["acceptance_id"] for row in outcomes] == list(acceptance_ids)
            finally:
                poller.cancel()
                await asyncio.gather(poller, return_exceptions=True)

    with closing(RequestJournal.create(tmp_path / "lookup.sqlite", run_id="r", tenant_id="t",
                                       profile_digest="a" * 64, capture_uploads=False)) as journal:
        assert journal.db.execute("PRAGMA synchronous").fetchone()[0] == 2
        asyncio.run(exercise(journal))
