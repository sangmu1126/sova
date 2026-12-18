"""Produce a typed same-run evidence window through real mTLS and Prometheus."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import ssl
from threading import Event, Lock, Thread
from time import monotonic, sleep
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sova_security.adapters.signed_evidence_codec import decode_envelope
from contract_world import profiles
from fastapi.testclient import TestClient
import httpx
import psycopg
from psycopg import sql
import pytest

from oidc_fixture import AUDIENCE, ISSUER, Issuer
from order_prometheus_scrape import queue_prometheus
from qualification_orders import serve
from qualification_postgres import certificates
from qualification_private_files import private_file
from test_order_http_handoff import http_business as http_business
from test_service_control_plane import service as service
from test_service_worker import admitted, publish_program_proofs, worker

from sova.adapters.ed25519_evidence import Ed25519EvidenceSigner
from sova.adapters.postgres_evidence_observations import PostgresEvidenceObservations
from sova.adapters.postgres_migration_programs import PostgresMigrationProgramRepository
from sova.adapters.postgres_plans import PostgresLifecycleRepository
from sova.adapters.postgres_verifier_registry import PostgresVerifierRegistry
from sova.adapters.registration.registry_codec import encode
from sova.application.handoff_coordinator import ProtectionBlocked
from sova.application.migration_phases import MigrationPhase, PhaseAction, compile_migration_phase
from sova.domain import telemetry_window
from sova.domain.contracts import ContractError, ResourceScope, canonical_json
from sova.domain.evidence import Gate, RevisionSet
from sova.domain.migration_program import program_run_digest, six_area_program
from sova.domain.plans import PlanStep
from sova.domain.service_contracts import ServiceContract
from sova.domain.signed_evidence import VerifierTrust
from sova.domain.verifier_registry import VerifierTrustChange
from sova.interfaces.lifecycle_audit import capture_snapshot
from sova.qualification import telemetry_window as telemetry_capture
from sova.qualification.__main__ import main as qualification
from sova.service.api import create_app
from sova.service.auth import BearerAuthenticator
from sova.service.control_plane import Role
from sova.service.operational_reads import OperationalReadModels
from sova.service.prometheus_samples import ALERT_EVALUATION_METRIC, SAMPLED_HEALTH_METRIC, label_matchers, sampled_health_labels
from sova.service.schema import grant_lifecycle_audit_export

pytestmark = [pytest.mark.postgres, pytest.mark.postgres_tls]


@contextmanager
def scraped_canaries(tmp_path, image, scopes, revisions):
    counts = dict.fromkeys(revisions, 0)
    counts["target_unauthorized"] = 0
    changes, stop, pause_target = Lock(), Event(), Event()
    target_alert, target_scrape_gap, target_refusal = Event(), Event(), Event()
    tls_dir = tmp_path / "telemetry-scrape-tls"
    tls_dir.mkdir(mode=0o700)
    certificates(tls_dir, peer_hostname="host.docker.internal")

    class Canary(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            response, status = b"", 404
            with changes:
                if self.path == "/metrics":
                    lines = []
                    for name, scope in scopes.items():
                        if name == "target" and target_scrape_gap.is_set():
                            continue
                        labels = sampled_health_labels(scope, revisions[name], "/health")
                        lines.extend((
                            ALERT_EVALUATION_METRIC + "{" + label_matchers(labels) + "} 1",
                            SAMPLED_HEALTH_METRIC + "{" + label_matchers(labels | {
                                "http_response_status_code": "200",
                            }) + "} " + str(counts[name]),
                        ))
                        if name == "target":
                            lines.append(SAMPLED_HEALTH_METRIC + "{" + label_matchers(labels | {
                                "http_response_status_code": "401",
                            }) + "} " + str(counts["target_unauthorized"]))
                        if name == "target" and target_alert.is_set():
                            lines.append("ALERTS{" + label_matchers(labels | {
                                "alertname": "SovaSampledHealthErrors", "alertstate": "firing",
                            }) + "} 1")
                    response, status = ("\n".join(lines) + "\n").encode(), 200
                elif self.path in ("/source", "/target"):
                    if self.path == "/target" and target_refusal.is_set():
                        counts["target_unauthorized"] += 1
                        response, status = b"unauthorized", 401
                    else:
                        counts[self.path[1:]] += 1
                        response, status = b"ready", 200
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Canary) as server:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(tls_dir / "server/server.pem", tls_dir / "server/server-key.pem")
        tls.load_verify_locations(tls_dir / "ca.pem")
        tls.verify_mode = ssl.CERT_REQUIRED
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        listener = Thread(target=server.serve_forever, daemon=True)
        listener.start()
        port = server.server_address[1]
        probe_tls = ssl.create_default_context(cafile=str(tls_dir / "ca.pem"))
        probe_tls.load_cert_chain(tls_dir / "client.pem", tls_dir / "client-key.pem")

        def drive():
            with httpx.Client(verify=probe_tls, trust_env=False, timeout=2) as client:
                while not stop.is_set():
                    for name in revisions:
                        if name == "target" and pause_target.is_set():
                            continue
                        response = client.get(f"https://127.0.0.1:{port}/{name}")
                        if name != "target" or response.status_code != 401:
                            response.raise_for_status()
                    stop.wait(0.2)

        emitter = Thread(target=drive, daemon=True)
        emitter.start()
        try:
            with queue_prometheus(tmp_path, image, tls_dir, port, {}) as (expect, backend, _, __):
                expect("up", "1")
                policy_file = private_file(tmp_path / "prometheus.json", canonical_json(backend))

                def wait_target_scrapes(*, present):
                    expect(ALERT_EVALUATION_METRIC, "1" if present else None,
                           matchers={"sova_environment_id": scopes["target"].environment_id})

                yield (policy_file, tls_dir, counts, changes, pause_target, target_alert, target_scrape_gap,
                       target_refusal, wait_target_scrapes)
        finally:
            stop.set()
            emitter.join(timeout=4)
            server.shutdown()
            listener.join(timeout=4)
    assert not emitter.is_alive() and not listener.is_alive()


def test_real_prometheus_window_requires_traffic_from_both_registered_deployments(service, tmp_path, capsys, monkeypatch):
    image = os.environ.get("SOVA_TEST_INTAKE_PROMETHEUS_IMAGE")
    if not image:
        pytest.skip("Explicit pinned local Prometheus image required")
    plane, tenant, app = (service[key] for key in ("plane", "tenant", "app"))
    scopes = {name: ResourceScope(tenant, app, name, "orders") for name in ("source", "target")}
    revisions = {"source": "a" * 64, "target": "b" * 64}
    issue = datetime.now(UTC) - timedelta(seconds=1)
    deadline = issue + timedelta(minutes=3)
    with scraped_canaries(tmp_path, image, scopes, revisions) as (
        policy_file, tls_dir, counts, changes, pause_target, target_alert, target_scrape_gap, target_refusal, _,
    ):
        policy = {
            "backend_sha256": sha256(policy_file.read_bytes()).hexdigest(),
            "window_seconds": 4, "minimum_successes": 1, "maximum_sample_gap_ms": 2100, "require_success_only": True,
            "environments": {name: {"deployment_digest": revision, "health_route": "/health"}
                             for name, revision in revisions.items()},
        }
        document = service["world"]["contract"].document
        document["spec"]["availability"][telemetry_window.POLICY_FIELD] = policy
        document["spec"]["security"]["program_gate_required"] = True
        contract = ServiceContract.from_document(document)
        registrar = service["people"][Role.REGISTRAR]
        registration = plane.register(registrar, "service_contract", app, encode(contract), expected_revision=0)
        revisions_set = RevisionSet(*("c" * 64,) * 4)
        run = {"run_id": "metric-window", "cutover_operation_id": "shift", "postcheck_operation_id": "watch"}
        initial = six_area_program(scopes["source"], scopes["target"], revisions_set,
                                   issued_at=issue, valid_until=deadline, run=run)
        key = Ed25519PrivateKey.generate()
        signer = Ed25519EvidenceSigner(key, issuer_id="independent-metrics", key_id="metrics-key")
        issuers = {item.obligation.verifier_version: "other-verifier" for item in initial.requirements}
        issuers[telemetry_window.VERIFIER] = signer.issuer_id
        program = replace(initial, service_contract_digest=registration.digest,
                          verifier_issuers=tuple(sorted(issuers.items())))
        lifecycle = PostgresLifecycleRepository(service["connect"], tenant_id=tenant)
        PostgresMigrationProgramRepository(lifecycle).save_program(program, actor_id="metrics-qualification")
        trust = VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex, (scopes["target"],),
                              (telemetry_window.VERIFIER,), issue, deadline)
        PostgresVerifierRegistry(service["connect"], tenant_id=tenant, application_id=app).publish(
            VerifierTrustChange(tenant, app, 1, trust, "requester", "approver", "Metrics window qualification",
                                issue, deadline))

        files = {"program": private_file(tmp_path / "program.json", canonical_json(program.document, limit=131072)),
                 "contract": private_file(tmp_path / "contract.json", contract.canonical),
                 "run-binding": private_file(tmp_path / "run.json",
                     canonical_json({"program_sha256": program.fingerprint, "run": run}))}
        arguments = [arg for name, path in files.items() for arg in ("--" + name, str(path))]
        report_path = tmp_path / "private-frames.json"
        assert qualification(["measure-telemetry-window", *arguments, "--metrics-backend", str(policy_file),
                              "--output", str(report_path)]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["signed"] is False and result["authorizes_execution"] is False
        assert all(row["successes"] >= 1 for row in result["window"]["rows"])
        assert report_path.stat().st_mode & 0o777 == 0o600
        key_path = private_file(tmp_path / "independent-metrics.key", key.private_bytes_raw().hex())
        signed_path = tmp_path / "signed-window.json"
        arguments = ["sign-telemetry-window", *arguments, "--telemetry-report", str(report_path),
                     "--key-file", str(key_path), "--issuer", signer.issuer_id, "--key-id", signer.key_id,
                     "--output", str(signed_path)]
        assert qualification(arguments + ["--telemetry-report-sha256", "0" * 64]) == 2
        assert not signed_path.exists()
        assert qualification(arguments + ["--telemetry-report-sha256", result["report_sha256"]]) == 0
        proof = json.loads(signed_path.read_text())
        assert proof["artifact"]["observation"] == result["window"]
        oidc = Issuer()
        auth = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=oidc.jwks)
        config = {"tenant_id": tenant, "application_id": app, "health": None, "cost": None,
                  "migration_program": {"program_sha256": program.fingerprint,
                                        "contract_sha256": contract.fingerprint, "issuers": issuers, "run": run}}
        api = create_app(plane, auth, operational_reads=OperationalReadModels([config]))
        with TestClient(api) as client:
            path = f"/v1/tenants/{tenant}/applications/{app}"

            def read(submission):
                published = client.post(path + "/migration-observations", json=submission,
                                        headers=oidc.token(tenant, "attestor"))
                assert published.status_code == 201, published.json()
                response = client.get(path + "/migration-readiness", headers=oidc.token(tenant, "auditor"))
                assert response.status_code == 200, response.json()
                report = response.json()["report"]
                assert report["execution_authorized"] is False
                checked = next(row for area in report["areas"] for row in area["requirements"]
                               if row["id"] == telemetry_window.OBLIGATION)
                return checked

            checked = read(proof)
            assert checked["result"] == "pass"
            step = PlanStep("switch", program.target_scope, "test-ingress", "set_ingress", '{"blocked":true}', "readback")
            actions = (PhaseAction(step.adapter_id, step.action, MigrationPhase.CUTOVER),)
            phase = compile_migration_phase(program, MigrationPhase.CUTOVER, plan_id="telemetry-cutover",
                created_by="planner", steps=(step,), action_registry=actions, valid_until=program.valid_until)
            programs = PostgresMigrationProgramRepository(PostgresLifecycleRepository(service["connect"], tenant_id=tenant))
            verified = decode_envelope(proof["envelope"]).evidence
            assert programs.require_evidence(phase, (verified,)) == program_run_digest(run)
            invalid = proof["artifact"] | {"observation": result["window"] | {"rows": result["window"]["rows"][:1]}}
            observations = PostgresEvidenceObservations(service["connect"], tenant_id=tenant)
            invalid_digest = observations.record(app, telemetry_window.OBLIGATION, invalid)
            with pytest.raises(ContractError, match="Both program environments require fresh telemetry"):
                programs.require_evidence(phase, (replace(verified, artifact_digest=invalid_digest),))
            scoped_summary = checked["proof"]["telemetry_window"]
            assert scoped_summary == {
                "started_at": result["window"]["from_at"], "ended_at": result["window"]["to_at"],
                "minimum_successes": 1, "maximum_sample_gap_ms": 2100, "require_success_only": True, "environments": [
                    {"environment_id": row["environment_id"], "sampled_successes": row["successes"],
                     "counter_gap_ms": row["counter_gap_ms"], "alert_gap_ms": row["alert_gap_ms"]}
                    for row in result["window"]["rows"]
                ],
            }
            pause_target.set()
            sleep(1.5)
            negative_report = tmp_path / "private-no-target-traffic.json"
            inputs = [arg for name, value in files.items() for arg in ("--" + name, str(value))]
            assert qualification(["measure-telemetry-window", *inputs, "--metrics-backend", str(policy_file),
                                  "--output", str(negative_report)]) == 3
            capsys.readouterr()
            negative_signed = tmp_path / "signed-no-target-traffic.json"
            assert qualification(["sign-telemetry-window", *inputs, "--telemetry-report", str(negative_report),
                "--telemetry-report-sha256", sha256(negative_report.read_bytes()).hexdigest(),
                "--issuer", signer.issuer_id, "--key-id", signer.key_id, "--key-file", str(key_path),
                "--output", str(negative_signed)]) == 0
            capsys.readouterr()
            unknown = json.loads(negative_signed.read_text())
            assert unknown["envelope"]["evidence"]["result"] == "unknown"
            checked = read(unknown)
            assert checked["result"] == "unknown"
            assert "telemetry_window" not in checked.get("proof", {})

            with changes:
                previous_target_count = counts["target"]
            assert previous_target_count > 1

            def reset_during_measurement(seconds):
                started = monotonic()
                with changes:
                    counts["target"] = 1
                sleep(1.3)
                with changes:
                    counts["target"] = previous_target_count + 20
                sleep(max(0, seconds - (monotonic() - started)))

            reset_report = tmp_path / "private-reset-then-recovered.json"
            with monkeypatch.context() as patch:
                patch.setattr(telemetry_capture, "sleep", reset_during_measurement)
                assert qualification(["measure-telemetry-window", *inputs, "--metrics-backend", str(policy_file),
                                      "--output", str(reset_report)]) == 3
            assert json.loads(capsys.readouterr().out)["window"] is None
            frames = json.loads(reset_report.read_text())
            final_target = next(row for row in frames["last_frame"]["workloads"]
                                if row["environment_id"] == "target")
            sampled = final_target["counter_history"][0]["sampled_counts"]
            assert sampled[0] == previous_target_count and 1 in sampled[1:-1]
            assert sampled[-1] == previous_target_count + 20

            pause_target.clear()

            def refuse_during_measurement(seconds):
                began = monotonic()
                target_refusal.set()
                sleep(1.3)
                target_refusal.clear()
                sleep(max(0, seconds - (monotonic() - began)))

            refusal_report = tmp_path / "private-recovered-authentication-error.json"
            with monkeypatch.context() as patch:
                patch.setattr(telemetry_capture, "sleep", refuse_during_measurement)
                assert qualification(["measure-telemetry-window", *inputs, "--metrics-backend", str(policy_file),
                                      "--output", str(refusal_report)]) == 3
            assert json.loads(capsys.readouterr().out)["window"] is None
            refusal_frames = json.loads(refusal_report.read_text())
            target_history = next(row["counter_history"] for row in refusal_frames["last_frame"]["workloads"]
                                  if row["environment_id"] == "target")
            deltas = {row["http_status"]: row["sampled_counts"][-1] - row["sampled_counts"][0] for row in target_history}
            assert deltas[200] >= 1 and deltas[401] >= 1
            with serve(api, certificate=tls_dir / "server/server.pem", key=tls_dir / "server/server-key.pem") as api_origin:
                token_file = private_file(tmp_path / "publication.token", oidc.token(tenant, "attestor")["authorization"][7:])
                publication_profile = private_file(tmp_path / "publication-profile.json", canonical_json({
                    "origin": api_origin, "network_address": "127.0.0.1", "program_sha256": program.fingerprint,
                    "ca_file": str(tls_dir / "ca.pem"), "ca_sha256": sha256((tls_dir / "ca.pem").read_bytes()).hexdigest(),
                    "bearer_token_file": str(token_file),
                }))
                named_api = ["--publication-profile", str(publication_profile), "--publication-profile-sha256"]
                pin = sha256(publication_profile.read_bytes()).hexdigest()
                automatic_report = tmp_path / "private-automatic-report.json"
                sealed = tmp_path / "signed-automatic-report.json"
                publish_now = ["measure-publish-telemetry-window", *inputs, "--metrics-backend", str(policy_file),
                               "--report-output", str(automatic_report), "--output", str(sealed), "--issuer", signer.issuer_id,
                               "--key-id", signer.key_id, "--key-file", str(key_path), *named_api]
                assert qualification(publish_now + ["0" * 64]) == 2
                assert not automatic_report.exists() and not sealed.exists()
                capsys.readouterr()
                assert qualification(publish_now + [pin]) == 0
                receipt = json.loads(capsys.readouterr().out)
                assert receipt["published"] is True and receipt["authorizes_execution"] is False
                assert receipt["result"] == "pass" and receipt["program_sha256"] == program.fingerprint
                assert automatic_report.stat().st_mode & 0o777 == sealed.stat().st_mode & 0o777 == 0o600
                resend = ["publish-telemetry-window", *inputs, "--signed-file", str(sealed), *named_api, pin]
                assert qualification(resend) == 0
                assert json.loads(capsys.readouterr().out) == receipt
                publish_observation = ["publish-observation", *inputs, "--signed-file", str(sealed),
                                       *named_api, pin, "--signed-sha256"]
                assert qualification(publish_observation + ["0" * 64]) == 2
                assert capsys.readouterr().out == ""
                signed_pin = sha256(sealed.read_bytes()).hexdigest()
                assert qualification(publish_observation + [signed_pin]) == 0
                assert json.loads(capsys.readouterr().out) == receipt

                unhealthy_publish = publish_now.copy()
                unhealthy_publish[unhealthy_publish.index("--report-output") + 1] = str(tmp_path / "observed-error.json")
                unhealthy_publish[unhealthy_publish.index("--output") + 1] = str(tmp_path / "signed-observed-error.json")

                def refusal_with_health_alarm(seconds):
                    target_alert.set()
                    try:
                        refuse_during_measurement(seconds)
                    finally:
                        target_alert.clear()

                with monkeypatch.context() as patch:
                    patch.setattr(telemetry_capture, "sleep", refusal_with_health_alarm)
                    assert qualification(unhealthy_publish + [pin]) == 3
                unhealthy = json.loads(capsys.readouterr().out)
                assert unhealthy["published"] is True and unhealthy["result"] == "fail"
                assert unhealthy["authorizes_execution"] is False
                recorded = json.loads((tmp_path / "observed-error.json").read_text())
                target = next(row for row in recorded["last_frame"]["workloads"] if row["environment_id"] == "target")
                assert target["alerts_clear_during_window"] is False
                counters = {row["http_status"]: row["sampled_counts"] for row in target["counter_history"]}
                assert counters[401][-1] > counters[401][0]
                assert datetime.now(UTC) < datetime.fromisoformat(receipt["valid_until"])
                response = client.get(path + "/migration-readiness", headers=oidc.token(tenant, "auditor"))
                assert response.status_code == 200
                checked, = (row for area in response.json()["report"]["areas"] for row in area["requirements"]
                            if row["id"] == telemetry_window.OBLIGATION)
                assert checked["result"] == "fail" and "telemetry_window" not in checked.get("proof", {})

                token_file.write_text(oidc.token(tenant, "auditor")["authorization"][7:])
                assert qualification(resend) == 2
                assert capsys.readouterr().out == ""
                assert qualification(publish_observation + [signed_pin]) == 2
                assert capsys.readouterr().out == ""

            def alert_during_measurement(seconds):
                began = monotonic()
                target_alert.set()
                sleep(1.3)
                target_alert.clear()
                sleep(max(0, seconds - (monotonic() - began)))

            alert_report = tmp_path / "private-cleared-alert.json"
            with monkeypatch.context() as patch:
                patch.setattr(telemetry_capture, "sleep", alert_during_measurement)
                assert qualification(["measure-telemetry-window", *inputs, "--metrics-backend", str(policy_file),
                                      "--output", str(alert_report)]) == 3
            assert json.loads(capsys.readouterr().out)["window"] is None
            measured = json.loads(alert_report.read_text())
            final_target = next(row for row in measured["last_frame"]["workloads"] if row["environment_id"] == "target")
            assert final_target["alerts"] == {"evaluation": "observed", "active": []}
            assert final_target["alerts_clear_during_window"] is False

            def clear_after_baseline(seconds):
                target_alert.clear()
                sleep(seconds)

            opening_alert_report = tmp_path / "private-alert-at-opening.json"
            target_alert.set()
            sleep(1.6)
            try:
                with monkeypatch.context() as patch:
                    patch.setattr(telemetry_capture, "sleep", clear_after_baseline)
                    assert qualification(["measure-telemetry-window", *inputs, "--metrics-backend", str(policy_file),
                                          "--output", str(opening_alert_report)]) == 3
            finally:
                target_alert.clear()
            assert json.loads(capsys.readouterr().out)["window"] is None
            opening = json.loads(opening_alert_report.read_text())
            first_target = next(row for row in opening["first_frame"]["workloads"] if row["environment_id"] == "target")
            final_target = next(row for row in opening["last_frame"]["workloads"] if row["environment_id"] == "target")
            assert first_target["alerts"]["active"]
            assert final_target["alerts"] == {"evaluation": "observed", "active": []}
            assert final_target["alerts_clear_during_window"] is False

            def omit_target_samples(seconds):
                began = monotonic()
                target_scrape_gap.set()
                try:
                    sleep(2.6)
                finally:
                    target_scrape_gap.clear()
                sleep(max(0, seconds - (monotonic() - began)))

            gap_report = tmp_path / "private-recovered-scrape-gap.json"
            with monkeypatch.context() as patch:
                patch.setattr(telemetry_capture, "sleep", omit_target_samples)
                assert qualification(["measure-telemetry-window", *inputs, "--metrics-backend", str(policy_file),
                                      "--output", str(gap_report)]) == 3
            assert json.loads(capsys.readouterr().out)["window"] is None
            gap = json.loads(gap_report.read_text())
            target = next(row for row in gap["last_frame"]["workloads"] if row["environment_id"] == "target")
            assert target["status"] == "observed" and target["alerts"] == {"evaluation": "observed", "active": []}
            assert min(target["history_gaps_ms"].values()) > 2100


def telemetry_commands(directory, h, policy_file, capsys):
    """Measure and sign retained Prometheus frames for the admitted run."""
    directory.mkdir(mode=0o700)
    program, _, reference = h["program_gate"]
    signer, key = h["telemetry_verifier"]
    program_path = private_file(directory / "program.json", canonical_json(program.document, limit=131072))
    contract_path = private_file(directory / "contract.json", h["world"]["contract"].canonical)
    binding_path = private_file(directory / "run.json", canonical_json({
        "program_sha256": program.fingerprint, "run": reference.run,
    }))
    required = ["--program", str(program_path), "--contract", str(contract_path), "--run-binding", str(binding_path)]

    def measure_and_sign(label, *, result):
        report = directory / (label + "-private.json")
        signed = directory / (label + "-signed.json")
        assert qualification(["measure-telemetry-window", *required, "--metrics-backend", str(policy_file),
                              "--output", str(report)]) == (0 if result == "pass" else 3)
        measured = json.loads(capsys.readouterr().out)
        key_path = private_file(directory / "metrics.key", key.private_bytes_raw().hex())
        try:
            assert qualification(["sign-telemetry-window", *required, "--telemetry-report", str(report),
                                  "--telemetry-report-sha256", measured["report_sha256"], "--key-file", str(key_path),
                                  "--key-id", signer.key_id, "--issuer", signer.issuer_id, "--output", str(signed)]) == 0
        finally:
            key_path.unlink()
        assert json.loads(capsys.readouterr().out)["result"] == result
        return json.loads(signed.read_text()), measured["report_sha256"]

    return measure_and_sign


def test_measured_window_unlocks_only_its_admitted_cutover(postgres_database, http_business, now, tmp_path, capsys):
    image = os.environ.get("SOVA_TEST_INTAKE_PROMETHEUS_IMAGE")
    if not image:
        pytest.skip("Explicit pinned local Prometheus image required")
    source, target = profiles()
    revisions = {"source": "a" * 64, "target": "b" * 64}
    scopes = {}
    with scraped_canaries(tmp_path, image, scopes, revisions) as (
        policy_file, _, _, changes, pause_target, target_alert, gap, target_refusal, wait_target_scrapes,
    ):
        policy = {
            "backend_sha256": sha256(policy_file.read_bytes()).hexdigest(), "window_seconds": 3, "minimum_successes": 1,
            "require_success_only": True,
            "environments": {profile.profile_id: {"deployment_digest": revisions[side], "health_route": "/health"}
                             for side, profile in (("source", source), ("target", target))},
        }
        h = admitted(postgres_database, now, http_business, witness_dir=tmp_path, program_gate=True,
                     telemetry_window_policy=policy)
        program, _, reference = h["program_gate"]
        with changes:
            scopes.update(source=program.source_scope, target=program.target_scope)
        controlled = worker(h, "telemetry-bound-worker")
        publish_program_proofs(h, include=lambda ob: ob.due_gate <= Gate.PROTECTION)
        with pytest.raises(ProtectionBlocked, match="observations are incomplete"):
            controlled.drive(h["tenant"], h["app"], h["unit"])
        assert h["route"].get() == http_business["names"]["src"]
        read_model = publish_program_proofs(h, include=lambda ob: ob.due_gate <= Gate.PREFLIGHT
                                            and ob.obligation_id != telemetry_window.OBLIGATION)
        measurements = tmp_path / "telemetry-measurements"
        measure_and_sign = telemetry_commands(measurements, h, policy_file, capsys)

        def writer_enabled(side):
            with http_business["connect"](http_business["names"][side]) as conn:
                return conn.execute("SELECT has_table_privilege(%s, 'public.orders', 'INSERT')", (http_business["app"],)).fetchone()[0]

        def observe_and_submit(label, *, result):
            body, report_sha256 = measure_and_sign(label, result=result)
            published = h["plane"].publish_migration_observation(h["people"][Role.ATTESTOR], h["app"], read_model, body)
            assert published["authorizes_execution"] is False
            return report_sha256

        pause_target.set()
        sleep(1.4)
        negative = observe_and_submit("target-idle", result="unknown")
        with pytest.raises(ProtectionBlocked, match="Required program observations have not passed"):
            controlled.drive(h["tenant"], h["app"], h["unit"])
        assert h["route"].get() == http_business["names"]["src"]
        assert not writer_enabled("src") and not writer_enabled("tgt")
        detail = lambda: h["plane"].plan_detail(h["people"][Role.AUDITOR], h["app"], h["plan"].plan_id)  # noqa: E731
        assert detail()["recorded_gate_checks"] == []
        pause_target.clear()

        observe_and_submit("before-scrape-loss", result="pass")
        earlier = json.loads((measurements / "before-scrape-loss-signed.json").read_text())["envelope"]["evidence"]
        gap.set()
        try:
            wait_target_scrapes(present=False)
            observe_and_submit("missing-target-scrapes", result="unknown")
        finally:
            gap.clear()
        assert datetime.now(UTC) < datetime.fromisoformat(earlier["valid_until"])
        with pytest.raises(ProtectionBlocked, match="Required program observations have not passed"):
            controlled.drive(h["tenant"], h["app"], h["unit"])
        assert h["route"].get() == http_business["names"]["src"]
        assert not writer_enabled("src") and not writer_enabled("tgt")
        assert detail()["recorded_gate_checks"] == []

        wait_target_scrapes(present=True)
        observe_and_submit("recovered-scrape", result="pass")
        prior = json.loads((measurements / "recovered-scrape-signed.json").read_text())["envelope"]["evidence"]
        target_alert.set()
        target_refusal.set()
        try:
            observe_and_submit("verified-refusal-with-alert", result="fail")
        finally:
            target_refusal.clear()
            target_alert.clear()
        assert datetime.now(UTC) < datetime.fromisoformat(prior["valid_until"])
        with pytest.raises(ProtectionBlocked, match="Required program observations have not passed"):
            controlled.drive(h["tenant"], h["app"], h["unit"])
        assert h["route"].get() == http_business["names"]["src"]
        assert not writer_enabled("src") and not writer_enabled("tgt")
        assert detail()["recorded_gate_checks"] == []

        # The range query still sees recently active alerts after the instant series goes stale.
        sleep(16)
        positive = observe_and_submit("both-healthy", result="pass")
        with pytest.raises(ProtectionBlocked, match="observations are incomplete"):
            controlled.drive(h["tenant"], h["app"], h["unit"])
        assert positive != negative and h["route"].get() == http_business["names"]["tgt"]
        assert not writer_enabled("src") and writer_enabled("tgt")
        lifecycle = PostgresLifecycleRepository(h["connect"], tenant_id=h["tenant"])
        with lifecycle.transaction() as conn:
            assert conn.execute("""SELECT command_document->>'action', status FROM sova_control.effects
                WHERE tenant_id=%s AND application_id=%s AND operation_id=%s
                  AND command_document->>'action' IN ('activate_target', 'commit_route', 'stabilize')
                ORDER BY command_document->>'action'""", (h["tenant"], h["app"], h["plan"].plan_id)).fetchall() == [
                    ("activate_target", "confirmed_applied"), ("commit_route", "confirmed_applied"),
                ]
            recorded, = conn.execute("""SELECT program_gate_receipt FROM sova_control.handoff_authority_events
                WHERE tenant_id=%s AND application_id=%s AND plan_digest=%s AND program_gate_receipt IS NOT NULL""",
                (h["tenant"], h["app"], h["plan"].fingerprint)).fetchone()
            signed = json.loads((measurements / "both-healthy-signed.json").read_text())
            selected = next(row for row in recorded["evidence"] if row["obligation_id"] == telemetry_window.OBLIGATION)
            assert selected["artifact_sha256"] == signed["envelope"]["evidence"]["artifact_digest"]
            assert selected["evidence_id"] == signed["envelope"]["evidence"]["evidence_id"]
            assert selected["trust_revision"] == 1
        summary, = detail()["recorded_gate_checks"]
        assert len(summary["receipt_sha256"]) == 64 and summary["phase"] == "before_activation"
        assert summary["evidence_count"] == len(recorded["evidence"])
        if directory := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS"):
            failure_file = measurements / "verified-refusal-with-alert-signed.json"
            recovery_file = measurements / "both-healthy-signed.json"
            private_file(Path(directory) / "alert-cutover-readback.json", canonical_json({
                "failure_envelope_sha256": sha256(failure_file.read_bytes()).hexdigest(),
                "prior_pass_current_when_failure_selected": True,
                "source_route_preserved_with_both_writers_closed": True,
                "recovery_envelope_sha256": sha256(recovery_file.read_bytes()).hexdigest(),
                "readiness_receipt_sha256": summary["receipt_sha256"],
                "source_writer_remained_closed_after_target_activation": True,
            }))
        archive_role = "receipt_auditor_" + uuid4().hex
        with psycopg.connect(postgres_database[0], autocommit=True) as admin:
            cutoff, = admin.execute("SELECT clock_timestamp()").fetchone()
            admin.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(sql.Identifier(archive_role)))
            grant_lifecycle_audit_export(admin, archive_role, tenant_id=h["tenant"], application_id=h["app"],
                                        expires_at=cutoff + timedelta(minutes=3))
        scope = {"tenant_id": h["tenant"], "application_id": h["app"], "stream_id": "gate-receipt-archive",
                 "window_start": (now - timedelta(minutes=1)).isoformat(), "window_end": cutoff.isoformat()}

        def archive_connection():
            return psycopg.connect(postgres_database[0], user=archive_role)

        archived = capture_snapshot(archive_connection, scope, max_rows=4096)
        archived_gate, = [event for event in archived["events"] if event["action"] == "program_gate_confirmed"]
        assert archived_gate["record_id"] == summary["receipt_sha256"]
        assert archived_gate["revision"] == summary["authority_revision"]
        with archive_connection() as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT program_gate_receipt FROM sova_control.handoff_authority_events LIMIT 1")
        with pytest.raises(psycopg.errors.InsufficientPrivilege), lifecycle.transaction() as conn:
            conn.execute("""UPDATE sova_control.handoff_authority_events SET program_gate_receipt=NULL
                WHERE tenant_id=%s AND application_id=%s AND plan_digest=%s""",
                (h["tenant"], h["app"], h["plan"].fingerprint))
            raise AssertionError("Runtime role was allowed to rewrite authority receipt history")
        if os.environ.get("SOVA_TEST_RECOVERY_BROWSER_TOOLS"):
            from qualification_gate_receipt_browser import check_gate_receipt_in_browser

            bindings = [{"environment_id": scope.environment_id, "resource_id": scope.resource_id,
                         "deployment_digest": revisions[side], "health_route": "/health",
                         "valid_until": program.valid_until.isoformat()}
                        for side, scope in scopes.items()]
            browser_model = OperationalReadModels([{
                **read_model.entries[h["tenant"], h["app"]],
                "workload_health": bindings, "prometheus_backend": json.loads(policy_file.read_text()),
            }])
            check_gate_receipt_in_browser(h, summary, browser_model)
