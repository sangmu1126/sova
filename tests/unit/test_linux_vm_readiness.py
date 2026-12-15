from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import ssl
from threading import Thread
import time

import pytest
from qualification_postgres import certificates

from sova.domain.contracts import ContractError
from sova.domain.environments import LINUX_VM_OCI, VM_READINESS
from sova.domain.plan_compiler import PlanRevision
from sova.service.directional_catalog import DirectionalCatalog
from sova.service.linux_vm_readiness import LinuxVmReadiness


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    now = datetime(2026, 12, 5, tzinfo=UTC)
    report = tmp_path / "observe.json"
    report.touch(mode=0o600)
    binding = {"environment_id": "vm", "profile_digest": "d" * 64, "image_id": "sha256:" + "a" * 64}
    doc = {**binding, "tenant_id": "tenant", "application_id": "orders",
           "compute_backend": LINUX_VM_OCI, "container_state": "running",
           "health_status": 200, "engine_health": "healthy", "runtime_healthy": True, "observed_at": now.isoformat(),
           "authorizes_execution": False}
    observer = LinuxVmReadiness({
        "observation_file": str(report), "url": "https://localhost:9443/healthz",
        "ca_file": str(tmp_path / "ca"), "client_cert_file": str(tmp_path / "cert"),
        "client_key_file": str(tmp_path / "key"),
    }, clock=lambda: now)
    seen = []
    monkeypatch.setattr(observer, "_probe", lambda **_: seen.append(True) or (200, "orders", binding["image_id"], "target"))
    return doc, report, observer, {**binding, "app_side": "target"}, now, seen


@pytest.mark.parametrize("field,value", [
    ("environment_id", "other"), ("application_id", "other"), ("profile_digest", "c" * 64),
    ("image_id", "sha256:" + "b" * 64), ("runtime_healthy", 1), ("authorizes_execution", True),
    ("container_state", "exited"), ("health_status", 503), ("engine_health", "unhealthy"),
])
def test_readiness_rejects_different_runtime_before_network(runtime, field, value):
    doc, report, observer, binding, _, seen = runtime
    report.write_text(json.dumps(doc | {field: value}))
    passed, evidence = observer.measure("tenant", "orders", binding)
    assert not passed and evidence["reason"] == "vm_observation_missing_invalid_or_stale"
    assert not seen


def test_readiness_checks_freshness_and_private_file_permissions(runtime):
    doc, report, observer, binding, now, seen = runtime
    report.write_text(json.dumps(doc))
    assert observer.measure("tenant", "orders", binding)[0]
    for observed_at in (now + timedelta(seconds=1), now - timedelta(seconds=60)):
        report.write_text(json.dumps(doc | {"observed_at": observed_at.isoformat()}))
        assert not observer.measure("tenant", "orders", binding)[0]
    report.write_text(json.dumps(doc))
    report.chmod(0o644)
    assert not observer.measure("tenant", "orders", binding)[0]
    assert len(seen) == 1


def test_plan_with_an_index_requires_the_observed_runtime_manifest(runtime):
    doc, report, observer, binding, _, seen = runtime
    manifest = "sha256:" + "c" * 64
    plan = binding | {"image_manifest_digest": manifest}
    for observation in (doc, doc | {"image_manifest_digest": binding["image_id"]}):
        report.write_text(json.dumps(observation))
        passed, evidence = observer.measure("tenant", "orders", plan)
        assert not passed and evidence["reason"] == "vm_observation_missing_invalid_or_stale"
    assert not seen
    report.write_text(json.dumps(doc | {"image_manifest_digest": manifest}))
    passed, evidence = observer.measure("tenant", "orders", plan)
    assert passed and evidence["image_manifest_digest"] == manifest
    assert len(seen) == 1


def test_private_edge_cannot_return_the_source_even_with_the_same_image(runtime, monkeypatch):
    doc, report, observer, binding, _, _ = runtime
    report.write_text(json.dumps(doc))
    monkeypatch.setattr(observer, "_probe", lambda **_: (200, "orders", binding["image_id"], "source"))
    passed, evidence = observer.measure("tenant", "orders", binding)
    assert not passed and evidence["reason"] == "private_edge_unavailable_or_mismatched"


@pytest.mark.parametrize("withdraw", [False, True])
def test_a_valid_edge_cannot_confirm_a_vm_observation_that_changed_during_the_probe(runtime, monkeypatch, withdraw):
    doc, report, observer, binding, _, _ = runtime
    report.write_text(json.dumps(doc))

    def read_edge(**_):
        if withdraw:
            report.unlink()
        else:
            report.write_text(json.dumps(doc | {"runtime_healthy": False}))
        return 200, "orders", binding["image_id"], "target"

    monkeypatch.setattr(observer, "_probe", read_edge)
    passed, evidence = observer.measure("tenant", "orders", binding)
    assert not passed and evidence["reason"] == "vm_observation_changed_during_probe"


def test_vm_readiness_pins_real_mtls_peer_and_respects_the_observation_deadline(tmp_path, monkeypatch):
    now = datetime.now(UTC)
    certificates(tmp_path, peer_hostname="registered-vm.test")
    wrong = tmp_path / "wrong-client-ca"
    wrong.mkdir(mode=0o700)
    certificates(wrong)
    document = tmp_path / "observer.json"
    document.touch(mode=0o600)
    artifact, binding = {"application_id": "orders", "side": "target"}, {
        "environment_id": "vm", "profile_digest": "d" * 64, "image_id": "sha256:" + "a" * 64, "app_side": "target",
    }
    requests = []
    response_kind = "healthy"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            requests.append((self.path, self.headers["Host"], bool(self.connection.getpeercert())))
            body = json.dumps(artifact).encode()
            try:
                self.send_response(200)
                self.send_header("X-Sova-Deployment", binding["image_id"])
                if response_kind == "duplicated":
                    self.send_header("X-Sova-Deployment", binding["image_id"])
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if response_kind == "trickle":
                    for byte in body:
                        self.wfile.write(bytes((byte,)))
                        self.wfile.flush()
                        time.sleep(.05)
                else:
                    self.wfile.write(body)
            except (OSError, ssl.SSLError):
                pass  # the bounded client may close the fixture connection

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(tmp_path / "server/server.pem", tmp_path / "server/server-key.pem")
        tls.load_verify_locations(tmp_path / "ca.pem")
        tls.verify_mode = ssl.CERT_REQUIRED
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        port = server.server_address[1]
        spec = {"observation_file": str(document), "url": f"https://registered-vm.test:{port}/healthz",
                "approved_address": "127.0.0.1", "ca_file": str(tmp_path / "ca.pem"),
                "client_cert_file": str(tmp_path / "client.pem"), "client_key_file": str(tmp_path / "client-key.pem")}
        monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")

        def report(observed):
            document.write_text(json.dumps({key: value for key, value in binding.items() if key != "app_side"} | {
                "tenant_id": "tenant", "application_id": "orders", "compute_backend": LINUX_VM_OCI,
                "container_state": "running", "engine_health": "healthy", "health_status": 200,
                "runtime_healthy": True, "authorizes_execution": False, "observed_at": observed.isoformat(),
            }))

        try:
            report(now)
            observer = LinuxVmReadiness(spec)
            passed, evidence = observer.measure("tenant", "orders", binding)
            assert passed and evidence["peer_binding"] == "pinned_address"
            assert requests == [("/healthz", f"registered-vm.test:{port}", True)]
            linked_key = tmp_path / "linked-key.pem"
            linked_key.symlink_to(tmp_path / "client-key.pem")
            for altered in (
                spec | {"url": f"https://incorrect-vm.test:{port}/healthz"},
                spec | {"ca_file": str(wrong / "ca.pem")},
                spec | {"client_cert_file": str(wrong / "client.pem"), "client_key_file": str(wrong / "client-key.pem")},
                spec | {"client_key_file": str(linked_key)},
            ):
                assert not LinuxVmReadiness(altered).measure("tenant", "orders", binding)[0]
            assert len(requests) == 1
            for denied in ("8.8.8.8", "0.0.0.0", "239.0.0.1", "169.254.169.254", "fe80::1", "fe80::1%en0",
                           "registered-vm.test"):
                with pytest.raises(ContractError, match="registered private VM IP"):
                    LinuxVmReadiness(spec | {"approved_address": denied})
            response_kind = "duplicated"
            assert not observer.measure("tenant", "orders", binding)[0]
            response_kind = "trickle"
            report(datetime.now(UTC) - timedelta(seconds=59.4))
            started = time.monotonic()
            assert not observer.measure("tenant", "orders", binding)[0]
            assert time.monotonic() - started < 1.2
        finally:
            server.shutdown()
            worker.join(timeout=5)
    assert not worker.is_alive()


@pytest.mark.parametrize("has_checks, configured, detail", [
    (True, False, "registered private readiness"),
    (False, True, "compiled readiness checks"),
])
def test_directional_worker_refuses_vm_gate_mismatches(has_checks, configured, detail):
    code = "a" * 64
    revision = PlanRevision(json.dumps({
        "tenant_id": "tenant", "service_id": "orders",
        "environments": {"source": "aws", "target": "vm"},
        "obligations": [{"kind": VM_READINESS}] if has_checks else [],
        "operations": [{"adapter": {"adapter_id": "pg", "adapter_digest": code}}],
    }))
    built = []
    direction = "tenant", "orders", "pg", "aws", "vm"
    catalog = DirectionalCatalog({direction: lambda *a: built.append(a)},
                                 expected_digest=code, measure=lambda: {"digest": code},
                                 vm_directions={direction} if configured else set())
    with pytest.raises(ContractError, match=detail):
        catalog.build("tenant", "orders", "pg", revision)
    assert not built
