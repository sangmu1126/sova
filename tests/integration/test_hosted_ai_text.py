"""Actual HTTPS, authenticated service API and PostgreSQL reservation, with a protocol fixture."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
from threading import Event, Thread
import time
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
import httpx
import psycopg
import pytest

from ai_quality_samples import (CANDIDATE_CLASSIFICATION_PREFIX, CANDIDATE_CLASSIFICATION_SUFFIX,
                                MODEL_QUALITY_PROFILES, MULTILINGUAL_TICKETS, MULTILINGUAL_TICKETS_HOLDOUT,
                                MULTILINGUAL_TICKETS_PRIMARY_REQUEST, MULTILINGUAL_TICKETS_TRANSFER)
from sova.adapters.kubernetes.https import private_text
from sova.adapters.azure_arm_inventory import ARM_SCOPE, OPENAI_SCOPE
from sova.adapters.postgres_ai_dispatch import PostgresAIDispatch
from sova.adapters.postgres_governance import PostgresSecurityHolds
from sova.domain.ai_residency import DataPhase
from sova.domain.contracts import ContractError, ResourceScope, canonical_json
from sova.domain.evidence import RevisionSet
from sova.domain.governance import HoldRelease, SecurityHold
from sova.ports.plans import RepositoryConflict
from sova.service.ai_text import HostedTextAI
from sova.service.api import create_app
from sova.service.control_plane import ControlPlane, Principal, Role

pytestmark = pytest.mark.postgres
TENANT, APP, ENV, ROUTE = "tenant-ai", "text-app", "private-vm", "summary"
URL = f"/v1/tenants/{TENANT}/applications/{APP}/environments/{ENV}/ai/{ROUTE}"


class JSONResponseStream(httpx.AsyncByteStream):
    def __init__(self, value):
        self.value = value

    async def __aiter__(self):
        yield json.dumps(self.value).encode()


def test_ai_reservation_timestamp_matches_the_daily_budget_calculation(postgres_database):
    from types import SimpleNamespace

    dsn, role = postgres_database
    scope = ResourceScope("tenant-ai-budget-stamp", APP, ENV, ROUTE)
    with psycopg.connect(dsn, autocommit=True) as owner:
        # An old default models a write placed on a different UTC day from the
        # budget calculation. The runtime must supply its own decision time.
        owner.execute("""ALTER TABLE sova_control.ai_text_dispatches ALTER COLUMN reserved_at
                      SET DEFAULT (clock_timestamp() - interval '1 day')""")
        try:
            ledger = PostgresAIDispatch(lambda: psycopg.connect(dsn, user=role))
            endpoint = SimpleNamespace(endpoint_id=ROUTE, deployment_revision="b" * 64)
            policy = SimpleNamespace(fingerprint="a" * 64)
            limits = {"endpoint": endpoint, "policy": policy, "daily_limit": 1}
            ledger.reserve(scope, request_id="first-reservation", **limits)
            receipt = ledger.read_receipt(scope, "first-reservation")
            assert datetime.fromisoformat(receipt["reserved_at"]) >= datetime.now(UTC) - timedelta(seconds=10)
            with pytest.raises(ContractError, match="daily dispatch limit"):
                ledger.reserve(scope, request_id="second-reservation", **limits)
            assert ledger.read_receipt(scope, "second-reservation") is None
        finally:
            owner.execute("ALTER TABLE sova_control.ai_text_dispatches ALTER COLUMN reserved_at SET DEFAULT clock_timestamp()")


def test_provider_send_authorization_is_single_use_and_bound_to_the_reservation(postgres_database, now):
    from sova.service.ai_text import _binding

    dsn, role = postgres_database
    tenant = "tenant-ai-send-authority"
    ledger = PostgresAIDispatch(lambda: psycopg.connect(dsn, user=role))
    transport = {"model_arn": "arn:aws:bedrock:ap-northeast-2::foundation-model/amazon.nova-lite-v1:0",
                 "profile_models": [], "max_tokens": 16}
    registration = route_document(transport, now, deployment_sha256="b" * 64,
                                  evidence_sha256="a" * 64, provider="bedrock", tenant=tenant)["routes"][0]
    registered = _binding(registration)
    scope = registered.endpoint.scope
    same_request = {"request_id": "one-provider-attempt", "endpoint": registered.endpoint, "policy": registered.policy}
    ledger.reserve(scope, daily_limit=2, **same_request)

    with pytest.raises(ContractError, match="current reservation and provider attempt"):
        ledger.record_validated(scope, **same_request)

    other_route = _binding(registration | {"environment_id": "other-environment"})
    with pytest.raises(ContractError, match="lacks current authorization"):
        ledger.begin_provider_attempt(other_route.endpoint.scope, request_id=same_request["request_id"],
                                      endpoint=other_route.endpoint, policy=other_route.policy)

    ready = Event()

    def authorize():
        assert ready.wait(5)
        try:
            return ledger.begin_provider_attempt(scope, **same_request)
        except ContractError as error:
            assert "already recorded" in str(error)
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        attempts = [executor.submit(authorize) for _ in range(2)]
        ready.set()
        timestamps = [value for future in attempts if (value := future.result(timeout=5)) is not None]
    assert len(timestamps) == 1
    receipt = ledger.read_receipt(scope, same_request["request_id"])
    assert receipt["provider_attempt_authorized_at"] == timestamps[0].isoformat()
    assert receipt["state"] == "reserved" and receipt["delivery_confirmed"] is False
    assert ledger.record_validated(scope, **same_request) >= timestamps[0]
    receipt = ledger.read_receipt(scope, same_request["request_id"])
    assert receipt["state"] == "validated" and receipt["delivery_confirmed"] is False
    with pytest.raises(ContractError, match="current reservation and provider attempt"):
        ledger.record_validated(scope, **same_request)
    with pytest.raises(RepositoryConflict, match="already reserved"):
        ledger.reserve(scope, daily_limit=2, **same_request)


def route_document(transport, now, *, deployment_sha256, evidence_sha256, provider="vllm", tenant=TENANT):
    rules = {str(phase): ["fixture-zone"] for phase in DataPhase}
    return {"daily_dispatch_limit": 2, "routes": [{
        "tenant_id": tenant, "application_id": APP, "environment_id": ENV,
        "endpoint_id": ROUTE, "provider": provider, "subjects": ["caller"], "purpose": "summary",
        "policy": {"id": "summary-policy", "revision": 1, "rules": rules,
                   "issued_at": (now - timedelta(minutes=1)).isoformat(),
                   "valid_until": (now + timedelta(minutes=2)).isoformat(), "max_input_bytes": 1024},
        "facts": {"rules": rules, "evidence_sha256": evidence_sha256, "deployment_sha256": deployment_sha256,
                  "observed_at": (now - timedelta(minutes=1)).isoformat(),
                  "valid_until": (now + timedelta(minutes=2)).isoformat()},
        "transport": transport,
    }]}


def test_expiring_bedrock_policy_keeps_one_reservation_without_sending_text(postgres_database, tmp_path, now):
    dsn, role = postgres_database
    tenant = "bedrock-expiry-tenant"
    url = URL.replace(TENANT, tenant)
    calls = []

    class ProtocolFixture:
        def converse(self, **request):
            calls.append(request)
            return {"stopReason": "end_turn", "usage": {"outputTokens": 2},
                    "output": {"message": {"role": "assistant", "content": [{"text": "synthetic"}]}}}

    doc = route_document({"model_arn": "arn:aws:bedrock:ap-northeast-2::foundation-model/amazon.nova-lite-v1:0",
                          "profile_models": [], "max_tokens": 16}, now,
                         deployment_sha256="b" * 64, evidence_sha256="a" * 64, provider="bedrock", tenant=tenant)
    policy = doc["routes"][0]["policy"]
    policy["rules"][str(DataPhase.PROCESSING)] = ["ap-northeast-2"]
    policy["valid_until"] = (now + timedelta(seconds=5)).isoformat()
    registration = tmp_path / "approved-bedrock.json"
    registration.write_text(json.dumps(doc))
    registration.chmod(0o600)
    ledger = PostgresAIDispatch(lambda: psycopg.connect(dsn, user=role))
    hosted = HostedTextAI(str(registration), ledger=ledger, clock=lambda: now,
                          client_factory=lambda *_: nullcontext(ProtocolFixture()))
    principals = {"invoke": Principal("caller", tenant, frozenset({Role.AI_INVOKER})),
                  "audit": Principal("auditor", tenant, frozenset({Role.AUDITOR}))}
    headers = {"authorization": "invoke"}
    with TestClient(create_app(None, principals.__getitem__, ai_text=hosted)) as api:
        described = api.get(url, headers=headers).json()
        intent = {"request_id": "bedrock-expiring-policy", "text": "synthetic",
                  **{key: described[key] for key in ("policy_digest", "deployment_revision")}}
        denied = api.post(url, json=intent, headers=headers)
        assert denied.status_code == 422 and "transport window" in denied.text
        assert calls == []
        assert api.post(url, json=intent, headers=headers).status_code == 409
        receipt = api.get(url + "/receipt", params={"request_id": intent["request_id"]},
                          headers={"authorization": "audit"})
        assert receipt.status_code == 200
        assert receipt.json()["state"] == "reserved" and receipt.json()["validated_at"] is None
        assert receipt.json()["provider_attempt_authorized_at"] is None


@pytest.mark.parametrize("expiring", ["policy", "facts"])
def test_slow_gateway_clock_cannot_send_after_control_database_expiry(postgres_database, tmp_path, now, expiring):
    dsn, role = postgres_database
    tenant = "slow-clock-" + expiring
    local_clock = now - timedelta(seconds=30)
    sent = []

    class ProtocolFixture:
        def converse(self, **request):
            sent.append(request["modelId"])
            return {"stopReason": "end_turn", "usage": {"outputTokens": 2},
                    "output": {"message": {"role": "assistant", "content": [{"text": "synthetic"}]}}}

    doc = route_document({"model_arn": "arn:aws:bedrock:ap-northeast-2::foundation-model/amazon.nova-lite-v1:0",
                          "profile_models": [], "max_tokens": 16}, local_clock,
                         deployment_sha256="b" * 64, evidence_sha256="a" * 64, provider="bedrock", tenant=tenant)
    route = doc["routes"][0]
    route["policy"]["rules"][str(DataPhase.PROCESSING)] = ["ap-northeast-2"]
    route[expiring]["valid_until"] = (local_clock + timedelta(seconds=20)).isoformat()
    registration = tmp_path / "approved-route.json"
    registration.touch(mode=0o600)
    registration.write_text(json.dumps(doc))
    ledger = PostgresAIDispatch(lambda: psycopg.connect(dsn, user=role))
    hosted = HostedTextAI(str(registration), ledger=ledger, clock=lambda: local_clock,
                          client_factory=lambda *_: nullcontext(ProtocolFixture()))
    principal = Principal("caller", tenant, frozenset({Role.AI_INVOKER}))
    scope = ResourceScope(tenant, APP, ENV, ROUTE)
    route_ref = hosted.describe(principal, scope)
    intent = {"request_id": "known-expired", "text": "synthetic",
              **{key: route_ref[key] for key in ("policy_digest", "deployment_revision")}}
    with pytest.raises(ContractError, match="Control database.*AI"):
        hosted.complete(principal, scope, intent)
    assert not sent
    assert ledger.read_receipt(scope, intent["request_id"])["state"] == "reserved"


@pytest.fixture
def completion_endpoint(tmp_path, request):
    cert, key = tmp_path / "tls.pem", tmp_path / "tls.key"
    hostname = getattr(request, "param", "localhost")
    subprocess.run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-subj", f"/CN={hostname}", "-addext", f"subjectAltName=DNS:{hostname}",
        "-keyout", key, "-out", cert,
    ], check=True, capture_output=True, timeout=10)
    cert.chmod(0o600)
    calls, status = [], [200]
    release = Event()

    class Listener(BaseHTTPRequestHandler):
        def do_POST(self):
            forwarded = json.loads(self.rfile.read(int(self.headers["content-length"])))
            calls.append((self.path, self.headers["authorization"], forwarded, self.headers["host"]))
            stalled = status[0] == "stalled-body"
            self.send_response(200 if stalled else status[0])
            if status[0] == 302:
                self.send_header("location", "/unapproved")
            self.end_headers()
            if stalled:
                self.wfile.write(b'{"model":')
                self.wfile.flush()
                release.wait(5)
                return
            self.wfile.write(json.dumps({
                "model": "pinned-summary",
                "choices": [{"message": {"role": "assistant", "content": "합성 상담 요약"},
                             "finish_reason": "stop"}],
                "usage": {"completion_tokens": 5},
            }).encode())

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Listener) as server:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"https://{hostname}:{server.server_port}", cert, calls, status
        finally:
            release.set()
            server.shutdown()
            thread.join(5)


def test_authenticated_route_checks_residency_tls_and_at_most_once_dispatch(
    postgres_database, tmp_path, now, completion_endpoint, monkeypatch,
):
    origin, cert, calls, status = completion_endpoint
    dsn, role = postgres_database

    def connect():
        return psycopg.connect(dsn, user=role)

    token = tmp_path / "token"
    token.write_text("c" * 32)
    token.chmod(0o600)
    source = tmp_path / "approved-routes.json"
    doc = route_document({"origin": origin, "model": "pinned-summary", "ca_file": str(cert),
                          "ca_sha256": hashlib.sha256(cert.read_bytes()).hexdigest(),
                          "token_file": str(token), "max_tokens": 32}, now,
                         deployment_sha256="b" * 64, evidence_sha256="a" * 64)
    rules = doc["routes"][0]["policy"]["rules"]

    def save():
        source.write_text(json.dumps(doc))
        source.chmod(0o600)

    save()
    principal = {"allow": Principal("caller", TENANT, frozenset({Role.AI_INVOKER})),
                 "no-role": Principal("caller", TENANT, frozenset({Role.AUDITOR})),
                 "other": Principal("other", TENANT, frozenset({Role.AI_INVOKER}))}
    hosted = HostedTextAI(str(source), ledger=PostgresAIDispatch(connect), clock=lambda: now)
    plane = ControlPlane(connect, settings=None, clock=lambda: now)
    app = create_app(plane, principal.__getitem__, ai_text=hosted)
    headers = {"authorization": "allow"}
    with TestClient(app) as api:
        assert api.get(URL, headers={"authorization": "no-role"}).status_code == 403
        assert api.get(URL, headers={"authorization": "other"}).status_code == 404
        assert api.get(URL.replace(TENANT, "another-tenant"), headers=headers).status_code == 403
        assert api.get(f"/v1/tenants/{TENANT}/applications/{APP}/plans", headers=headers).status_code == 403

        def body(request_id):
            route = api.get(URL, headers=headers).json()
            return {"request_id": request_id, "text": "합성 입력 자료",
                    **{key: route[key] for key in ("deployment_revision", "policy_digest")}}

        first = body("case-first")
        denied = first | {"policy_digest": "0" * 64}
        assert api.post(URL, json=denied, headers=headers).status_code == 422
        assert calls == []
        doc["routes"][0]["facts"]["rules"] = rules | {"storage": ["outside-customer-zone"]}
        save()
        assert api.post(URL, json=body("case-denied"), headers=headers).status_code == 422
        assert calls == []
        doc["routes"][0]["facts"]["rules"] = rules
        save()
        result = api.post(URL, json=first, headers=headers)
        assert result.status_code == 200, result.text
        assert result.json()["response"] == "합성 상담 요약"
        assert "합성" not in str(result.json()["receipt"])
        validated_at = result.json()["receipt"]["validated_at"]
        assert datetime.fromisoformat(validated_at).utcoffset() == timedelta(0)
        auditor = {"authorization": "no-role"}
        receipt_url = URL + "/receipt"
        first_id = {"request_id": "case-first"}
        assert api.get(receipt_url, params=first_id, headers=headers).status_code == 403
        receipt = api.get(receipt_url, params=first_id, headers=auditor)
        assert receipt.status_code == 200 and receipt.headers["cache-control"] == "no-store"
        assert receipt.json()["state"] == "validated" and receipt.json()["validated_at"] == validated_at
        assert datetime.fromisoformat(receipt.json()["provider_attempt_authorized_at"]) <= datetime.fromisoformat(validated_at)
        assert receipt.json()["delivery_confirmed"] is False and "합성" not in receipt.text
        assert receipt.json()["reserved_output_tokens"] == 32
        assert receipt.json()["policy_digest"] == first["policy_digest"]
        for wrong in (receipt_url.replace(f"/{APP}/", "/other-app/"),
                      receipt_url.replace(f"/{ENV}/", "/other-environment/"),
                      receipt_url.replace(f"/{ROUTE}/", "/other-endpoint/")):
            assert api.get(wrong, params=first_id, headers=auditor).status_code == 404
        assert api.get(receipt_url.replace(TENANT, "another-tenant"), params=first_id, headers=auditor).status_code == 403
        assert api.get(receipt_url, params={"request_id": "case-denied"}, headers=auditor).status_code == 404
        assert api.post(URL, json=first, headers=headers).status_code == 409
        assert len(calls) == 1 and calls[0][0] == "/v1/chat/completions"
        assert calls[0][2]["max_tokens"] == 32 and "tools" not in calls[0][2]
        status[0] = 302
        second = body("case-uncertain")
        assert api.post(URL, json=second, headers=headers).status_code == 422
        assert api.post(URL, json=second, headers=headers).status_code == 409
        assert api.post(URL, json=body("case-over-limit"), headers=headers).status_code == 422
        unresolved = api.get(receipt_url, params={"request_id": "case-uncertain"}, headers=auditor)
        assert unresolved.status_code == 200 and unresolved.json()["state"] == "reserved"
        assert unresolved.json()["validated_at"] is None and unresolved.json()["delivery_confirmed"] is False
        assert unresolved.json()["provider_attempt_authorized_at"] is not None
        assert len(calls) == 2
        doc["daily_dispatch_limit"] = 4
        doc["dispatch_budget"] = {"daily_output_tokens": 96, "unresolved_requests": 1}
        save()
        pending = api.post(URL, json=body("case-pending-cap"), headers=headers)
        assert pending.status_code == 422 and "unresolved dispatch reservations" in pending.text
        assert len(calls) == 2
        doc["dispatch_budget"]["daily_output_tokens"] = 64
        save()
        spent = api.post(URL, json=body("case-token-cap"), headers=headers)
        assert spent.status_code == 422 and "daily output reservation" in spent.text
        assert len(calls) == 2
        del doc["dispatch_budget"]
        doc["daily_dispatch_limit"] = 3
        save()
        status[0] = 200

        def receipt_unavailable(*_, **__):
            raise psycopg.OperationalError("Controlled validation receipt write failure")

        monkeypatch.setattr(hosted.ledger, "record_validated", receipt_unavailable)
        no_receipt = body("case-receipt-unavailable")
        refused = api.post(URL, json=no_receipt, headers=headers)
        assert refused.status_code == 422 and "합성 상담 요약" not in refused.text
        assert api.post(URL, json=no_receipt, headers=headers).status_code == 409
        assert len(calls) == 3

    with connect() as conn:
        conn.execute("SELECT set_config('sova.tenant_id', %s, true)", (TENANT,))
        rows = conn.execute("SELECT to_jsonb(d) FROM sova_control.ai_text_dispatches d ORDER BY request_id").fetchall()
        assert [row[0]["request_id"] for row in rows] == ["case-first", "case-receipt-unavailable", "case-uncertain"]
        assert [row[0]["reserved_output_tokens"] for row in rows] == [32, 32, 32]
        assert "합성 입력 자료" not in str(rows)
        validations = conn.execute("SELECT request_id, validated_at FROM sova_control.ai_text_validations").fetchall()
        assert validations == [("case-first", datetime.fromisoformat(validated_at))]
        conn.execute("SELECT set_config('sova.tenant_id', 'another-tenant', true)")
        assert conn.execute("SELECT count(*) FROM sova_control.ai_text_dispatches").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM sova_control.ai_text_validations").fetchone()[0] == 0


@pytest.mark.postgres_tls
def test_ai_security_hold_blocks_both_environments_and_suppresses_an_in_flight_result(
    postgres_database, tmp_path, now, completion_endpoint, monkeypatch,
):
    origin, ca, calls, _ = completion_endpoint
    dsn, role = postgres_database
    tenant = "tenant-held-ai"
    endpoint = ResourceScope(tenant, APP, ENV, ROUTE)
    source_url = URL.replace(TENANT, tenant)
    target_url = source_url.replace(f"/{ENV}/", "/private-target/")

    def connect():
        return psycopg.connect(dsn, user=role)

    token = tmp_path / "local-token"
    token.write_text("a" * 40)
    token.chmod(0o600)
    settings = tmp_path / "ai-hold-routes.json"
    settings.touch(mode=0o600)
    transport = {"origin": origin, "model": "pinned-summary", "ca_file": str(ca),
                 "ca_sha256": hashlib.sha256(ca.read_bytes()).hexdigest(), "token_file": str(token), "max_tokens": 32}
    initial = route_document(transport, now, deployment_sha256="a" * 64, evidence_sha256="b" * 64, tenant=tenant)
    initial["daily_dispatch_limit"] = 8
    second = json.loads(json.dumps(initial["routes"][0]))
    second["environment_id"] = "private-target"
    initial["routes"].append(second)
    settings.write_text(json.dumps(initial))
    ledger = PostgresAIDispatch(connect)
    hosted = HostedTextAI(str(settings), ledger=ledger, clock=lambda: datetime.now(UTC))
    actor = Principal("caller", tenant, frozenset({Role.AI_INVOKER}))
    holds = PostgresSecurityHolds(connect, tenant_id=tenant)
    revisions = RevisionSet(*("a" * 64,) * 4)

    def open_hold(hold_id):
        hold = SecurityHold(hold_id, ResourceScope(tenant, APP, "database-environment", "orders-db"),
                            "security", "Controlled protection review", datetime.now(UTC))
        holds.open_hold(hold)
        return hold

    def release(hold):
        holds.release_hold(APP, HoldRelease(hold.hold_id, hold.scope, revisions, 1, "requester", "approver",
            "Review complete", "independent-review", "c" * 64, hold.raised_at, hold.raised_at + timedelta(minutes=5)))

    def refresh(*, verify_endpoint):
        at = datetime.now(UTC).isoformat()
        for route in initial["routes"]:
            route["policy"]["issued_at"] = at
            route["policy"]["revision"] += 1
            if verify_endpoint:
                route["facts"]["observed_at"] = at
        settings.write_text(json.dumps(initial))

    with TestClient(create_app(None, lambda _: actor, ai_text=hosted)) as api:
        headers = {"authorization": "invoke"}

        def attempt(url, request_id):
            current = api.get(url, headers=headers).json()
            return api.post(url, headers=headers, json={"request_id": request_id, "text": "synthetic case",
                "deployment_revision": current["deployment_revision"], "policy_digest": current["policy_digest"]})

        active = open_hold("blocked-before-reservation")
        assert attempt(source_url, "held-source").status_code == 422
        assert attempt(target_url, "held-target").status_code == 422
        assert ledger.read_receipt(endpoint, "held-source") is None and not calls
        release(active)
        assert attempt(source_url, "stale-policy").status_code == 422
        refresh(verify_endpoint=False)
        assert attempt(target_url, "stale-observation").status_code == 422
        assert not calls

        refresh(verify_endpoint=True)
        original_reserve = ledger.reserve
        with monkeypatch.context() as checked:
            created = []

            def hold_after_reservation(*args, **kwargs):
                original_reserve(*args, **kwargs)
                created.append(open_hold("blocked-after-reservation"))

            checked.setattr(ledger, "reserve", hold_after_reservation)
            assert attempt(source_url, "held-before-send").status_code == 422
            assert len(created) == 1 and len(calls) == 0
            assert ledger.read_receipt(endpoint, "held-before-send")["state"] == "reserved"
            release(created[0])

        refresh(verify_endpoint=True)
        original_validation = ledger.record_validated
        with monkeypatch.context() as checked:
            created = []

            def hold_before_validation(*args, **kwargs):
                created.append(open_hold("blocked-after-response"))
                return original_validation(*args, **kwargs)

            checked.setattr(ledger, "record_validated", hold_before_validation)
            withheld = attempt(source_url, "held-before-delivery")
            assert withheld.status_code == 422 and "합성 상담 요약" not in withheld.text
            assert len(created) == 1 and len(calls) == 1
            assert ledger.read_receipt(endpoint, "held-before-delivery")["validated_at"] is None
            release(created[0])

        refresh(verify_endpoint=True)
        allowed = attempt(source_url, "fresh-after-release")
        assert allowed.status_code == 200 and allowed.json()["response"] == "합성 상담 요약"
        assert len(calls) == 2


@pytest.mark.parametrize("completion_endpoint", ["local-model.sova.invalid"], indirect=True)
def test_local_model_uses_pinned_address_and_verifies_the_registered_tls_name(
    postgres_database, tmp_path, now, completion_endpoint, monkeypatch,
):
    origin, ca, calls, _ = completion_endpoint
    host = urlsplit(origin)
    account = "tenant-ai-pinned-transport"
    dsn, role = postgres_database

    def connect():
        return psycopg.connect(dsn, user=role)

    resolved_names = []
    original_resolver = socket.getaddrinfo

    def reject_model_resolution(name, *args, **kwargs):
        if name in {"local-model.sova.invalid", "unexpected.sova.invalid"}:
            resolved_names.append(name)
            raise AssertionError("The model address must come from the registration")
        return original_resolver(name, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", reject_model_resolution)
    token, path = tmp_path / "token", tmp_path / "registration"
    token.write_text("c" * 32)
    token.chmod(0o600)
    route = {"origin": origin, "model": "pinned-summary", "ca_file": str(ca),
             "ca_sha256": hashlib.sha256(ca.read_bytes()).hexdigest(),
             "token_file": str(token), "max_tokens": 16}

    def register(binding):
        path.write_text(json.dumps(route_document(
            binding, now, tenant=account, deployment_sha256="b" * 64, evidence_sha256="a" * 64)))
        path.chmod(0o600)

    actor = Principal("caller", account, frozenset({Role.AI_INVOKER}))
    hosted = HostedTextAI(str(path), ledger=PostgresAIDispatch(connect), clock=lambda: now)
    app = create_app(ControlPlane(connect, settings=None, clock=lambda: now), lambda _: actor, ai_text=hosted)
    url = URL.replace(TENANT, account)
    with TestClient(app) as client:
        def dispatch(request_id):
            binding = client.get(url).json()
            return client.post(url, json={"request_id": request_id, "text": "synthetic",
                "policy_digest": binding["policy_digest"], "deployment_revision": binding["deployment_revision"]})

        register(route)
        assert client.get(url).status_code == 422
        register(route | {"network_address": "8.8.8.8"})
        assert client.get(url).status_code == 422
        register(route | {"network_address": "127.0.0.1"})
        received = dispatch("pinned")
        assert received.status_code == 200 and received.json()["response"] == "합성 상담 요약"
        assert len(calls) == 1 and calls[0][3] == host.netloc
        register(route | {"origin": f"https://unexpected.sova.invalid:{host.port}", "network_address": "127.0.0.1"})
        assert dispatch("wrong-certificate-name").status_code == 422
        assert len(calls) == 1 and resolved_names == []


def test_daily_input_budget_counts_utf8_and_is_atomic_across_environments(
        postgres_database, tmp_path, now, completion_endpoint):
    origin, ca, calls, _ = completion_endpoint
    token = tmp_path / "text-token"
    token.touch(mode=0o600)
    token.write_text("t" * 32)
    tenant = "tenant-ai-input-budget"
    doc = route_document({"origin": origin, "model": "pinned-summary", "ca_file": str(ca),
                          "ca_sha256": hashlib.sha256(ca.read_bytes()).hexdigest(), "token_file": str(token),
                          "max_tokens": 16}, now, deployment_sha256="b" * 64, evidence_sha256="a" * 64,
                         tenant=tenant)
    doc["daily_dispatch_limit"] = 4
    doc["dispatch_budget"] = {"daily_output_tokens": 64, "unresolved_requests": 3, "daily_input_bytes": 10}
    doc["routes"].append(doc["routes"][0] | {"environment_id": "private-target"})
    registration = tmp_path / "routes.json"
    registration.touch(mode=0o600)
    registration.write_text(json.dumps(doc))
    dsn, role = postgres_database
    ledger = PostgresAIDispatch(lambda: psycopg.connect(dsn, user=role))
    hosted = HostedTextAI(str(registration), ledger=ledger, clock=lambda: now)
    principal = Principal("caller", tenant, frozenset({Role.AI_INVOKER}))
    observer = Principal("auditor", tenant, frozenset({Role.AUDITOR}))
    app = create_app(None, {"invoke": principal, "audit": observer}.__getitem__, ai_text=hosted)
    source = URL.replace(TENANT, tenant)
    target = source.replace(f"/{ENV}/", "/private-target/")

    with TestClient(app) as api:
        headers = {"authorization": "invoke"}
        descriptors = {url: api.get(url, headers=headers).json() for url in (source, target)}

        def attempt(url, request_id, text):
            return api.post(url, headers=headers, json={"request_id": request_id, "text": text,
                **{key: descriptors[url][key] for key in ("deployment_revision", "policy_digest")}})

        with ThreadPoolExecutor(max_workers=2) as pool:
            submissions = [(source, "first", pool.submit(attempt, source, "first", "한글")),
                           (target, "second", pool.submit(attempt, target, "second", "일본"))]
            results = [(url, request_id, future.result()) for url, request_id, future in submissions]
        assert sorted(response.status_code for _, _, response in results) == [200, 422]
        assert "daily input byte reservation" in next(response.text for _, _, response in results if response.status_code == 422)
        assert len(calls) == 1
        assert attempt(target, "exact-boundary", "abcd").status_code == 200
        assert attempt(source, "over-boundary", "e").status_code == 422
        assert len(calls) == 2
        found = [(url, key) for url, key, response in results if response.status_code == 200]
        for url, key, size in ((*found[0], 6), (target, "exact-boundary", 4)):
            receipt = api.get(url + "/receipt", headers={"authorization": "audit"}, params={"request_id": key})
            assert receipt.status_code == 200 and receipt.json()["reserved_input_bytes"] == size
            assert "한글" not in receipt.text and "일본" not in receipt.text


def test_gemini_uses_only_the_approved_jurisdiction_and_discards_revoked_results(
        postgres_database, tmp_path, now, completion_endpoint):
    _, ca, _, _ = completion_endpoint
    dsn, role = postgres_database
    tenant = "tenant-vertex-gemini"
    scope = ResourceScope(tenant, APP, ENV, ROUTE)
    url = URL.replace(TENANT, tenant)
    token_path, registration = (tmp_path / name for name in ("gemini-token.json", "gemini.json"))
    credential = {"project_id": "qualified-test", "jurisdiction": "eu", "access_token": "test." + "a" * 40,
                  "expires_at": (now + timedelta(minutes=10)).isoformat()}
    transport = {"project_id": credential["project_id"], "jurisdiction": credential["jurisdiction"],
                 "model": "gemini-3.5-flash", "model_version": "gemini-3.5-flash-001", "ca_file": str(ca),
                 "ca_sha256": hashlib.sha256(ca.read_bytes()).hexdigest(), "token_file": str(token_path), "max_tokens": 16}
    doc = route_document(transport, now, deployment_sha256="b" * 64, evidence_sha256="a" * 64,
                         provider="vertex-gemini", tenant=tenant)
    doc["daily_dispatch_limit"] = 15
    binding = doc["routes"][0]
    for side in ("facts", "policy"):
        binding[side]["rules"] = {str(phase): ["eu"] for phase in DataPhase}

    def save(path, value):
        path.write_text(json.dumps(value))
        path.chmod(0o600)

    save(token_path, credential)
    save(registration, doc)
    calls, mode, at = [], ["ok"], [now]

    def provider(request):
        assert request.url == ("https://aiplatform.eu.rep.googleapis.com/v1/projects/qualified-test/locations/eu/"
                               "publishers/google/models/gemini-3.5-flash:generateContent")
        assert request.method == "POST" and request.headers["authorization"] == "Bearer " + credential["access_token"]
        assert json.loads(request.content) == {"contents": [{"role": "user", "parts": [{"text": "Synthetic text"}]}],
            "generationConfig": {"candidateCount": 1, "maxOutputTokens": 16}}
        calls.append(mode[0])
        if mode[0] == "redirect":
            return httpx.Response(302, headers={"location": "https://aiplatform.googleapis.com/unapproved"})
        response = {"modelVersion": transport["model_version"], "candidates": [{"finishReason": "STOP",
            "content": {"role": "model", "parts": [{"text": "Synthetic answer"}]}}],
            "usageMetadata": {"candidatesTokenCount": 4, "thoughtsTokenCount": 2}}
        if mode[0] == "thoughts":
            response["usageMetadata"]["thoughtsTokenCount"] = 15
        if mode[0] == "different-model":
            response["modelVersion"] = "changed"
        if mode[0] == "tool":
            response["candidates"][0]["content"]["parts"] = [{"functionCall": {"name": "unregistered"}}]
        if mode[0] == "withdrawn":
            binding["subjects"] = ["replacement"]
            save(registration, doc)
        if mode[0] == "expired-after-send":
            at[0] = now + timedelta(minutes=3)
        if mode[0] == "credential-expired-after-send":
            at[0] = now + timedelta(seconds=21)
        return httpx.Response(200, stream=JSONResponseStream(response))

    def connect():
        return psycopg.connect(dsn, user=role)

    principal = Principal("caller", tenant, frozenset({Role.AI_INVOKER}))
    hosted = HostedTextAI(str(registration), ledger=PostgresAIDispatch(connect), clock=lambda: at[0],
                          gemini_transport=httpx.MockTransport(provider))
    app = create_app(ControlPlane(connect, settings=None, clock=lambda: at[0]), lambda _: principal, ai_text=hosted)
    headers = {"authorization": "opaque-fixture"}
    with TestClient(app) as client:
        def body(request_id):
            current = client.get(url, headers=headers)
            assert current.status_code == 200
            return {"request_id": request_id, "text": "Synthetic text",
                    **{k: current.json()[k] for k in ("deployment_revision", "policy_digest")}}

        save(token_path, credential | {"expires_at": now.isoformat()})
        assert client.post(url, headers=headers, json=body("expired-token")).status_code == 422
        save(token_path, credential)
        binding["facts"]["rules"]["processing"] = ["us"]
        save(registration, doc)
        assert client.post(url, headers=headers, json=body("wrong-region")).status_code == 422
        assert not calls
        binding["facts"]["rules"]["processing"] = ["eu"]
        save(registration, doc)

        for name, expected in (("ok", 200), ("different-model", 422), ("tool", 422), ("thoughts", 422),
                               ("redirect", 422), ("withdrawn", 404), ("expired-after-send", 422),
                               ("credential-expired-after-send", 422)):
            mode[0] = name
            if name == "credential-expired-after-send":
                save(token_path, credential | {"expires_at": (now + timedelta(seconds=20)).isoformat()})
            request = body(name)
            response = client.post(url, headers=headers, json=request)
            assert response.status_code == expected, response.text
            if expected == 200:
                assert response.json()["response"] == "Synthetic answer"
            else:
                assert "Synthetic answer" not in response.text
            binding["subjects"] = ["caller"]
            at[0] = now
            save(registration, doc)
            save(token_path, credential)
            assert client.post(url, headers=headers, json=request).status_code == 409
        assert calls == ["ok", "different-model", "tool", "thoughts", "redirect", "withdrawn", "expired-after-send",
                         "credential-expired-after-send"]

    with connect() as conn:
        conn.execute("SELECT set_config('sova.tenant_id', %s, true)", (scope.tenant_id,))
        rows = conn.execute("SELECT to_jsonb(d) FROM sova_control.ai_text_dispatches d").fetchall()
        assert len(rows) == len(calls) + 1  # Expired token still has its unique pre-dispatch reservation.
        assert "Synthetic text" not in str(rows) and credential["access_token"] not in str(rows)


def test_azure_text_checks_private_deployment_and_uses_distinct_credentials_before_payload(
        postgres_database, tmp_path, now, completion_endpoint):
    _, ca, _, _ = completion_endpoint
    dsn, role = postgres_database
    tenant = "tenant-azure-openai"
    url = URL.replace(TENANT, tenant)
    subscription, account = "0327bb67-1888-4857-85d1-05d8e35b45c3", "regional-fixture"
    account_id = f"/subscriptions/{subscription}/resourceGroups/sova/providers/Microsoft.CognitiveServices/accounts/{account}"
    origin = f"https://{account}.openai.azure.com"
    deployment_id = f"{account_id}/deployments/chat-deployed"
    private_endpoint = f"/subscriptions/{subscription}/resourceGroups/network/providers/Microsoft.Network/privateEndpoints/orders-ai"
    private_address = "10.20.30.40"
    expected = {"format": "OpenAI", "name": "gpt-4o-mini", "version": "2024-07-18"}
    paths = {name: tmp_path / name for name in ("arm-token", "inference-token", "route")}
    tokens = {ARM_SCOPE: "a" * 40, OPENAI_SCOPE: "b" * 40}

    def token_file(key, audience, expires_after=timedelta(minutes=30)):
        paths[key].write_text(json.dumps({"scope": audience, "token": tokens[audience],
                                         "expires_on": int((now + expires_after).timestamp())}))
        paths[key].chmod(0o600)

    token_file("arm-token", ARM_SCOPE)
    token_file("inference-token", OPENAI_SCOPE)
    doc = route_document({"arm": {"resource_id": deployment_id, "subscription": subscription, "resource_group": "sova",
        "account": account, "name": "chat-deployed", "region": "koreacentral",
        "private_endpoint_id": private_endpoint, "private_endpoint_address": private_address},
        "model_descriptor_sha256": hashlib.sha256(canonical_json(expected).encode()).hexdigest(),
        "response_model": "gpt-4o-mini-2024-07-18", "arm_token_file": str(paths["arm-token"]),
        "inference_token_file": str(paths["inference-token"]), "ca_file": str(ca), "max_tokens": 24,
        "ca_sha256": hashlib.sha256(ca.read_bytes()).hexdigest()}, now, deployment_sha256="b" * 64,
        evidence_sha256="a" * 64, provider="azure-openai", tenant=tenant)
    doc["daily_dispatch_limit"] = 20
    for side in ("facts", "policy"):
        doc["routes"][0][side]["rules"] = {str(phase): ["azure-korea"] for phase in DataPhase}
    paths["route"].write_text(json.dumps(doc))
    paths["route"].chmod(0o600)
    modes, at, arm_calls, inference_calls = ["ok"], [now], [], []

    def observe(request):
        assert request.method == "GET" and request.url.host == "management.azure.com"
        assert not request.content
        version = "2026-03-01" if request.url.path == private_endpoint else "2025-06-01"
        assert request.url.params["api-version"] == version
        assert request.headers["authorization"] == "Bearer " + tokens[ARM_SCOPE]
        arm_calls.append(request.url.path)
        if request.url.path == account_id:
            props = {"endpoint": origin + "/", "disableLocalAuth": True, "publicNetworkAccess": "Disabled"}
            if modes[0] == "endpoint-changed":
                props["endpoint"] = "https://other.openai.azure.com/"
            if modes[0] == "public-network" or (modes[0] == "public-after-send" and modes[0] in inference_calls):
                props["publicNetworkAccess"] = "Enabled"
            doc = {"id": account_id, "type": "Microsoft.CognitiveServices/accounts", "location": "koreacentral",
                   "kind": "OpenAI", "properties": props}
        elif request.url.path == deployment_id:
            assert request.url.path == deployment_id
            model = expected if modes[0] != "model-changed" else expected | {"version": "changed"}
            doc = {"id": deployment_id, "type": "Microsoft.CognitiveServices/accounts/deployments",
                   "sku": {"name": "GlobalStandard" if modes[0] == "global" else "Standard"}, "properties": {
                        "model": model, "provisioningState": "Succeeded", "versionUpgradeOption":
                            "OnceNewDefaultVersionAvailable" if modes[0] == "auto-upgrade" else "NoAutoUpgrade"}}
        else:
            assert request.url.path == private_endpoint
            mode = modes[0]
            link = {"properties": {"privateLinkServiceId": account_id if mode != "link-to-other-account" else account_id + "-other",
                                   "groupIds": ["account"], "privateLinkServiceConnectionState": {
                                       "status": "Pending" if mode == "link-pending" else "Approved",
                                       "actionsRequired": "None"}}}
            dns = {"fqdn": account + ".privatelink.openai.azure.com",
                   "ipAddresses": ["10.20.30.41" if mode == "address-changed" else private_address]}
            doc = {"id": private_endpoint, "type": "Microsoft.Network/privateEndpoints",
                   "properties": {"provisioningState": "Succeeded", "privateLinkServiceConnections": [link],
                                  "customDnsConfigs": [dns, dns] if mode == "duplicate-address" else [dns]}}
            if mode == "manual":
                doc["properties"]["manualPrivateLinkServiceConnections"] = doc["properties"].pop("privateLinkServiceConnections")
        return httpx.Response(200, stream=JSONResponseStream(doc))

    def infer(request):
        assert request.method == "POST" and request.url == f"https://{private_address}/openai/v1/chat/completions"
        assert request.headers["Host"] == account + ".openai.azure.com"
        assert request.extensions["sni_hostname"] == account + ".openai.azure.com"
        assert request.headers["authorization"] == "Bearer " + tokens[OPENAI_SCOPE]
        assert json.loads(request.content) == {"model": "chat-deployed", "stream": False, "store": False, "n": 1,
            "max_completion_tokens": 24, "messages": [{"role": "user", "content": "Fixture prompt"}]}
        inference_calls.append(modes[0])
        if modes[0] == "credential-expired-after-send":
            at[0] = now + timedelta(seconds=21)
        return httpx.Response(200, stream=JSONResponseStream({"model": "wrong" if modes[0] == "wrong-response" else "gpt-4o-mini-2024-07-18",
            "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "Fixture answer"}}],
            "usage": {"completion_tokens": 4}}))

    def connect():
        return psycopg.connect(dsn, user=role)

    principal = Principal("caller", tenant, frozenset({Role.AI_INVOKER}))
    hosted = HostedTextAI(str(paths["route"]), ledger=PostgresAIDispatch(connect),
        clock=lambda: at[0], azure_inventory_transport=httpx.MockTransport(observe), azure_inference_transport=httpx.MockTransport(infer))
    app = create_app(ControlPlane(connect, settings=None, clock=lambda: at[0]), lambda _: principal, ai_text=hosted)
    headers = {"authorization": "fixture"}
    with TestClient(app) as client:
        binding = client.get(url, headers=headers).json()
        cases = ("ok", "manual", "global", "endpoint-changed", "public-network", "model-changed", "auto-upgrade",
                 "incorrect-audience", "link-pending", "link-to-other-account", "address-changed",
                 "duplicate-address", "wrong-response", "credential-expired-after-send", "public-after-send")
        for mode in cases:
            modes[0] = mode
            if mode == "incorrect-audience":
                token_file("inference-token", ARM_SCOPE)
            if mode == "credential-expired-after-send":
                token_file("inference-token", OPENAI_SCOPE, expires_after=timedelta(seconds=20))
            request = {"request_id": mode, "text": "Fixture prompt", "deployment_revision": binding["deployment_revision"],
                       "policy_digest": binding["policy_digest"]}
            reply = client.post(url, json=request, headers=headers)
            assert reply.status_code == (200 if mode in ("ok", "manual") else 422), reply.text
            if mode == "public-after-send":
                assert "deployment changed during inference" in reply.text and "Fixture answer" not in reply.text
            at[0] = now
            assert client.post(url, json=request, headers=headers).status_code == 409
            if mode in ("incorrect-audience", "credential-expired-after-send"):
                token_file("inference-token", OPENAI_SCOPE)
        expected_arm_reads = [account_id, deployment_id, private_endpoint] * (len(cases) + 3)
        assert arm_calls == expected_arm_reads
        assert inference_calls == ["ok", "manual", "wrong-response", "credential-expired-after-send", "public-after-send"]
        arm = doc["routes"][0]["transport"]["arm"]
        arm["private_endpoint_address"] = "8.8.8.8"
        paths["route"].write_text(json.dumps(doc))
        assert client.get(url, headers=headers).status_code == 422
        arm.pop("private_endpoint_address")
        paths["route"].write_text(json.dumps(doc))
        assert client.get(url, headers=headers).status_code == 422
        arm.pop("private_endpoint_id")
        paths["route"].write_text(json.dumps(doc))
        legacy = client.get(url, headers=headers)
        assert legacy.status_code == 200
        assert client.post(url, headers=headers, json={
            "request_id": "legacy", "text": "Fixture prompt", "deployment_revision": legacy.json()["deployment_revision"],
            "policy_digest": legacy.json()["policy_digest"],
        }).status_code == 422
        assert arm_calls == expected_arm_reads


@pytest.mark.postgres_tls
def test_local_dispatch_reaches_the_registered_model_once(postgres_database, tmp_path, now):
    from dataclasses import replace

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from sova.adapters.ed25519_evidence import Ed25519EvidenceSigner
    from sova.adapters.postgres_evidence_observations import observation_text
    from sova.adapters.postgres_migration_programs import PostgresMigrationProgramRepository
    from sova.adapters.postgres_plans import PostgresLifecycleRepository
    from sova.adapters.postgres_verifier_registry import PostgresVerifierRegistry
    from sova.adapters.registration.registry_codec import encode
    from sova.application.service_contracts import example_service_contract
    from sova.domain import ai_dispatch_evidence
    from sova.domain.evidence import EvidenceRecord, Gate, VerificationObligation, VerificationResult
    from sova.domain.migration_program import MigrationArea, ProgramRequirement, bind_program_observation, six_area_program
    from sova.domain.service_contracts import ServiceContract
    from sova.domain.signed_evidence import VerifierTrust
    from sova.domain.verifier_registry import VerifierTrustChange
    from sova.service.ai_text import _binding
    from sova.service.operational_reads import OperationalReadModels

    location = os.environ.get("SOVA_TEST_LOCAL_MODEL_CONFIG")
    if not location:
        pytest.skip("An isolated, run-owned local model serving configuration is required")
    config = json.loads(private_text(location))
    transport = config["transport"]
    provider = config.get("provider", "vllm")
    metric = {"vllm": "vllm:request_success_total", "llama-cpp": "llamacpp:tokens_predicted_total"}[provider]
    tenant = "tenant-ai-live"
    live_url = f"/v1/tenants/{tenant}/applications/{APP}/environments/{ENV}/ai/{ROUTE}"
    origin = transport["origin"]
    endpoint = urlsplit(origin)
    assert endpoint.scheme == "https" and endpoint.hostname in ("localhost", "127.0.0.1")
    assert endpoint.path == "" and endpoint.port and not endpoint.username and not endpoint.fragment and not endpoint.query
    dsn, role = postgres_database

    def connect():
        return psycopg.connect(dsn, user=role)

    def completion_counter():
        ca = private_text(transport["ca_file"])
        assert hashlib.sha256(ca.encode()).hexdigest() == transport["ca_sha256"]
        tls = ssl.create_default_context(cadata=ca)
        token = private_text(transport["token_file"]).strip()
        with httpx.Client(verify=tls, trust_env=False, timeout=5) as probe:
            response = probe.get(origin + "/metrics", headers={"authorization": "Bearer " + token})
            response.raise_for_status()
        return sum(float(line.split()[-1]) for line in response.text.splitlines()
                   if line.startswith((metric + "{", metric + " ")))

    def save(doc):
        source.write_text(json.dumps(doc))
        source.chmod(0o600)

    source = tmp_path / "route.json"
    good = route_document(transport, now, deployment_sha256=config["deployment_sha256"],
                          evidence_sha256=config["evidence_sha256"], provider=provider, tenant=tenant)
    save(good)
    actor = Principal("caller", tenant, frozenset({Role.AI_INVOKER}))
    ledger = PostgresAIDispatch(connect)
    hosted = HostedTextAI(str(source), ledger=ledger, clock=lambda: now)
    control = ControlPlane(connect, settings=None, clock=lambda: datetime.now(UTC))
    app = create_app(control, lambda _: actor, ai_text=hosted)
    configured = _binding(good["routes"][0])
    target = ResourceScope(tenant, APP, ENV, "orders")
    ai_policy = {"endpoint_id": ROUTE, "policy_digest": configured.policy.fingerprint,
                 "deployment_revision": configured.endpoint.deployment_revision, "samples": 1, "max_age_seconds": 60}
    document = example_service_contract().document
    document["metadata"].update(tenant_id=tenant, id=APP)
    document["spec"]["security"]["program_gate_required"] = True
    document["spec"]["operations"][ai_dispatch_evidence.POLICY_FIELD] = ai_policy
    contract = ServiceContract.from_document(document)
    control.register(Principal("registrar", tenant, frozenset({Role.REGISTRAR})), "service_contract", APP,
                     encode(contract), expected_revision=0)
    run = {"run_id": "local-ai-policy-qualification", "cutover_operation_id": "local-ai-shift", "postcheck_operation_id": "local-ai-watch"}
    issued, deadline = datetime.now(UTC) - timedelta(seconds=1), datetime.now(UTC) + timedelta(minutes=2)
    base = six_area_program(replace(target, environment_id="source"), target, RevisionSet(*("a" * 64,) * 4),
                            issued_at=issued, valid_until=deadline, run=run)
    signer = Ed25519EvidenceSigner(Ed25519PrivateKey.generate(), issuer_id="local-ai-qualifier", key_id="qualified-ai")
    obligation = VerificationObligation(ai_dispatch_evidence.OBLIGATION, target, Gate.BEHAVIOR, ai_dispatch_evidence.VERIFIER)
    issuers = {item.obligation.verifier_version: "other-observer" for item in base.requirements}
    issuers[obligation.verifier_version] = signer.issuer_id
    program = replace(base, requirements=base.requirements + (ProgramRequirement(MigrationArea.AI_RESIDENCY, obligation, "Local AI dispatch"),),
        verifier_issuers=tuple(sorted(issuers.items())), service_contract_digest=contract.fingerprint)
    PostgresMigrationProgramRepository(PostgresLifecycleRepository(connect, tenant_id=tenant)).save_program(program, actor_id="registrar")
    PostgresVerifierRegistry(connect, tenant_id=tenant, application_id=APP).publish(VerifierTrustChange(
        tenant, APP, 1, VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex, (target,),
            (obligation.verifier_version,), issued, deadline), "security-requester", "security-approver",
        "Independent local AI observation", issued, deadline))
    request_id, = ai_dispatch_evidence.request_ids(program, ai_policy)
    prompt = "Reply with one short sentence: an apple and a pear are fruits."
    before = completion_counter()
    with TestClient(app) as api:
        headers = {"authorization": "local-synthetic-test"}
        registered = api.get(live_url, headers=headers)
        assert registered.status_code == 200, registered.text
        route = registered.json()
        body = {"request_id": request_id, "text": prompt,
                **{field: route[field] for field in ("deployment_revision", "policy_digest")}}
        denied = json.loads(json.dumps(good))
        denied["routes"][0]["facts"]["rules"]["storage"] = ["outside-fixture-zone"]
        save(denied)
        mismatch = api.get(live_url, headers=headers).json()
        denied_body = {**body, "deployment_revision": mismatch["deployment_revision"]}
        assert api.post(live_url, headers=headers, json=denied_body).status_code == 422
        assert completion_counter() == before
        save(good)
        result = api.post(live_url, headers=headers, json=body)
        assert result.status_code == 200, result.text
        assert len(result.json()["response"].strip()) > 0
        assert prompt not in json.dumps(result.json()["receipt"])
        after = completion_counter()
        assert 0 < after - before <= transport["max_tokens"]
        if provider == "vllm":
            assert after == before + 1
        assert api.post(live_url, headers=headers, json=body).status_code == 409
        assert completion_counter() == after

    with connect() as conn:
        conn.execute("SELECT set_config('sova.tenant_id', %s, true)", (tenant,))
        rows = conn.execute("SELECT to_jsonb(d) FROM sova_control.ai_text_dispatches d").fetchall()
        assert [row[0]["request_id"] for row in rows] == [request_id]
        assert prompt not in json.dumps(rows)
    observed = ai_dispatch_evidence.summarize_receipts([ledger.read_receipt(configured.endpoint.scope, request_id)],
                                                        program, ai_policy)
    observed_at = datetime.fromisoformat(observed["last_validated_at"])
    artifact = bind_program_observation(program, contract.fingerprint, obligation.obligation_id, observed, run=run)
    record = EvidenceRecord("local-ai-attempt", obligation.obligation_id, target, program.revisions, obligation.verifier_version,
        observed_at, ai_dispatch_evidence.expiry(observed, program, ai_policy), VerificationResult.PASS, ai_dispatch_evidence.METHOD,
        hashlib.sha256(observation_text(artifact).encode()).hexdigest())
    readers = OperationalReadModels([{"tenant_id": tenant, "application_id": APP, "health": None, "cost": None,
        "migration_program": {"program_sha256": program.fingerprint, "run": run, "issuers": issuers,
                              "contract_sha256": contract.fingerprint}}])
    attestor = Principal("observer", tenant, frozenset({Role.ATTESTOR}))
    control.publish_migration_observation(attestor, APP, readers,
        {"envelope": signer.sign(record, issued_at=observed_at).document, "artifact": artifact})
    readback = control.migration_readiness(Principal("auditor", tenant, frozenset({Role.AUDITOR})), APP, readers)["report"]
    result = next(row for area in readback["areas"] for row in area["requirements"] if row["id"] == obligation.obligation_id)
    assert result["result"] == "pass" and result["proof"]["ai_dispatch_evidence"]["verified_requests"] == 1
    if directory := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS"):
        evidence = {"block_before_dispatch": True, "duplicate_http_status": 409, "provider": provider,
                    "provider_counter": metric, "provider_counter_delta": after - before,
                    "reservation_count": len(rows), "prompt_in_reservation": False,
                    "program_bound_receipt": observed["receipt_set_sha256"],
                    "deployment_sha256": config["deployment_sha256"], "evidence_sha256": config["evidence_sha256"],
                    "customer_residency_qualified": False}
        dest = Path(directory) / "local-model-dispatch.json"
        with os.fdopen(os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as file:
            json.dump(evidence, file, indent=2)
            file.write("\n")


@pytest.mark.postgres_tls
@pytest.mark.parametrize("profile", MODEL_QUALITY_PROFILES)
def test_local_model_quality_for_synthetic_ticket_classification(postgres_database, tmp_path, now, profile):
    from math import ceil
    import time
    from qualification_ai_quality import LocalModelQualityRun
    from sova.service.ai_text import _binding

    config_path = os.environ.get("SOVA_TEST_LOCAL_MODEL_CONFIG")
    if not config_path or os.environ.get("SOVA_TEST_LOCAL_MODEL_QUALITY") != "1":
        pytest.skip("Opt in to quality evaluation with an isolated, run-owned local model")
    multilingual = profile != "english-six"
    default = "multilingual-54" if os.environ.get("SOVA_TEST_LOCAL_MODEL_MULTILINGUAL") == "1" else "english-six"
    if profile != os.environ.get("SOVA_TEST_LOCAL_MODEL_QUALITY_PROFILE", default):
        pytest.skip("Only the explicitly selected synthetic quality profile is qualified")
    config = json.loads(private_text(config_path))
    transport, provider = config["transport"], config.get("provider", "vllm")
    endpoint = urlsplit(transport["origin"])
    assert endpoint.scheme == "https" and endpoint.hostname in ("localhost", "127.0.0.1")
    assert endpoint.path == "" and endpoint.port and not endpoint.username and not endpoint.fragment and not endpoint.query
    cases = (
        ("en", "Password reset link expired", "login"),
        ("en", "My account sign in stopped working", "login"),
        ("en", "I was charged twice for my order", "billing"),
        ("en", "Please send a copy of my invoice", "billing"),
        ("en", "What time is telephone support open?", "other"),
        ("en", "How do I change my display language?", "other"),
    )
    prefix = "Classify the ticket as login, billing, or other. Reply with exactly one lowercase label. Ticket: "
    suffix = ""
    required_correct = 5
    maximum_case_ms = 1 if profile == "latency-block-54" else 10_000
    thresholds = None
    if multilingual:
        candidate_sets = {"multilingual-exact-54": MULTILINGUAL_TICKETS,
                          "multilingual-holdout-27": MULTILINGUAL_TICKETS_HOLDOUT,
                          "multilingual-transfer-18": MULTILINGUAL_TICKETS_TRANSFER,
                          "multilingual-primary-request-18": MULTILINGUAL_TICKETS_PRIMARY_REQUEST}
        candidate = profile in candidate_sets
        tickets = candidate_sets.get(profile, MULTILINGUAL_TICKETS)
        cases = tuple((locale, text, label) for locale, labels in tickets.items()
                      for label, examples in labels.items() for text in examples)
        prefix = ("Classify the support ticket. login = cannot access account. billing = charges, invoices, payments, refunds. "
                  "other = everything else. Reply with exactly one lowercase label. Ticket: ")
        required_correct = len(cases) if candidate or profile == "accuracy-block-54" else 45
        thresholds = {locale: 15 for locale in tickets}
        thresholds.update({f"{locale}-{label}": 4 for locale, labels in tickets.items() for label in labels})
        if candidate:
            prefix, suffix = CANDIDATE_CLASSIFICATION_PREFIX, CANDIDATE_CLASSIFICATION_SUFFIX
            thresholds = {locale: sum(map(len, labels.values())) for locale, labels in tickets.items()}
            thresholds.update({f"{locale}-{label}": len(examples) for locale, labels in tickets.items()
                               for label, examples in labels.items()})
    dataset_binding = {"instructions": prefix, "cases": cases}
    if suffix:
        dataset_binding["suffix"] = suffix
    dataset = hashlib.sha256(json.dumps(dataset_binding, separators=(",", ":")).encode()).hexdigest()
    requests = [(locale, prefix + text + suffix, label) for locale, text, label in cases]
    tenant = "tenant-ai-quality-" + profile
    document = route_document(transport, now, deployment_sha256=config["deployment_sha256"],
                              evidence_sha256=config["evidence_sha256"], provider=provider, tenant=tenant)
    document["daily_dispatch_limit"] = len(cases) + 1
    token_budget = len(cases) * transport["max_tokens"]
    document["dispatch_budget"] = {"daily_output_tokens": token_budget, "unresolved_requests": 1}
    path = tmp_path / "quality-route.json"
    path.write_text(json.dumps(document))
    path.chmod(0o600)
    dsn, role = postgres_database

    def connect():
        return psycopg.connect(dsn, user=role)

    ledger = PostgresAIDispatch(connect)
    local = HostedTextAI(str(path), ledger=ledger, clock=lambda: now)
    actor = Principal("caller", tenant, frozenset({Role.AI_INVOKER}))
    url = f"/v1/tenants/{tenant}/applications/{APP}/environments/{ENV}/ai/{ROUTE}"
    results = []
    outcomes = []
    rejection_reasons = {
        "Model did not return complete assistant text": "model_response_incomplete",
        "Bounded assistant text required": "model_response_empty",
        "Text response does not match the approved model": "model_response_mismatch",
        "Local model route unavailable or response unverified": "model_transport_unverified",
        "AI application has too many unresolved dispatch reservations": "unresolved_dispatch_limit",
        "AI application daily output reservation reached": "output_budget",
    }
    with TestClient(create_app(ControlPlane(connect, settings=None, clock=lambda: now), lambda _: actor, ai_text=local)) as api:
        headers = {"authorization": "local-synthetic-classification"}
        registered = api.get(url, headers=headers)
        assert registered.status_code == 200, registered.text
        route = registered.json()
        binding = {field: route[field] for field in ("deployment_revision", "policy_digest")}
        scope = _binding(document["routes"][0]).endpoint.scope
        enrolled_quality = LocalModelQualityRun(connect, scope, route, requests,
            minimum_correct=required_correct, group_thresholds=thresholds, maximum_case_ms=maximum_case_ms)
        request_ids = enrolled_quality.request_ids
        for index, (locale, prompt, label) in enumerate(requests):
            case = f"ticket-{index + 1:02d}"
            start = time.monotonic()
            response = api.post(url, headers=headers,
                                json=binding | {"request_id": request_ids[index], "text": prompt})
            ms = round((time.monotonic() - start) * 1000, 3)
            body = response.json()
            result = body.get("response", "").strip() if response.status_code == 200 else ""
            rejection = (None if response.status_code == 200
                         else rejection_reasons.get(body.get("error"), "other_redacted_failure"))
            outcomes.append({"request_id": request_ids[index], "input_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
                             "output_sha256": hashlib.sha256(result.encode()).hexdigest(), "elapsed_ms": max(1, ceil(ms))})
            results.append({"case": case, "locale": locale, "expected_class": label,
                            "http_status": response.status_code, "elapsed_ms": ms, "rejection": rejection,
                            "correct": result == label, "valid_label": result in {"login", "billing", "other"}})
        denied = api.post(url, headers=headers, json=binding | {"request_id": "over-budget", "text": requests[0][1]})

    with connect() as conn:
        conn.execute("SELECT set_config('sova.tenant_id', %s, true)", (tenant,))
        stored = conn.execute("SELECT request_id,to_jsonb(d) FROM sova_control.ai_text_dispatches d ORDER BY request_id").fetchall()
        validations = conn.execute("""SELECT v.request_id, v.validated_at >= d.reserved_at,
                to_jsonb(v) - 'validated_at' - 'request_id' - 'tenant_id' - 'application_id'
            FROM sova_control.ai_text_validations v JOIN sova_control.ai_text_dispatches d
            USING (tenant_id, application_id, request_id) ORDER BY v.request_id""").fetchall()
    correct = sum(item["correct"] for item in results)
    all_returned = all(item["http_status"] == 200 for item in results)
    by_locale = {locale: {label: sum(item["correct"] for item in results
                                    if item["locale"] == locale and item["expected_class"] == label)
                          for label in ("login", "billing", "other")} for locale in {case[0] for case in cases}}
    accepted = all_returned and correct >= required_correct and max(row["elapsed_ms"] for row in outcomes) <= maximum_case_ms
    if thresholds:
        accepted &= all(sum(counts.values()) >= thresholds[locale]
                        and all(count >= thresholds[f"{locale}-{label}"] for label, count in counts.items())
                        for locale, counts in by_locale.items())
    quality_proof = None
    quality_error = None
    if all_returned:
        receipts = [ledger.read_receipt(scope, request_id) for request_id in request_ids]
        try:
            quality_proof = enrolled_quality.publish(receipts, outcomes)
        except ContractError as error:
            quality_error = str(error)
    if directory := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS"):
        dest = Path(directory) / "local-model-classification.json"
        report = {"provider": provider, "profile": profile, "dataset_sha256": dataset,
                  "deployment_sha256": config["deployment_sha256"], "correct_by_locale_and_class": by_locale,
                  "tested": len(cases), "correct": correct, "required_correct": required_correct,
                  "maximum_case_ms": maximum_case_ms, "customer_quality_qualified": False,
                  "eligible_for_this_synthetic_task": accepted, "qualifies_residency": False, "cases": results,
                  "budget_excess_status": denied.status_code, "durable_reservations": len(stored),
                  "durable_validations": len(validations), "prompt_or_output_in_validation": False,
                  "same_run_quality_evidence": quality_proof, "same_run_quality_error": quality_error,
                  "daily_output_token_budget": token_budget,
                  "reserved_output_tokens": sum(row[1]["reserved_output_tokens"] for row in stored)}
        with os.fdopen(os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as file:
            json.dump(report, file, indent=2)
            file.write("\n")
    assert all(text not in repr(stored) for _, text, _ in cases)
    assert validations == [(request_ids[index], True, {}) for index, item in enumerate(results) if item["http_status"] == 200]
    assert denied.status_code == 422
    assert all_returned, [item["rejection"] for item in results if item["rejection"]]
    assert quality_proof is not None, quality_error
    assert "daily output reservation" in denied.text
    assert [row[0] for row in stored] == list(request_ids)
    assert sum(row[1]["reserved_output_tokens"] for row in stored) == token_budget
    if profile == "latency-block-54":
        assert not accepted and quality_proof["verification_result"] == "fail"
        assert quality_proof["longest_case_ms"] > maximum_case_ms
    elif profile == "accuracy-block-54":
        assert not accepted and quality_proof["verification_result"] == "fail"
        assert quality_proof["correct"] < required_correct and quality_proof["longest_case_ms"] <= maximum_case_ms
    else:
        assert accepted and quality_proof["verification_result"] == "pass"


def test_shared_application_reservation_does_not_replay_across_processes(postgres_database):
    from types import SimpleNamespace

    dsn, role = postgres_database
    scope = ResourceScope("tenant-parallel", APP, ENV, ROUTE)

    def reserve_once():
        repo = PostgresAIDispatch(lambda: psycopg.connect(dsn, user=role))
        try:
            repo.reserve(scope, request_id="concurrent", daily_limit=2,
                         endpoint=SimpleNamespace(endpoint_id=ROUTE, deployment_revision="b" * 64),
                         policy=SimpleNamespace(fingerprint="a" * 64))
        except RepositoryConflict:
            return False
        return True

    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(lambda _: reserve_once(), range(3))).count(True) == 1


def test_output_reservation_cap_spans_environments_and_charges_legacy_rows_conservatively(postgres_database):
    from types import SimpleNamespace
    from sova.domain.contracts import ContractError

    dsn, role = postgres_database
    tenant = "tenant-output-budget"
    policy = SimpleNamespace(fingerprint="a" * 64)
    endpoint = SimpleNamespace(endpoint_id=ROUTE, deployment_revision="b" * 64)

    def connect():
        return psycopg.connect(dsn, user=role)

    # Row shape used before environment and token accounting migrations.
    with connect() as connection:
        connection.execute("SELECT set_config('sova.tenant_id',%s,true)", (tenant,))
        connection.execute("""INSERT INTO sova_control.ai_text_dispatches
            (tenant_id,application_id,request_id,endpoint_id,policy_digest,deployment_revision)
            VALUES(%s,%s,'legacy',%s,%s,%s)""",
                           (tenant, APP, ROUTE, policy.fingerprint, endpoint.deployment_revision))

    def attempt(n):
        ledger = PostgresAIDispatch(connect)
        scope = ResourceScope(tenant, APP, f"env-{n}", ROUTE)
        key = f"output-{n}"
        try:
            ledger.reserve(scope, request_id=key, daily_limit=5, endpoint=endpoint, policy=policy,
                           output_tokens=32, daily_token_limit=576)
        except ContractError as error:
            assert "daily output reservation" in str(error)
            assert ledger.read_receipt(scope, key) is None
            return False
        assert ledger.read_receipt(scope, key)["reserved_output_tokens"] == 32
        return True

    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(attempt, range(3))).count(True) == 2


@pytest.mark.parametrize("deadline", ["transport", "policy"])
def test_model_deadline_covers_response_body_and_keeps_one_reservation(
        postgres_database, tmp_path, now, completion_endpoint, monkeypatch, deadline):
    from sova.adapters import ai_text_routes

    if deadline == "transport":
        monkeypatch.setattr(ai_text_routes, "_LOCAL_RESPONSE_SECONDS", 1.0)
    origin, cert, calls, status = completion_endpoint
    status[0] = "stalled-body"
    dsn, role = postgres_database

    def connect():
        return psycopg.connect(dsn, user=role)

    scope = ResourceScope("tenant-deadline", APP, ENV, ROUTE)
    url = f"/v1/tenants/{scope.tenant_id}/applications/{APP}/environments/{ENV}/ai/{ROUTE}"
    token = tmp_path / "token"
    token.write_text("c" * 32)
    token.chmod(0o600)
    path = tmp_path / "route.json"
    document = route_document({"origin": origin, "model": "pinned-summary", "ca_file": str(cert),
        "ca_sha256": hashlib.sha256(cert.read_bytes()).hexdigest(), "token_file": str(token), "max_tokens": 32},
        now, deployment_sha256="b" * 64, evidence_sha256="a" * 64, tenant=scope.tenant_id)
    if deadline == "policy":
        document["routes"][0]["policy"]["valid_until"] = (now + timedelta(seconds=2)).isoformat()
    path.write_text(json.dumps(document))
    path.chmod(0o600)
    actor = Principal("caller", scope.tenant_id, frozenset({Role.AI_INVOKER}))
    hosted = HostedTextAI(str(path), ledger=PostgresAIDispatch(connect), clock=lambda: now)
    app = create_app(ControlPlane(connect, settings=None, clock=lambda: now), lambda _: actor, ai_text=hosted)
    headers = {"authorization": "local-synthetic-test"}
    with TestClient(app) as api:
        route = api.get(url, headers=headers).json()
        body = {"request_id": f"stalled-body-{deadline}", "text": "Synthetic fruit summary",
                **{field: route[field] for field in ("deployment_revision", "policy_digest")}}
        started = time.monotonic()
        assert api.post(url, headers=headers, json=body).status_code == 422
        assert time.monotonic() - started < 4
        assert api.post(url, headers=headers, json=body).status_code == 409
        assert len(calls) == 1
    receipt = PostgresAIDispatch(connect).read_receipt(scope, body["request_id"])
    assert receipt["state"] == "reserved" and receipt["validated_at"] is None
