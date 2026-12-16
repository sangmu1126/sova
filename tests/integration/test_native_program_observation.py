"""Native HTTP readiness from stored programs, current signatures and role grants."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
import psycopg
from psycopg.types.json import Jsonb
import pytest

from oidc_fixture import AUDIENCE, ISSUER, Issuer
from test_service_control_plane import service as service

from sova.adapters.ed25519_evidence import Ed25519EvidenceSigner
from sova.adapters.postgres_evidence_observations import PostgresEvidenceObservations, observation_text
from sova.adapters.postgres_execution import PostgresExecutionOwnership
from sova.adapters.postgres_governance import PostgresSecurityHolds
from sova.adapters.postgres_migration_programs import PostgresMigrationProgramRepository
from sova.adapters.postgres_operations import PostgresOperationRepository
from sova.adapters.postgres_plans import PostgresLifecycleRepository
from sova.adapters.postgres_signed_evidence import PostgresSignedEvidence
from sova.adapters.postgres_verifier_registry import PostgresVerifierRegistry
from sova.adapters.registration import registry_codec
from sova.application.migration_phases import MigrationPhase, PhaseAction, compile_migration_phase
from sova.domain import ai_dispatch_evidence, ai_quality_evidence, azure_blob_parity, azure_vault_parity, priced_comparison, retained_restore
from sova.domain.contracts import ContractError, ResourceScope, canonical_json
from sova.domain.evidence import EvidenceRecord, Gate, RevisionSet, VerificationObligation, VerificationResult
from sova.domain.governance import HoldRelease, SecurityHold
from sova.domain.migration_program import (
    CLIENT_COMPLETION_METHOD, CLIENT_COMPLETION_VERIFIER, MigrationArea, ProgramRequirement, bind_program_observation, program_run_digest,
    require_program_publication_summary, six_area_program,
)
from sova.domain.signed_evidence import VerifierTrust
from sova.domain.operations import OperationRequest
from sova.domain.plans import PlanApproval, PlanStep
from sova.domain.verifier_registry import VerifierTrustChange
from sova.service.api import create_app
from sova.service.auth import BearerAuthenticator
from sova.service.control_plane import Role
from sova.service.operational_reads import OperationalReadModels
from sova.service.program_observation import _CHANNEL_EVIDENCE_SQL, _channel_ref


pytestmark = [pytest.mark.postgres, pytest.mark.postgres_tls]


def test_native_readiness_authenticates_only_the_newest_observation(service, postgres_database, monkeypatch):
    from sova.service import program_observation

    plane, tenant, app = service["plane"], service["tenant"], service["app"]
    contract = service["world"]["contract"]
    source = ResourceScope(tenant, app, "cloud-a", "orders")
    target = replace(source, environment_id="onprem")
    revisions = RevisionSet("a" * 64, "b" * 64, "c" * 64, "d" * 64)
    at = (plane.clock() - timedelta(seconds=2)).replace(microsecond=0)
    expiry = at + timedelta(minutes=2)
    program = six_area_program(source, target, revisions, issued_at=at, valid_until=expiry)
    lifecycle = PostgresLifecycleRepository(service["connect"], tenant_id=tenant)
    PostgresMigrationProgramRepository(lifecycle).save_program(program, actor_id="test-publisher")
    saved = plane.register(service["people"][Role.REGISTRAR], registry_codec.kind_of(contract),
                           registry_codec.subject_of(contract), registry_codec.encode(contract), expected_revision=0)
    migration = program.requirements[0].obligation
    governance, destination = (next(row.obligation for row in program.requirements if row.area == area)
                               for area in ("governance", "destination"))
    signer = Ed25519EvidenceSigner(Ed25519PrivateKey.generate(), issuer_id="qualified-observer", key_id="test-key")
    trust = VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex, (target,),
                         (migration.verifier_version, governance.verifier_version, destination.verifier_version),
                         at - timedelta(seconds=1), expiry + timedelta(minutes=1))
    registry = PostgresVerifierRegistry(service["connect"], tenant_id=tenant, application_id=app)

    def publish_trust(revision, current):
        approved = plane.clock() - timedelta(seconds=1)
        registry.publish(VerifierTrustChange(tenant, app, revision, current,
                         "trust-requester", "trust-approver", "Native readiness signer",
                         approved, approved + timedelta(minutes=1)))

    publish_trust(1, trust)
    repository = PostgresSignedEvidence(service["connect"], tenant_id=tenant)
    observations = PostgresEvidenceObservations(service["connect"], tenant_id=tenant)

    def signed(item, evidence_id, *, observation=at, revision=revisions, edited=None, stored=True):
        artifact = bind_program_observation(program, saved.digest, item.obligation_id, {"fixture_id": evidence_id})
        artifact.update(edited or {})
        artifact_digest = (observations.record(app, item.obligation_id, artifact) if stored else "e" * 64)
        evidence = EvidenceRecord(evidence_id, item.obligation_id, item.scope,
            revision, item.verifier_version, observation, expiry,
            VerificationResult.PASS, "sanitized-observation", artifact_digest)
        return signer.sign(evidence, issued_at=observation)

    repository.save_envelope(signed(migration, "current-migration"))
    repository.save_envelope(signed(governance, "current-governance"))
    repository.save_envelope(signed(destination, "historical-destination", observation=at - timedelta(seconds=1)))
    historical = signed(migration, "load-fixture", observation=at - timedelta(seconds=1)).document
    with lifecycle.transaction() as conn:
        # These older envelopes are volume-only fixture rows. Their signatures
        # are invalid after changing the ID; no row may become current evidence.
        conn.execute("""INSERT INTO sova_control.signed_security_evidence
            (tenant_id,application_id,evidence_id,issuer_id,key_id,digest,document)
            SELECT %s,%s,'history-' || n,%s,%s,repeat('a',64),
                   jsonb_set(%s::jsonb,'{evidence,evidence_id}',to_jsonb('history-' || n))
            FROM generate_series(1,12000) AS n""", (tenant, app, signer.issuer_id, signer.key_id, Jsonb(historical)))
    with psycopg.connect(postgres_database[0], autocommit=True) as admin:
        admin.execute("ANALYZE sova_control.signed_security_evidence")
    with lifecycle.transaction() as conn:
        refs = [_channel_ref(migration.obligation_id, target, signer.issuer_id)]
        plan = conn.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + _CHANNEL_EVIDENCE_SQL,
                            {"refs": Jsonb(refs), "tenant": tenant, "app": app}).fetchone()[0]
        if directory := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS"):
            path = Path(directory) / "evidence-query-plan.json"
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as output:
                json.dump(plan, output, indent=2)
                output.write("\n")
        assert "program_evidence_channel_observed" in str(plan)
    spec = {"program_sha256": program.fingerprint, "contract_sha256": saved.digest,
            "issuers": {key: signer.issuer_id for key in trust.allowed_verifiers}}
    reader = OperationalReadModels([{"tenant_id": tenant, "application_id": app, "health": None,
                                    "cost": None, "migration_program": spec}])
    issuer = Issuer()
    auth = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=issuer.jwks)
    url = f"/v1/tenants/{tenant}/applications/{app}/migration-readiness"
    headers = issuer.token(tenant, "auditor")
    with TestClient(create_app(plane, auth, operational_reads=reader)) as client:
        assert client.get(url).status_code == 401
        assert client.get(url, headers=issuer.token(tenant, "operator")).status_code == 403
        assert client.get(url, headers=issuer.token("other-tenant", "auditor")).status_code == 403
        other_url = url.replace(f"/{app}/", "/unregistered/")
        assert client.get(other_url, headers=headers).json()["report"] is None

        def read(*, field="result"):
            response = client.get(url, headers=headers)
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
            payload = response.json()
            assert payload["status"] == "connected"
            assert payload["evidence_boundary"] == "registered_program_signed_observations"
            report = payload["report"]
            assert report["program_digest"] == program.fingerprint
            assert len(report["areas"]) == 6
            assert not report["gate_accepted"] and not report["execution_authorized"]
            return {row["id"]: row[field] for area in report["areas"] for row in area["requirements"]}

        first = read()
        assert first[migration.obligation_id] == first[governance.obligation_id] == "pass"
        assert first[destination.obligation_id] == "unknown"
        assert set(first.values()) == {"pass", "unknown"}

        other_source = replace(program, source_scope=replace(source, environment_id="different-cloud"))
        rejected = (
            ({"program_sha256": other_source.fingerprint}, True),
            ({"contract_sha256": "0" * 64}, True),
            ({"obligation_id": governance.obligation_id}, True),
            ({}, False),
        )
        for offset, (edit, stored) in enumerate(rejected, start=1):
            repository.save_envelope(signed(migration, f"wrong-artifact-{offset}",
                observation=at + timedelta(microseconds=offset), edited=edit, stored=stored))
            mismatched = read()
            assert mismatched[migration.obligation_id] == "unknown"
            assert mismatched[governance.obligation_id] == "pass"
        assert read(field="reason")[migration.obligation_id] == "unverified_evidence_binding"
        repository.save_envelope(signed(migration, "replacement-observation", observation=at + timedelta(microseconds=5)))
        assert read()[migration.obligation_id] == "pass"
        actual_envelopes = program_observation._envelopes
        replaced = False

        def publish_update_during_read(*args, **kwargs):
            nonlocal replaced
            snapshot = actual_envelopes(*args, **kwargs)
            if not replaced:
                replaced = True
                repository.save_envelope(signed(migration, "changed-migration",
                    observation=at + timedelta(microseconds=6), revision=replace(revisions, configuration="f" * 64)))
            return snapshot

        with monkeypatch.context() as race:
            race.setattr(program_observation, "_envelopes", publish_update_during_read)
            moving = client.get(url, headers=headers)
            assert moving.status_code == 200
            assert moving.json()["status"] == "unavailable" and moving.json()["report"] is None
        changed = read()
        assert changed[migration.obligation_id] == "unknown"
        assert changed[governance.obligation_id] == "pass"
        assert read(field="reason")[migration.obligation_id] == "evidence_revisions_changed"
        repository.save_envelope(signed(governance, "duplicate-observation"))
        assert read()[governance.obligation_id] == "unknown"
        assert read(field="reason")[governance.obligation_id] == "ambiguous_latest_evidence"
        publish_trust(2, replace(trust, revoked=True))
        assert set(read().values()) == {"unknown"}
        spec["contract_sha256"] = "0" * 64
        assert client.get(url, headers=headers).json()["report"] is None



def test_native_readiness_requires_bound_post_change_slo_windows_before_showing_pass(service):
    from sova.domain import post_change_slo
    from sova.domain.service_contracts import ServiceContract

    plane, tenant, app = (service[key] for key in ("plane", "tenant", "app"))
    source = ResourceScope(tenant, app, "cloud-a", "orders")
    target = replace(source, environment_id="onprem")
    revisions = RevisionSet(*("a" * 64,) * 4)
    issued = plane.clock() - timedelta(minutes=3)
    valid_until = issued + timedelta(minutes=10)
    observed = issued + timedelta(minutes=2)
    run = {"run_id": "slo-run", "cutover_operation_id": "slo-shift", "postcheck_operation_id": "slo-watch"}
    policy = {"probe_sha256": "b" * 64, "window_seconds": 30, "minimum_requests": 40, "latency_ms": 250,
              "maximum_error_ppm": 20_000, "minimum_within_latency_ppm": 950_000, "maximum_traffic_drop_ppm": 200_000}
    document = service["world"]["contract"].document
    document["spec"]["availability"]["post_change_slo"] = policy
    with pytest.raises(ContractError, match="independent migration program"):
        ServiceContract.from_document(document)
    document["spec"]["security"]["program_gate_required"] = True
    registered = plane.register(service["people"][Role.REGISTRAR], "service_contract", app,
                                registry_codec.encode(ServiceContract.from_document(document)), expected_revision=0)
    program = six_area_program(source, target, revisions, issued_at=issued, valid_until=valid_until, run=run)
    lifecycle = PostgresLifecycleRepository(service["connect"], tenant_id=tenant)
    PostgresMigrationProgramRepository(lifecycle).save_program(program, actor_id="test-publisher")
    obligation = next(row.obligation for row in program.requirements if row.obligation.obligation_id == post_change_slo.OBLIGATION)
    signer = Ed25519EvidenceSigner(Ed25519PrivateKey.generate(), issuer_id="slo-observer", key_id="slo-key")
    trust = VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex, (target,),
                         (obligation.verifier_version,), issued, valid_until)
    PostgresVerifierRegistry(service["connect"], tenant_id=tenant, application_id=app).publish(
        VerifierTrustChange(tenant, app, 1, trust, "requester", "approver", "service level observer", issued, valid_until),
    )
    spec = {"program_sha256": program.fingerprint, "contract_sha256": registered.digest,
            "issuers": {obligation.verifier_version: signer.issuer_id}, "run": run}
    reader = OperationalReadModels([{"tenant_id": tenant, "application_id": app, "health": None,
                                     "cost": None, "migration_program": spec}])
    idp = Issuer()
    auth = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=idp.jwks)
    url = f"/v1/tenants/{tenant}/applications/{app}/migration-readiness"
    publish_url = url.replace("migration-readiness", "migration-observations")

    def window(environment, start, requests, errors, fast, report):
        return {"environment_id": environment, "started_at": (issued + timedelta(seconds=start)).isoformat(),
                "ended_at": (issued + timedelta(seconds=start + 30)).isoformat(), "requests": requests,
                "errors": errors, "within_latency": fast, "report_sha256": report * 64}

    measurement = {"method": post_change_slo.METHOD, "probe_sha256": policy["probe_sha256"], "latency_ms": 250,
                   "before": window("cloud-a", 10, 100, 1, 97, "c"),
                   "after": window("onprem", 80, 100, 2, 95, "d")}
    cases = (
        {"report_sha256": "c" * 64},
        measurement | {"after": measurement["after"] | {"errors": 3}},
        measurement | {"after": measurement["after"] | {"within_latency": 94}},
        measurement | {"after": window("onprem", 80, 75, 0, 75, "d")},
        measurement | {"after": window("onprem", 80, 100, 2, 95, "c")},
        measurement | {"after": window("cloud-a", 80, 100, 2, 95, "d")},
        measurement | {"after": window("onprem", 91, 100, 2, 95, "d")},
        measurement | {"before": window("cloud-a", -1, 100, 1, 97, "c")},
        measurement | {"probe_sha256": "f" * 64},
    )
    with TestClient(create_app(plane, auth, operational_reads=reader)) as client:
        def publish(index, facts, expected):
            captured = observed + timedelta(microseconds=index)
            artifact = bind_program_observation(program, registered.digest, obligation.obligation_id, facts, run=run)
            fingerprint = sha256(observation_text(artifact).encode()).hexdigest()
            proof = EvidenceRecord(f"slo-result-{index}", obligation.obligation_id, target, revisions,
                                   obligation.verifier_version, captured, valid_until, VerificationResult.PASS,
                                   "controlled-slo-observation", fingerprint)
            envelope = signer.sign(proof, issued_at=captured)
            response = client.post(publish_url, headers=idp.token(tenant, "attestor"),
                                   json={"envelope": envelope.document, "artifact": artifact})
            assert response.status_code == expected, response.text
            return envelope, artifact

        def read():
            response = client.get(url, headers=idp.token(tenant, "auditor"))
            assert response.status_code == 200 and response.json()["report"]["execution_authorized"] is False
            return next(row for area in response.json()["report"]["areas"] for row in area["requirements"]
                        if row["id"] == obligation.obligation_id)

        for index, case in enumerate(cases):
            publish(index, case, 422)
        assert read()["result"] == "unknown"
        valid = len(cases)
        publish(valid, measurement, 201)
        report = read()
        assert report["result"] == "pass" and report["proof"]["service_level"] == measurement
        stale, raw = publish(valid + 1, cases[0], 422)
        PostgresEvidenceObservations(service["connect"], tenant_id=tenant).record(app, obligation.obligation_id, raw)
        PostgresSignedEvidence(service["connect"], tenant_id=tenant).save_envelope(stale)
        report = read()
        assert report["result"] == "unknown" and "proof" not in report
    assert post_change_slo.brackets_cutover(measurement, issued + timedelta(seconds=75))
    assert not post_change_slo.brackets_cutover(measurement, issued + timedelta(seconds=85))
    assert not post_change_slo.brackets_cutover(measurement, issued + timedelta(seconds=75),
                                                pause_at=issued + timedelta(seconds=39))


def test_native_readiness_requires_retained_restore_evidence_from_this_run(service, tmp_path, capsys):
    from sova.domain.service_contracts import ServiceContract
    from sova.qualification.__main__ import main as qualification_cli

    plane, tenant, app = (service[key] for key in ("plane", "tenant", "app"))
    target = ResourceScope(tenant, app, "onprem", "orders")
    source = replace(target, environment_id="source")
    revisions = RevisionSet(*("a" * 64,) * 4)
    issued = plane.clock() - timedelta(minutes=2)
    valid_until = issued + timedelta(minutes=10)
    run = {"run_id": "restore-run", "cutover_operation_id": "restore-shift", "postcheck_operation_id": "restore-watch"}
    policy = {"archive_profile_sha256": "b" * 64, "maximum_recovery_ms": 4000,
              "maximum_recovery_point_gap_ms": 1000, "minimum_retention_seconds": 3600}
    document = service["world"]["contract"].document
    document["spec"]["operations"]["retained_restore"] = policy
    with pytest.raises(ContractError, match="independent program gate"):
        ServiceContract.from_document(document)
    document["spec"]["security"]["program_gate_required"] = True
    registered = plane.register(service["people"][Role.REGISTRAR], "service_contract", app,
        registry_codec.encode(ServiceContract.from_document(document)), expected_revision=0)
    restore_key = Ed25519PrivateKey.generate()
    signer = Ed25519EvidenceSigner(restore_key, issuer_id="restore-observer", key_id="restore-key")
    base_program = six_area_program(source, target, revisions, issued_at=issued, valid_until=valid_until, run=run)
    issuers = {item.obligation.verifier_version: "unconfigured-test-verifier" for item in base_program.requirements}
    issuers[retained_restore.VERIFIER] = signer.issuer_id
    program = replace(base_program, verifier_issuers=tuple(sorted(issuers.items())), service_contract_digest=registered.digest)
    lifecycle = PostgresLifecycleRepository(service["connect"], tenant_id=tenant)
    PostgresMigrationProgramRepository(lifecycle).save_program(program, actor_id="test-publisher")
    PostgresVerifierRegistry(service["connect"], tenant_id=tenant, application_id=app).publish(VerifierTrustChange(
        tenant, app, 1, VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex,
            (target,), (retained_restore.VERIFIER,), issued, valid_until),
        "requester", "approver", "Register restore verifier", issued, valid_until))
    spec = {"program_sha256": program.fingerprint, "contract_sha256": registered.digest, "issuers": issuers, "run": run}
    reader = OperationalReadModels([{"tenant_id": tenant, "application_id": app, "health": None, "cost": None,
                                     "migration_program": spec}])
    issuer = Issuer()
    auth = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=issuer.jwks)
    url = f"/v1/tenants/{tenant}/applications/{app}"
    measurement = {
        "method": retained_restore.METHOD, "environment_id": target.environment_id,
        "archive_profile_sha256": policy["archive_profile_sha256"], "backup_version_sha256": "c" * 64,
        "report_sha256": "d" * 64, "recovered_rows": 12, "excluded_later_rows": 1,
        "source_offline": True, "archive_version_confirmed": True, "altered_wal_refused": True,
        "unrelated_key_refused": True, "restored_read_only": True,
        "recovered_through": (issued + timedelta(seconds=5)).isoformat(),
        "source_required_through_at": (issued + timedelta(seconds=5, milliseconds=900)).isoformat(),
        "restore_started_at": (issued + timedelta(seconds=10)).isoformat(),
        "verified_at": (issued + timedelta(seconds=13)).isoformat(),
        "retain_until": (issued + timedelta(days=1)).isoformat(),
    }
    binding = {"program_sha256": program.fingerprint, "run": run}
    raw = json.dumps(binding | {"version": 1, "contract_sha256": registered.digest,
        "measurement": {key: value for key, value in measurement.items() if key != "report_sha256"}})
    cli = ["retained-restore-observation"]
    for name, contents in (("program", json.dumps(program.document)), ("contract", json.dumps(document)),
                           ("run-binding", json.dumps(binding)), ("restore-report", raw)):
        path = tmp_path / f"{name}.json"
        path.touch(mode=0o600)
        path.write_text(contents)
        cli.extend(("--" + name, str(path)))
    assert qualification_cli(cli + ["--restore-report-sha256", "0" * 64]) == 2
    capsys.readouterr()
    assert qualification_cli(cli + ["--restore-report-sha256", sha256(raw.encode()).hexdigest()]) == 0
    prepared = json.loads(capsys.readouterr().out)
    assert prepared["signed"] is prepared["authorizes_execution"] is False
    assert prepared["artifact"]["observation"]["report_sha256"] == sha256(raw.encode()).hexdigest()
    key_file, signed_output = (tmp_path / filename for filename in ("offline-key", "signed-restore.json"))
    key_file.touch(mode=0o600)
    key_file.write_text(restore_key.private_bytes_raw().hex())
    sign_command = ["sign-retained-restore-observation", *cli[1:], "--restore-report-sha256", sha256(raw.encode()).hexdigest(),
                    "--key-file", str(key_file), "--key-id", signer.key_id, "--output", str(signed_output)]
    assert qualification_cli(sign_command + ["--issuer", "wrong-issuer"]) == 2
    assert not signed_output.exists()
    assert qualification_cli(sign_command + ["--issuer", signer.issuer_id, "--valid-minutes", "0"]) == 2
    assert not signed_output.exists()
    capsys.readouterr()
    assert qualification_cli(sign_command + ["--issuer", signer.issuer_id]) == 0
    signed_summary = json.loads(capsys.readouterr().out)
    assert signed_summary["signed"] is True and signed_summary["authorizes_execution"] is False
    assert signed_output.stat().st_mode & 0o777 == 0o600
    signed = json.loads(signed_output.read_text())
    assert signed["artifact"] == prepared["artifact"]
    assert qualification_cli(sign_command + ["--issuer", signer.issuer_id]) == 2
    assert json.loads(signed_output.read_text()) == signed

    def publication(index, facts):
        captured = issued + timedelta(seconds=20, microseconds=index)
        artifact = bind_program_observation(program, registered.digest, retained_restore.OBLIGATION, facts, run=run)
        proof = EvidenceRecord(f"restore-result-{index}", retained_restore.OBLIGATION, target, revisions,
            retained_restore.VERIFIER, captured, valid_until, VerificationResult.PASS, "controlled-restore-observation",
            sha256(observation_text(artifact).encode()).hexdigest())
        return signer.sign(proof, issued_at=captured), artifact

    with TestClient(create_app(plane, auth, operational_reads=reader)) as client:
        def submit(index, facts, status):
            envelope, artifact = publication(index, facts)
            response = client.post(url + "/migration-observations", headers=issuer.token(tenant, "attestor"),
                                   json={"envelope": envelope.document, "artifact": artifact})
            assert response.status_code == status
            return envelope, artifact

        def read():
            response = client.get(url + "/migration-readiness", headers=issuer.token(tenant, "auditor"))
            assert response.status_code == 200
            report = response.json()["report"]
            assert report["execution_authorized"] is False
            return next(row for area in report["areas"] for row in area["requirements"]
                        if row["id"] == retained_restore.OBLIGATION)

        invalid = ({"report_sha256": "d" * 64}, measurement | {"source_offline": False},
            measurement | {"environment_id": "source"}, measurement | {"archive_profile_sha256": "f" * 64},
            measurement | {"retain_until": (issued + timedelta(seconds=28)).isoformat()},
            measurement | {"verified_at": (issued + timedelta(seconds=15)).isoformat()},
            measurement | {"source_required_through_at": (issued + timedelta(seconds=7)).isoformat()})
        for index, facts in enumerate(invalid):
            submit(index, facts, 422)
        assert read()["result"] == "unknown"
        publication_error = client.post(url + "/migration-observations", headers=issuer.token(tenant, "auditor"), json=signed)
        assert publication_error.status_code == 403
        first_publish = client.post(url + "/migration-observations", headers=issuer.token(tenant, "attestor"), json=signed)
        assert first_publish.status_code == 201 and first_publish.json()["evidence_id"] == signed_summary["evidence_id"]
        assert client.post(url + "/migration-observations", headers=issuer.token(tenant, "attestor"), json=signed).json() == first_publish.json()
        result = read()
        assert result["result"] == "pass"
        assert result["proof"]["retained_restore"] == {
            "recovered_rows": 12, "excluded_later_rows": 1, "recovery_ms": 3000, "maximum_recovery_ms": 4000,
            "recovery_point_gap_ms": 900, "maximum_recovery_point_gap_ms": 1000, "retain_until": measurement["retain_until"],
        }
        # A newer legacy-format artifact can also arrive through server-side
        # ingestion. The live query must not reuse the older accepted PASS.
        stale, raw = submit(len(invalid) + 1, invalid[0], 422)
        PostgresEvidenceObservations(service["connect"], tenant_id=tenant).record(app, retained_restore.OBLIGATION, raw)
        PostgresSignedEvidence(service["connect"], tenant_id=tenant).save_envelope(stale)
        assert read()["result"] == "unknown"

    step = PlanStep("switch", target, "test-ingress", "set_ingress", '{"blocked":true}', "readback")
    actions = (PhaseAction(step.adapter_id, step.action, MigrationPhase.CUTOVER),)
    phase = compile_migration_phase(program, MigrationPhase.CUTOVER, plan_id="retained-restore-cutover", created_by="planner",
                                   steps=(step,), action_registry=actions, valid_until=valid_until)
    programs = PostgresMigrationProgramRepository(lifecycle)
    with pytest.raises(ContractError, match="complete retained restore observation"):
        programs.require_evidence(phase, (stale.evidence,))
    valid, artifact = publication(0, measurement)
    observations = PostgresEvidenceObservations(service["connect"], tenant_id=tenant)
    assert observations.record(app, retained_restore.OBLIGATION, artifact) == valid.evidence.artifact_digest
    assert programs.require_evidence(phase, (valid.evidence,)) == program_run_digest(run)
    holds = PostgresSecurityHolds(service["connect"], tenant_id=tenant)
    with lifecycle.transaction() as conn:
        raised_at, = conn.execute("SELECT clock_timestamp()").fetchone()
    active = SecurityHold("restore-hold", target, "security", "Review retained restore evidence", raised_at)
    holds.open_hold(active)
    with pytest.raises(ContractError, match="current security hold state"):
        programs.require_evidence(phase, (valid.evidence,))
    holds.release_hold(app, HoldRelease(active.hold_id, target, revisions, 1, "incident-owner", "approver",
        "Restore review completed", "release-proof", "e" * 64, raised_at, raised_at + timedelta(minutes=1)))
    with pytest.raises(ContractError, match="Restore timing must belong to this active migration run"):
        programs.require_evidence(phase, (valid.evidence,))


def test_native_readiness_binds_azure_blob_parity_to_the_registered_run(service, tmp_path, capsys, monkeypatch):
    from sova.domain.service_contracts import ServiceContract
    from sova.qualification import azure_blob_parity as qualification
    from sova.qualification.__main__ import main as cli

    plane, tenant, app = (service[key] for key in ("plane", "tenant", "app"))
    source = ResourceScope(tenant, app, "onprem", "orders")
    target = replace(source, environment_id="azure")
    policy = {"registration_sha256": "a" * 64, "source_manifest_sha256": "b" * 64,
              "expected_objects": 1, "expected_bytes": 34}
    document = service["world"]["contract"].document
    document["spec"]["security"]["program_gate_required"] = True
    document["spec"]["operations"][azure_blob_parity.POLICY_FIELD] = policy
    contract = ServiceContract.from_document(document)
    plane.register(service["people"][Role.REGISTRAR], "service_contract", app, registry_codec.encode(contract), expected_revision=0)
    issued = datetime.now(UTC) - timedelta(seconds=1)
    expiry = issued + timedelta(minutes=5)
    run = {"run_id": "azure-paired-run", "cutover_operation_id": "azure-cutover", "postcheck_operation_id": "azure-watch"}
    base = six_area_program(source, target, RevisionSet(*("c" * 64,) * 4), issued_at=issued, valid_until=expiry, run=run)
    key = Ed25519PrivateKey.generate()
    signer = Ed25519EvidenceSigner(key, issuer_id="blob-verifier", key_id="blob-key")
    issuers = {item.obligation.verifier_version: "another-verifier" for item in base.requirements}
    lifecycle = PostgresLifecycleRepository(service["connect"], tenant_id=tenant)
    programs = PostgresMigrationProgramRepository(lifecycle)
    with pytest.raises(ContractError, match="own pinned destination verification channel"):
        programs.save_program(replace(base, verifier_issuers=tuple(sorted(issuers.items())),
            service_contract_digest=contract.fingerprint), actor_id="registrar")
    obligation = VerificationObligation(azure_blob_parity.OBLIGATION, target, Gate.PROTECTION, azure_blob_parity.VERIFIER)
    issuers[obligation.verifier_version] = signer.issuer_id
    program = replace(base, requirements=base.requirements + (ProgramRequirement(MigrationArea.DESTINATION, obligation, "Azure Blob bytes"),),
        verifier_issuers=tuple(sorted(issuers.items())), service_contract_digest=contract.fingerprint)
    programs.save_program(program, actor_id="registrar")
    PostgresVerifierRegistry(service["connect"], tenant_id=tenant, application_id=app).publish(VerifierTrustChange(
        tenant, app, 1, VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex, (target,),
            (azure_blob_parity.VERIFIER,), issued, expiry), "requester", "approver", "Independent Blob comparison", issued, expiry))

    def write(name, payload):
        path = tmp_path / name
        path.touch(mode=0o600)
        path.write_text(payload)
        return str(path)

    binding = {"program_sha256": program.fingerprint, "run": run}
    enrolled = ["--program", write("program", json.dumps(program.document)), "--contract", write("contract", contract.canonical),
                "--run-binding", write("binding", json.dumps(binding))]
    report, signed_path = tmp_path / "comparison.json", tmp_path / "signed.json"

    def compare(_, pin, *_inputs, expected_scope, expected_manifest):
        assert (pin, expected_scope, expected_manifest) == (policy["registration_sha256"],
            (tenant, app, "onprem", "azure"), policy["source_manifest_sha256"])
        captured = datetime.now(UTC)
        return {"source_manifest_sha256": expected_manifest, "destination_versions_sha256": "d" * 64,
            "arm_observation_sha256": "e" * 64, "objects_verified": 1, "bytes_verified": 34,
            "observed_at": captured.isoformat(), "valid_until": expiry.isoformat(), "authorizes_execution": False}

    monkeypatch.setattr(qualification, "compare_registered_blob_prefix", compare)
    assert cli(["measure-azure-blob-parity", *enrolled, "--registration", "controlled-arm", "--source-manifest", "controlled-bytes",
        "--arm-token-file", "controlled-arm-identity", "--blob-token-file", "controlled-blob-identity", "--ca-file", "controlled-ca",
        "--output", str(report)]) == 0
    captured = json.loads(capsys.readouterr().out)
    assert captured["signed"] is captured["authorizes_execution"] is False
    sign = ["sign-azure-blob-parity", *enrolled, "--blob-report", str(report), "--key-file", write("blob.key", key.private_bytes_raw().hex()),
            "--issuer", signer.issuer_id, "--key-id", signer.key_id, "--output", str(signed_path), "--blob-report-sha256"]
    assert cli(sign + ["0" * 64]) == 2 and not signed_path.exists()
    assert cli(sign + [captured["report_sha256"]]) == 0 and signed_path.stat().st_mode & 0o777 == 0o600
    signed = json.loads(signed_path.read_text())
    assert signed["artifact"]["run"] == run
    reader = OperationalReadModels([{"tenant_id": tenant, "application_id": app, "health": None, "cost": None,
        "migration_program": binding | {"contract_sha256": contract.fingerprint, "issuers": issuers}}])
    oidc = Issuer()
    auth = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=oidc.jwks)
    url = f"/v1/tenants/{tenant}/applications/{app}"
    with TestClient(create_app(plane, auth, operational_reads=reader)) as api:
        publish = url + "/migration-observations"
        denied = api.post(publish, headers=oidc.token(tenant, "auditor"), json=signed)
        assert denied.status_code == 403
        assert api.post(publish, headers=oidc.token(tenant, "attestor"), json=signed).status_code == 201
        result = api.get(url + "/migration-readiness", headers=oidc.token(tenant, "auditor")).json()["report"]
        row = next(row for area in result["areas"] for row in area["requirements"] if row["id"] == azure_blob_parity.OBLIGATION)
        assert row["result"] == "pass" and result["execution_authorized"] is False
        assert row["proof"]["azure_blob_parity"] == {"objects_verified": 1, "bytes_verified": 34}
    if parent := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS"):
        from qualification_private_files import private_file

        private_file(Path(parent) / "azure-blob-parity-acceptance.json", json.dumps({
            "input": "controlled_provider_observation", "wrong_digest_denied": True, "auditor_publication_denied": True,
            "verified_objects": 1, "verified_bytes": 34, "authorizes_execution": False,
        }, sort_keys=True))


def test_native_readiness_binds_private_azure_vault_version_to_the_current_run(service, tmp_path, capsys, monkeypatch):
    from qualification_private_files import private_file
    from sova.adapters.signed_evidence_codec import decode_envelope
    from sova.domain.migration_program import require_program_policy_observation
    from sova.domain.service_contracts import ServiceContract
    from sova.qualification import azure_vault_parity as qualification
    from sova.qualification.__main__ import main as cli

    plane, tenant, app = (service[key] for key in ("plane", "tenant", "app"))
    source = ResourceScope(tenant, app, "onprem", "orders")
    target = replace(source, environment_id="azure")
    policy = {"registration_sha256": "a" * 64, "version_identity_sha256": "b" * 64}
    document = service["world"]["contract"].document
    document["spec"]["operations"][azure_vault_parity.POLICY_FIELD] = policy
    with pytest.raises(ContractError, match="independent migration program gate"):
        ServiceContract.from_document(document)
    document["spec"]["security"]["program_gate_required"] = True
    contract = ServiceContract.from_document(document)
    plane.register(service["people"][Role.REGISTRAR], "service_contract", app, registry_codec.encode(contract), expected_revision=0)
    issued = datetime.now(UTC) - timedelta(seconds=1)
    expires = issued + timedelta(minutes=5)
    run = {"run_id": "vault-comparison", "cutover_operation_id": "vault-cutover", "postcheck_operation_id": "vault-postcheck"}
    base = six_area_program(source, target, RevisionSet(*("c" * 64,) * 4), issued_at=issued, valid_until=expires, run=run)
    key = Ed25519PrivateKey.generate()
    signer = Ed25519EvidenceSigner(key, issuer_id="independent-vault-observer", key_id="vault-key")
    obligation = VerificationObligation(azure_vault_parity.OBLIGATION, target, Gate.PROTECTION, azure_vault_parity.VERIFIER)
    issuers = {item.obligation.verifier_version: "other-verifier" for item in base.requirements}
    programs = PostgresMigrationProgramRepository(PostgresLifecycleRepository(service["connect"], tenant_id=tenant))
    base = replace(base, service_contract_digest=contract.fingerprint, verifier_issuers=tuple(sorted(issuers.items())))
    with pytest.raises(ContractError, match="pinned destination verification channel"):
        programs.save_program(base, actor_id="vault-registrar")
    issuers[azure_vault_parity.VERIFIER] = signer.issuer_id
    program = replace(base, requirements=base.requirements + (
        ProgramRequirement(MigrationArea.DESTINATION, obligation, "Compare registered Key Vault secret version"),),
        verifier_issuers=tuple(sorted(issuers.items())))
    programs.save_program(program, actor_id="vault-registrar")
    PostgresVerifierRegistry(service["connect"], tenant_id=tenant, application_id=app).publish(VerifierTrustChange(
        tenant, app, 1, VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex, (target,),
            (azure_vault_parity.VERIFIER,), issued, expires), "vault-requester", "vault-approver",
        "Review private version evidence", issued, expires))

    def capture(_, registration, *_paths, expected_scope, expected_version):
        assert registration == policy["registration_sha256"] and expected_scope == (tenant, app, "azure")
        assert expected_version == policy["version_identity_sha256"]
        return {"source": "azure_key_vault", "assurance": "registered_secret_version_match",
                "scope": dict(tenant_id=tenant, application_id=app, environment_id="azure", resource_id="private-vault-fixture"),
                "observed_at": datetime.now(UTC).isoformat(), "valid_until": expires.isoformat(),
                "version_identity_sha256": expected_version, "arm_observation_sha256": "d" * 64,
                "authorizes_execution": False}

    monkeypatch.setattr(qualification, "observe_registered_vault_secret", capture)
    binding = {"program_sha256": program.fingerprint, "run": run}
    files = {"program": json.dumps(program.document), "contract": contract.canonical, "run-binding": json.dumps(binding)}
    enrolled = [part for name, content in files.items() for part in ("--" + name, str(private_file(tmp_path / name, content)))]
    report, signed_path = tmp_path / "vault-report", tmp_path / "signed-vault"
    assert cli(["measure-azure-vault-parity", *enrolled, "--registration", "controlled-registration",
        "--arm-token-file", "controlled-arm", "--vault-token-file", "controlled-secret-reader", "--ca-file", "controlled-ca",
        "--comparison-key-file", "controlled-comparison-key", "--output", str(report)]) == 0
    captured = json.loads(capsys.readouterr().out)
    sign = ["sign-azure-vault-parity", *enrolled, "--issuer", signer.issuer_id, "--key-id", signer.key_id,
        "--key-file", str(private_file(tmp_path / "key", key.private_bytes_raw().hex())), "--output", str(signed_path), "--vault-report"]
    altered = json.loads(report.read_text())
    altered["run"]["run_id"] = "different-run"
    wrong_report = private_file(tmp_path / "wrong-run", json.dumps(altered))
    assert cli([*sign, str(wrong_report), "--vault-report-sha256", sha256(wrong_report.read_bytes()).hexdigest()]) == 2
    assert cli([*sign, str(report), "--vault-report-sha256", "0" * 64]) == 2 and not signed_path.exists()
    assert cli([*sign, str(report), "--vault-report-sha256", captured["report_sha256"]]) == 0
    signed = json.loads(signed_path.read_text())
    facts = signed["artifact"]["observation"]
    valid = decode_envelope(signed["envelope"])
    with pytest.raises(ContractError, match="current observation window"):
        require_program_policy_observation(valid.evidence, program, contract.document["spec"], facts,
                                           captured_after=azure_vault_parity.observation_time(facts["started_at"]))
    altered = bind_program_observation(program, contract.fingerprint, obligation.obligation_id,
        facts | {"version_identity_sha256": "e" * 64}, run=run)
    wrong = replace(valid.evidence, evidence_id="wrong-version", artifact_digest=sha256(observation_text(altered).encode()).hexdigest())
    invalid = {"envelope": signer.sign(wrong, issued_at=wrong.observed_at).document, "artifact": altered}
    reader = OperationalReadModels([{"tenant_id": tenant, "application_id": app, "health": None, "cost": None,
        "migration_program": binding | {"contract_sha256": contract.fingerprint, "issuers": issuers}}])
    oidc = Issuer()
    auth = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=oidc.jwks)
    url = f"/v1/tenants/{tenant}/applications/{app}"
    with TestClient(create_app(plane, auth, operational_reads=reader)) as api:
        publish = url + "/migration-observations"
        assert api.post(publish, headers=oidc.token(tenant, "auditor"), json=signed).status_code == 403
        assert api.post(publish, headers=oidc.token(tenant, "attestor"), json=invalid).status_code == 422
        accepted = api.post(publish, headers=oidc.token(tenant, "attestor"), json=signed)
        assert accepted.status_code == 201
        assert api.post(publish, headers=oidc.token(tenant, "attestor"), json=signed).json() == accepted.json()
        response = api.get(url + "/migration-readiness", headers=oidc.token(tenant, "auditor"))
        readiness = response.json()["report"]
        row = next(row for area in readiness["areas"] for row in area["requirements"] if row["id"] == obligation.obligation_id)
        assert row["result"] == "pass" and row["proof"]["azure_vault_parity"] == {"verified_secret_versions": 1}
        assert readiness["execution_authorized"] is False
        assert "private-vault-fixture" not in report.read_text() + signed_path.read_text() + response.text
    if parent := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS"):
        private_file(Path(parent) / "azure-vault-parity-acceptance.json", json.dumps({
            "input": "controlled_provider_observation", "verified_secret_versions": 1, "authorizes_execution": False,
            "wrong_run_denied": True, "wrong_version_denied": True, "later_hold_requires_fresh_evidence": True,
        }, sort_keys=True))


def test_native_readiness_binds_cost_quotes_at_publish_read_and_stored_phase(service, tmp_path, capsys):
    from qualification_orders import serve
    from qualification_postgres import certificates
    from qualification_private_files import private_file

    from sova.adapters.signed_evidence_codec import decode_envelope
    from sova.domain.costs import COST_CATEGORIES, TRANSITION_CATEGORIES
    from sova.domain.service_contracts import ServiceContract
    from sova.qualification.__main__ import main as cli

    plane, tenant, app = (service[key] for key in ("plane", "tenant", "app"))
    issued = datetime.now(UTC) - timedelta(seconds=2)
    expiry = issued + timedelta(minutes=3)
    source = ResourceScope(tenant, app, "cost-source", "source-orders")
    target = ResourceScope(tenant, app, "cost-destination", "target-orders")
    document = service["world"]["contract"].document
    spec = document["spec"]
    spec["security"]["program_gate_required"] = True
    workload = {"sha256": "c" * 64, "scheduled_requests": 10}
    spec["availability"]["client_workload_profile"] = workload
    interval = {"observed_at": issued.isoformat(), "valid_until": (expiry - timedelta(seconds=10)).isoformat()}

    def items(categories):
        return [{"category": category, "amount": "1.50", "source_ref": "private-quote-origin", "source_sha256": "d" * 64}
                for category in categories]

    def quote(scope):
        return interval | {"environment_id": scope.environment_id, "resource_id": scope.resource_id,
                           "allocation_ref": "private-meter", "items": items(COST_CATEGORIES)}

    raw = json.dumps({
        "version": 1, "tenant_id": tenant, "application_id": app, "currency": "KRW", "period_hours": "10",
        "workload_sha256": workload["sha256"], "slo_sha256": priced_comparison.slo_fingerprint(spec["availability"]),
        "source": quote(source), "target": quote(target),
        "transition": interval | {"source_environment_id": source.environment_id, "target_environment_id": target.environment_id,
                                  "items": items(TRANSITION_CATEGORIES)},
    })
    quote_pin = sha256(raw.encode()).hexdigest()
    policy = {"record_sha256": quote_pin, "currency": "KRW", "horizon_hours": "24"}
    spec["operations"][priced_comparison.POLICY_FIELD] = policy
    contract = ServiceContract.from_document(document)
    plane.register(service["people"][Role.REGISTRAR], "service_contract", app, registry_codec.encode(contract), expected_revision=0)
    run = {"run_id": "quoted-run", "cutover_operation_id": "quoted-cutover", "postcheck_operation_id": "quoted-watch"}
    base = six_area_program(source, target, RevisionSet(*("a" * 64,) * 4), issued_at=issued, valid_until=expiry, run=run)
    key = Ed25519PrivateKey.generate()
    signer = Ed25519EvidenceSigner(key, issuer_id="independent-cost-verifier", key_id="cost-test-key")
    issuers = {item.obligation.verifier_version: "other-verifier" for item in base.requirements}
    issuers[priced_comparison.VERIFIER] = signer.issuer_id
    program = replace(base, verifier_issuers=tuple(sorted(issuers.items())), service_contract_digest=contract.fingerprint)
    lifecycle = PostgresLifecycleRepository(service["connect"], tenant_id=tenant)
    programs = PostgresMigrationProgramRepository(lifecycle)
    programs.save_program(program, actor_id="cost-registrar")
    PostgresVerifierRegistry(service["connect"], tenant_id=tenant, application_id=app).publish(VerifierTrustChange(
        tenant, app, 1, VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex, (target,),
            (priced_comparison.VERIFIER,), issued, expiry), "cost-requester", "cost-approver",
        "Independently review price inputs", issued, expiry))

    def file(name, contents):
        return str(private_file(tmp_path / name, contents))

    binding = {"program_sha256": program.fingerprint, "run": run}
    out = tmp_path / "signed-quotes"
    enrolled = ["--program", file("program", json.dumps(program.document)),
                "--contract", file("contract", contract.canonical), "--run-binding", file("run", json.dumps(binding))]
    command = ["sign-priced-comparison", *enrolled,
               "--issuer", signer.issuer_id, "--key-id", signer.key_id, "--output", str(out),
               "--key-file", file("key", key.private_bytes_raw().hex()), "--cost-quotes"]
    assert cli(command + [file("changed-quote", raw + "\n")]) == 2 and not out.exists()
    assert cli(command + [file("verified-quote", raw)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["signed"] and output["authorizes_execution"] is False
    signed = json.loads(out.read_text())
    valid = decode_envelope(signed["envelope"])
    assert valid.evidence.valid_until == datetime.fromisoformat(interval["valid_until"])
    assert signed["artifact"]["run"] == run

    def altered(facts, *, expires=valid.evidence.valid_until):
        artifact = bind_program_observation(program, contract.fingerprint, priced_comparison.OBLIGATION, facts, run=run)
        record = replace(valid.evidence, evidence_id="mismatched-cost-proof", valid_until=expires,
                         artifact_digest=sha256(observation_text(artifact).encode()).hexdigest())
        envelope = signer.sign(record, issued_at=record.observed_at)
        return envelope, {"envelope": envelope.document, "artifact": artifact}

    reader = OperationalReadModels([{"tenant_id": tenant, "application_id": app, "health": None, "cost": None,
        "migration_program": binding | {"contract_sha256": contract.fingerprint, "issuers": issuers}}])
    oidc = Issuer()
    auth = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=oidc.jwks)
    url = f"/v1/tenants/{tenant}/applications/{app}"
    facts = signed["artifact"]["observation"]
    unbound, bad = altered({"report_sha256": quote_pin})
    application = create_app(plane, auth, operational_reads=reader)
    with TestClient(application) as api:
        publication = url + "/migration-observations"
        attestor = oidc.token(tenant, "attestor")
        auditor = oidc.token(tenant, "auditor")
        assert api.post(publication, json=signed, headers=auditor).status_code == 403
        invalid = [bad, altered(facts, expires=expiry)[1]]
        for field, wrong in (("currency", "USD"), ("target_resource_id", "another-vm"),
                             ("workload_sha256", "0" * 64), ("horizon_hours", "25"),
                             ("estimate_valid_until", "missing"), ("slo_sha256", "1" * 64)):
            invalid.append(altered(facts | {field: wrong})[1])
        assert all(api.post(publication, json=payload, headers=attestor).status_code == 422 for payload in invalid)
        tls = tmp_path / "quote-publication-tls"
        tls.mkdir(mode=0o700)
        certificates(tls)
        ca = tls / "ca.pem"
        with serve(application, certificate=tls / "server/server.pem", key=tls / "server/server-key.pem") as origin:
            publication_profile = file("quote-publication", json.dumps({
                "origin": origin, "network_address": "127.0.0.1", "program_sha256": program.fingerprint,
                "ca_file": str(ca), "ca_sha256": sha256(ca.read_bytes()).hexdigest(),
                "bearer_token_file": file("quote-token", attestor["authorization"][7:]),
            }))
            delivery = ["publish-observation", *enrolled, "--signed-file", str(out),
                        "--publication-profile", publication_profile, "--publication-profile-sha256",
                        sha256(Path(publication_profile).read_bytes()).hexdigest(), "--signed-sha256"]
            assert cli(delivery + ["0" * 64]) == 2
            assert capsys.readouterr().out == ""
            signed_pin = sha256(out.read_bytes()).hexdigest()
            assert cli(delivery + [signed_pin]) == 0
            receipt = json.loads(capsys.readouterr().out)
            assert receipt["evidence_id"] == valid.evidence.evidence_id
            assert receipt["published"] and receipt["authorizes_execution"] is False
            assert cli(delivery + [signed_pin]) == 0
            assert json.loads(capsys.readouterr().out) == receipt

        def read():
            response = api.get(url + "/migration-readiness", headers=auditor)
            assert response.status_code == 200 and "private-quote-origin" not in response.text
            report = response.json()["report"]
            assert report["execution_authorized"] is False
            return next(row for area in report["areas"] for row in area["requirements"] if row["id"] == priced_comparison.OBLIGATION)

        assert read()["proof"]["priced_comparison"] == policy | {"period_hours": "10"}
        # Direct storage was an older ingestion path. It may never turn an
        # unbound digest into a priced comparison during a phase replay.
        PostgresEvidenceObservations(service["connect"], tenant_id=tenant).record(app, priced_comparison.OBLIGATION, bad["artifact"])
        step = PlanStep("prepare-cost", target, "owned-test", "prepare-target", "{}", "verify-target")
        phase = compile_migration_phase(program, MigrationPhase.PREPARE, plan_id="quoted-prepare", created_by="planner",
            steps=(step,), action_registry=(PhaseAction(step.adapter_id, step.action, MigrationPhase.PREPARE),), valid_until=expiry)
        with pytest.raises(ContractError, match="estimate|evidence"):
            programs.require_evidence(phase, (unbound.evidence,))
        assert programs.require_evidence(phase, (valid.evidence,)) == program_run_digest(run)
        holds = PostgresSecurityHolds(service["connect"], tenant_id=tenant)
        with lifecycle.transaction() as conn:
            raised, = conn.execute("SELECT clock_timestamp()").fetchone()
        hold = SecurityHold("cost-evidence-review", target, "security", "Review attestation freshness", raised)
        holds.open_hold(hold)
        with pytest.raises(ContractError, match="current security hold state"):
            programs.require_evidence(phase, (valid.evidence,))
        holds.release_hold(app, HoldRelease(hold.hold_id, target, program.revisions, 1, "incident-owner", "approver",
            "Completed the review", "release-proof", "e" * 64, raised, raised + timedelta(minutes=1)))
        with pytest.raises(ContractError, match="rechecked after"):
            programs.require_evidence(phase, (valid.evidence,))
        assert read()["result"] == "unknown"
        assert api.post(publication, json=signed, headers=attestor).status_code == 422

    if parent := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS"):
        private_file(Path(parent) / "priced-comparison-acceptance.json", json.dumps({
            "input": "synthetic_estimates", "live_tls_publication": True, "exact_receipt_replayed": True,
            "wrong_file_denied": True, "auditor_publication_denied": True, "wrong_scopes_denied": True,
            "post_release_proof_required": True, "authorizes_execution": False,
        }, sort_keys=True))


@pytest.mark.parametrize("assessment", ["pass", "wrong-output", "latency"])
def test_native_readiness_compares_signed_ai_receipts_to_exact_database_attempts(service, tmp_path, capsys, assessment):
    from test_hosted_ai_text import route_document
    from sova_security.adapters.signed_evidence_codec import decode_envelope

    from sova.adapters.postgres_ai_dispatch import PostgresAIDispatch
    from sova.domain.service_contracts import ServiceContract
    from sova.qualification.__main__ import main as cli
    from sova.service.ai_text import _binding

    plane, tenant, app = (service[key] for key in ("plane", "tenant", "app"))
    now = datetime.now(UTC)
    source = ResourceScope(tenant, app, "cloud", "orders")
    target = replace(source, environment_id="private-vm")
    model = {"model_arn": "arn:aws:bedrock:ap-northeast-2::foundation-model/amazon.nova-lite-v1:0",
             "profile_models": [], "max_tokens": 16}
    configured = route_document(model, now, deployment_sha256="b" * 64, evidence_sha256="a" * 64,
                                provider="bedrock", tenant=tenant)["routes"][0]
    binding = _binding(configured | {"application_id": app})
    scope = binding.endpoint.scope
    policy = {"endpoint_id": scope.resource_id, "policy_digest": binding.policy.fingerprint,
              "deployment_revision": binding.endpoint.deployment_revision, "samples": 1, "max_age_seconds": 60}
    case = {"input_sha256": sha256(b"synthetic assessment").hexdigest(),
            "expected_output_sha256": sha256(b"billing").hexdigest()}
    manifest = canonical_json({"version": 1, "cases": [case]})
    document = service["world"]["contract"].document
    document["spec"]["security"]["program_gate_required"] = True
    document["spec"]["operations"][ai_dispatch_evidence.POLICY_FIELD] = policy
    document["spec"]["operations"][ai_quality_evidence.POLICY_FIELD] = {
        "suite_sha256": sha256(manifest.encode()).hexdigest(), "minimum_correct": 1, "maximum_case_ms": 5000,
    }
    contract = ServiceContract.from_document(document)
    plane.register(service["people"][Role.REGISTRAR], "service_contract", app, registry_codec.encode(contract), expected_revision=0)
    run = {"run_id": "local-ai-bound", "cutover_operation_id": "local-ai-cutover", "postcheck_operation_id": "local-ai-watch"}
    issued, expires = now - timedelta(seconds=1), now + timedelta(minutes=2)
    base = six_area_program(source, target, RevisionSet(*("c" * 64,) * 4), issued_at=issued, valid_until=expires, run=run)
    obligation = VerificationObligation(ai_dispatch_evidence.OBLIGATION, target, Gate.BEHAVIOR, ai_dispatch_evidence.VERIFIER)
    quality = VerificationObligation(ai_quality_evidence.OBLIGATION, target, Gate.BEHAVIOR, ai_quality_evidence.VERIFIER)
    key = Ed25519PrivateKey.generate()
    signer = Ed25519EvidenceSigner(key, issuer_id="inference-auditor", key_id="inference-key")
    quality_key = Ed25519PrivateKey.generate()
    quality_signer = Ed25519EvidenceSigner(quality_key, issuer_id="independent-model-evaluator", key_id="evaluation-key")
    channels = {item.obligation.verifier_version: "another-verifier" for item in base.requirements}
    channels[ai_dispatch_evidence.VERIFIER] = signer.issuer_id
    channels[ai_quality_evidence.VERIFIER] = quality_signer.issuer_id
    program = replace(base, requirements=base.requirements + (
        ProgramRequirement(MigrationArea.AI_RESIDENCY, obligation, "Recorded AI attempt"),
        ProgramRequirement(MigrationArea.AI_RESIDENCY, quality, "Exact behavior of the registered destination model"),
    ),
        verifier_issuers=tuple(sorted(channels.items())), service_contract_digest=contract.fingerprint)
    lifecycle = PostgresLifecycleRepository(service["connect"], tenant_id=tenant)
    programs = PostgresMigrationProgramRepository(lifecycle)
    programs.save_program(program, actor_id="registrar")
    registry = PostgresVerifierRegistry(service["connect"], tenant_id=tenant, application_id=app)
    quality_trust = None
    for producer, item in ((signer, obligation), (quality_signer, quality)):
        trust = VerifierTrust(producer.issuer_id, producer.key_id, producer.public_key_hex, (target,),
                              (item.verifier_version,), issued, expires)
        registry.publish(VerifierTrustChange(tenant, app, 1, trust, "requester", "approver",
                                            "Independent AI observer", issued, expires))
        if item == quality:
            quality_trust = trust
    reference = {"program_sha256": program.fingerprint, "run": run}
    spec = reference | {"contract_sha256": contract.fingerprint, "issuers": channels}
    reader = OperationalReadModels([{"tenant_id": tenant, "application_id": app, "health": None, "cost": None, "migration_program": spec}])

    def file(name, content):
        from qualification_private_files import private_file

        return str(private_file(tmp_path / name, content))

    enrolled = ["--program", file("ai-program", json.dumps(program.document)), "--contract", file("ai-contract", contract.canonical),
                "--run-binding", file("ai-run", json.dumps(reference))]
    assert cli(["ai-dispatch-request-ids", *enrolled]) == 0
    request_id, = json.loads(capsys.readouterr().out)["request_ids"]
    assert request_id == ai_dispatch_evidence.request_ids(program, policy)[0]
    ledger = PostgresAIDispatch(service["connect"])

    def validated(request):
        context = {"request_id": request, "endpoint": binding.endpoint, "policy": binding.policy}
        ledger.reserve(scope, daily_limit=4, input_bytes=18, output_tokens=16, **context)
        ledger.begin_provider_attempt(scope, **context)
        ledger.record_validated(scope, **context)
        return ledger.read_receipt(scope, request)

    unrelated = validated("another-request")
    wrong = ai_dispatch_evidence.summarize_receipts([unrelated | {"request_id": request_id}], program, policy)
    artifact = bind_program_observation(program, contract.fingerprint, obligation.obligation_id, wrong, run=run)
    stamp = datetime.fromisoformat(wrong["last_validated_at"])
    incorrect = EvidenceRecord("not-the-recorded-attempt", obligation.obligation_id, target, program.revisions,
        obligation.verifier_version, stamp, stamp + timedelta(seconds=30), VerificationResult.PASS, ai_dispatch_evidence.METHOD,
        sha256(observation_text(artifact).encode()).hexdigest())
    wrong_submission = {"envelope": signer.sign(incorrect, issued_at=stamp).document, "artifact": artifact}
    oidc = Issuer()
    auth = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=oidc.jwks)
    url = f"/v1/tenants/{tenant}/applications/{app}"
    with TestClient(create_app(plane, auth, operational_reads=reader)) as api:
        publish, authorization = url + "/migration-observations", oidc.token(tenant, "attestor")
        assert api.post(publish, headers=authorization, json=wrong_submission).status_code == 422
        receipt = validated(request_id)
        raw = json.dumps({"version": 1, "reference": reference, "receipts": [receipt]})
        signed_path = tmp_path / "signed-ai.json"
        sign = ["sign-ai-dispatch-receipts", *enrolled, "--ai-receipts", file("ai-receipts", raw), "--ai-receipts-sha256",
            sha256(raw.encode()).hexdigest(), "--key-file", file("ai-key", key.private_bytes_raw().hex()),
            "--issuer", signer.issuer_id, "--key-id", signer.key_id, "--output", str(signed_path)]
        assert cli(sign) == 0
        signed = json.loads(signed_path.read_text())
        assert api.post(publish, headers=authorization, json=signed).status_code == 201
        result = api.get(url + "/migration-readiness", headers=oidc.token(tenant, "auditor")).json()["report"]
        row = next(row for area in result["areas"] for row in area["requirements"] if row["id"] == obligation.obligation_id)
        assert row["result"] == "pass" and result["execution_authorized"] is False
        assert row["proof"]["ai_dispatch_evidence"] == {"verified_requests": 1, "delivery_confirmed": False}
        assert request_id not in json.dumps(row)
        quality_row = next(row for area in result["areas"] for row in area["requirements"] if row["id"] == quality.obligation_id)
        assert quality_row["result"] == "unknown"
        quality_path = tmp_path / "signed-ai-quality.json"
        sign_quality = ["sign-ai-quality-evidence", *enrolled, "--ai-receipts", str(tmp_path / "ai-receipts"),
                        "--ai-receipts-sha256", sha256(raw.encode()).hexdigest(), "--quality-suite", file("ai-suite", manifest),
                        "--key-file", file("quality-key", quality_key.private_bytes_raw().hex()),
                        "--issuer", quality_signer.issuer_id, "--key-id", quality_signer.key_id, "--output", str(quality_path)]
        outcome = {"request_id": request_id, "input_sha256": case["input_sha256"],
                   "output_sha256": case["expected_output_sha256"], "elapsed_ms": 125}
        invalid_input = json.dumps({"version": 1, "reference": reference, "outcomes": [outcome | {"input_sha256": "a" * 64}]})
        assert cli(sign_quality + ["--quality-report", file("wrong-input", invalid_input),
                                    "--quality-report-sha256", sha256(invalid_input.encode()).hexdigest()]) == 2
        assert not quality_path.exists()
        if assessment == "wrong-output":
            outcome["output_sha256"] = "f" * 64
        if assessment == "latency":
            outcome["elapsed_ms"] = 5001
        result_expected = VerificationResult.PASS if assessment == "pass" else VerificationResult.FAIL
        content = json.dumps({"version": 1, "reference": reference, "outcomes": [outcome]})
        capsys.readouterr()
        command = sign_quality + ["--quality-report", file("assessment", content), "--quality-report-sha256", sha256(content.encode()).hexdigest()]
        if result_expected == VerificationResult.FAIL:
            assert cli(command) == 2 and not quality_path.exists()
            capsys.readouterr()
            command.append("--record-failure")
        assert cli(command) == 0
        assert json.loads(capsys.readouterr().out)["verification_result"] == result_expected.value
        assessed = json.loads(quality_path.read_text())
        assert decode_envelope(assessed["envelope"]).evidence.result == result_expected
        wrong_observation = assessed["artifact"]["observation"] | {"dispatch": wrong}
        invalid = assessed["artifact"] | {"observation": wrong_observation}
        evidence = replace(incorrect, obligation_id=quality.obligation_id, verifier_version=quality.verifier_version,
                           result=result_expected,
                           artifact_digest=sha256(observation_text(invalid).encode()).hexdigest())
        assert api.post(publish, headers=authorization, json={"envelope": quality_signer.sign(evidence, issued_at=stamp).document,
                                                            "artifact": invalid}).status_code == 422
        assert api.post(publish, headers=authorization, json=assessed).status_code == 201
        step = PlanStep("switch", target, "test-inference", "verify", "{}", "readback")
        actions = (PhaseAction(step.adapter_id, step.action, MigrationPhase.CUTOVER),)
        phase = compile_migration_phase(program, MigrationPhase.CUTOVER, plan_id="model-quality-cutover", created_by="planner",
                                        steps=(step,), action_registry=actions, valid_until=expires)
        assert programs.require_evidence(phase, (decode_envelope(assessed["envelope"]).evidence,)) == program_run_digest(run)
        PostgresEvidenceObservations(service["connect"], tenant_id=tenant).record(app, quality.obligation_id, invalid)
        with pytest.raises(ContractError, match="recorded provider attempts"):
            programs.require_evidence(phase, (evidence,))

        def current_quality():
            result = api.get(url + "/migration-readiness", headers=oidc.token(tenant, "auditor")).json()["report"]
            assert not result["execution_authorized"] and not result["gate_accepted"]
            return next(row for area in result["areas"] for row in area["requirements"] if row["id"] == quality.obligation_id)

        awarded = current_quality()
        assert awarded["result"] == ("pass" if assessment == "pass" else "fail")
        assert awarded["proof"]["ai_quality_evidence"] == {"cases": 1, "correct": int(assessment != "wrong-output"),
                                                             "longest_case_ms": outcome["elapsed_ms"]}
        assert request_id not in json.dumps(awarded) and case["expected_output_sha256"] not in json.dumps(awarded)
        registry.publish(VerifierTrustChange(tenant, app, 2, replace(quality_trust, revoked=True), "requester", "approver",
                                            "Withdraw model evaluation trust", datetime.now(UTC), expires))
        assert current_quality()["result"] == "unknown"
        if directory := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS"):
            from qualification_private_files import private_file

            private_file(Path(directory) / f"model-quality-{assessment}.json", json.dumps({
                "result": awarded["result"], "summary": awarded["proof"]["ai_quality_evidence"],
                "wrong_dispatch_refused": True, "revoked_signer_hidden": True, "authorizes_execution": False,
            }, sort_keys=True))


@pytest.mark.parametrize(("unit", "budget", "overrun", "scale"), [("ms", 125, 287, 1), ("us", 62_500, 62_501, 1000)])
def test_native_readiness_checks_client_receipts_against_the_registered_budget(service, unit, budget, overrun, scale):
    from sova.domain.service_contracts import ServiceContract

    plane, tenant, app = service["plane"], service["tenant"], service["app"]
    contract_document = service["world"]["contract"].document
    workload = {"sha256": "b" * 64, "scheduled_requests": 120, f"max_first_upload_delay_{unit}": budget}
    contract_document["spec"]["security"]["program_gate_required"] = True
    contract_document["spec"]["availability"]["client_workload_profile"] = workload
    contract = ServiceContract.from_document(contract_document)
    source = ResourceScope(tenant, app, "cloud-a", "orders")
    target = replace(source, environment_id="onprem")
    revision = RevisionSet(*("a" * 64,) * 4)
    at = (plane.clock() - timedelta(seconds=2)).replace(microsecond=0)
    expiry = at + timedelta(minutes=2)
    base = six_area_program(source, target, revision, issued_at=at, valid_until=expiry)
    item = VerificationObligation("migration:client-receipts", target, Gate.POSTFLIGHT, CLIENT_COMPLETION_VERIFIER)
    program = replace(base, requirements=base.requirements + (
        ProgramRequirement(MigrationArea.MIGRATION, item, "Independently reconciled client receipts"),
    ))
    lifecycle = PostgresLifecycleRepository(service["connect"], tenant_id=tenant)
    pg_programs = PostgresMigrationProgramRepository(lifecycle)
    pg_programs.save_program(program, actor_id="test-publisher")
    saved = plane.register(service["people"][Role.REGISTRAR], registry_codec.kind_of(contract),
                          registry_codec.subject_of(contract), registry_codec.encode(contract), expected_revision=0)
    signer = Ed25519EvidenceSigner(Ed25519PrivateKey.generate(), issuer_id="client-observer", key_id="test-key")
    trust = VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex, (target,),
                         (item.verifier_version,), at - timedelta(seconds=1), expiry)
    PostgresVerifierRegistry(service["connect"], tenant_id=tenant, application_id=app).publish(
        VerifierTrustChange(tenant, app, 1, trust, "requester", "approver", "client measurement",
                            at, expiry),
    )
    spec = {"program_sha256": program.fingerprint, "contract_sha256": saved.digest,
            "issuers": {item.verifier_version: signer.issuer_id}}
    reader = OperationalReadModels([{"tenant_id": tenant, "application_id": app, "health": None,
                                     "cost": None, "migration_program": spec}])
    issuer = Issuer()
    auth = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=issuer.jwks)
    url = f"/v1/tenants/{tenant}/applications/{app}/migration-readiness"
    observations = PostgresEvidenceObservations(service["connect"], tenant_id=tenant)
    signed = PostgresSignedEvidence(service["connect"], tenant_id=tenant)
    bounds = contract.document["spec"]["availability"]
    upload_field = f"maximum_first_upload_delay_{unit}"
    projection = {
        "method": CLIENT_COMPLETION_METHOD, "latency_budget_ref": bounds["latency_budget_ref"],
        "report_sha256": "e" * 64, "scheduled": 120, "first_attempt_accepted": 120, "client_confirmed": 120,
        "database_reconciled": 120, "maximum_completion_ms": bounds["max_client_completion_wait_ms"],
        "write_admission_pause_ms": bounds["max_write_admission_pause_ms"],
        "workload_profile_sha256": workload["sha256"], upload_field: budget,
    }
    with TestClient(create_app(plane, auth, operational_reads=reader)) as client:
        statuses = (
            ({"observation": "route only"}, "unknown"),
            (projection | {"client_confirmed": 119}, "unknown"),
            (projection | {"maximum_completion_ms": bounds["max_client_completion_wait_ms"] + 1}, "unknown"),
            (projection | {"method": "reconciled_client_receipts_v1"}, "unknown"),
            (projection | {upload_field: budget + 1}, "unknown"),
            (projection, "pass"),
            (projection | {"latency_budget_ref": "different"}, "unknown"),
        )
        for index, (observed, expected) in enumerate(statuses):
            stamp = at + timedelta(microseconds=index)
            artifact = observations.record(app, item.obligation_id,
                bind_program_observation(program, saved.digest, item.obligation_id, observed))
            evidence = EvidenceRecord(f"client-case-{index}", item.obligation_id, target,
                revision, item.verifier_version, stamp, expiry, VerificationResult.PASS, "client-receipts", artifact)
            signed.save_envelope(signer.sign(evidence, issued_at=stamp))
            response = client.get(url, headers=issuer.token(tenant, "auditor"))
            report = response.json()["report"]
            row = next(row for group in report["areas"] for row in group["requirements"] if row["id"] == item.obligation_id)
            assert response.status_code == 200 and row["result"] == expected
            assert not report["execution_authorized"]
            if expected == "pass":
                assert row["proof"]["client_completion"] == {
                    "requests": 120, "maximum_completion_ms": bounds["max_client_completion_wait_ms"],
                    "completion_budget_ms": bounds["max_client_completion_wait_ms"],
                    "write_admission_pause_ms": bounds["max_write_admission_pause_ms"],
                    "write_pause_budget_ms": bounds["max_write_admission_pause_ms"],
                    "workload_profile_sha256": workload["sha256"],
                    "first_upload": {"maximum_delay_ms": budget / scale, "budget_ms": budget / scale},
                }
            else:
                assert "proof" not in row

    # The same signed summary shape is required independently by phase storage.
    step = PlanStep("readback", target, "client-check", "observe", "{}", "registered")
    actions = (PhaseAction(step.adapter_id, step.action, MigrationPhase.POSTCHECK),)
    phase = compile_migration_phase(program, MigrationPhase.POSTCHECK, plan_id="postcheck", created_by="planner",
                                   steps=(step,), action_registry=actions, valid_until=expiry)
    with pytest.raises(ContractError, match="current program and service contract"):
        pg_programs.require_evidence(phase, (evidence,))
    valid_artifact = observations.record(app, item.obligation_id,
        bind_program_observation(program, saved.digest, item.obligation_id, projection))
    pg_programs.require_evidence(phase, (replace(evidence, artifact_digest=valid_artifact),))

    overage = {"first_upload_overage": {"workload_profile_sha256": workload["sha256"],
        "completed_requests": 120, f"maximum_delay_{unit}": overrun, "late_requests": 9}, "report_sha256": "e" * 64}
    legacy = overage | {"first_upload_overage": {key: value for key, value in overage["first_upload_overage"].items()
                                                  if key != "late_requests"}}
    wrong_run = overage | {"first_upload_overage": overage["first_upload_overage"] | {"workload_profile_sha256": "a" * 64}}
    wrong_count = overage | {"first_upload_overage": overage["first_upload_overage"] | {"late_requests": 121}}
    public = {"completed_requests": 120, "maximum_delay_ms": overrun / scale, "budget_ms": budget / scale}
    with TestClient(create_app(plane, auth, operational_reads=reader)) as client:
        for index, (observed, summary) in enumerate(((overage, public | {"late_requests": 9}), (legacy, public),
                                                      (wrong_run, None), (wrong_count, None)), start=10):
            stamp = at + timedelta(microseconds=index)
            artifact = observations.record(app, item.obligation_id,
                bind_program_observation(program, saved.digest, item.obligation_id, observed))
            failed = replace(evidence, evidence_id=f"client-case-{index}", artifact_digest=artifact,
                             result=VerificationResult.FAIL, observed_at=stamp)
            if summary is not None:
                require_program_publication_summary(failed, contract.document["spec"], observed)
            else:
                with pytest.raises(ContractError, match="independently retained report digest"):
                    require_program_publication_summary(failed, contract.document["spec"], observed)
            signed.save_envelope(signer.sign(failed, issued_at=stamp))
            response = client.get(url, headers=issuer.token(tenant, "auditor"))
            report = response.json()["report"]
            row = next(row for group in report["areas"] for row in group["requirements"] if row["id"] == item.obligation_id)
            assert response.status_code == 200 and row["result"] == "fail" and not report["execution_authorized"]
            assert row["proof"].get("first_upload_overage") == summary
            assert "client_completion" not in row["proof"]


def test_native_readiness_verifies_one_run_and_its_completed_phases(service, now, adapter, monkeypatch):
    from test_migration_phase_runner import runner
    from sova.service import program_observation

    plane, tenant, app = (service[key] for key in ("plane", "tenant", "app"))
    contract = service["world"]["contract"]
    registered = plane.register(service["people"][Role.REGISTRAR], registry_codec.kind_of(contract),
                                registry_codec.subject_of(contract), registry_codec.encode(contract), expected_revision=0)
    source = ResourceScope(tenant, app, "cloud-a", "orders")
    target = replace(source, environment_id="onprem")
    revisions = RevisionSet(*("b" * 64,) * 4)
    expiry = now + timedelta(minutes=10)
    run = {"run_id": "trial-one", "cutover_operation_id": "cutover-one", "postcheck_operation_id": "postcheck-one"}
    base = six_area_program(source, target, revisions, issued_at=now - timedelta(seconds=1), valid_until=expiry, run=run)
    signer = Ed25519EvidenceSigner(Ed25519PrivateKey.generate(), issuer_id="run-verifier", key_id="test-key")
    client_obligation = VerificationObligation(
        "migration:client-receipts", target, Gate.POSTFLIGHT, CLIENT_COMPLETION_VERIFIER,
    )
    requirements = base.requirements + (ProgramRequirement(MigrationArea.MIGRATION, client_obligation,
                                                           "Independent client completion"),)
    obligations = tuple(req.obligation for req in requirements)
    verifiers = tuple(o.verifier_version for o in obligations)
    program = replace(base, requirements=requirements, service_contract_digest=registered.digest,
                      verifier_issuers=tuple(sorted(dict.fromkeys(verifiers, signer.issuer_id).items())))
    trust = VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex, (target,), verifiers,
                         now - timedelta(seconds=3), expiry)
    PostgresVerifierRegistry(service["connect"], tenant_id=tenant, application_id=app).publish(
        VerifierTrustChange(tenant, app, 1, trust, "requester", "approver", "one run attestor", now, expiry),
    )
    lifecycle = PostgresLifecycleRepository(service["connect"], tenant_id=tenant)
    programs = PostgresMigrationProgramRepository(lifecycle)
    operations = PostgresOperationRepository(lifecycle)
    issuer = Issuer()
    auth = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=issuer.jwks)
    registration_base = f"/v1/tenants/{tenant}/applications/{app}/migration-programs/"
    with TestClient(create_app(plane, auth)) as client:
        registrar = issuer.token(tenant, "registrar")
        registration = {"program": program.document}
        assert client.put(registration_base + program.fingerprint, headers=issuer.token(tenant, "attestor"),
                          json=registration).status_code == 403
        assert client.put(registration_base.replace(f"/{app}/", "/other-app/") + program.fingerprint,
                          headers=registrar, json=registration).status_code == 403
        wrong_contract = replace(program, service_contract_digest="f" * 64)
        assert client.put(registration_base + wrong_contract.fingerprint, headers=registrar,
                          json={"program": wrong_contract.document}).status_code == 422
        assert client.put(registration_base + "0" * 64, headers=registrar, json=registration).status_code == 422
        for _ in range(2):
            response = client.put(registration_base + program.fingerprint, headers=registrar, json=registration)
            assert response.status_code == 200, response.text
            assert response.json() == {"program_sha256": program.fingerprint, "service_contract_sha256": registered.digest,
                                       "run_sha256": program_run_digest(run), "execution_authorized": False}
    with lifecycle.transaction() as conn:
        assert conn.execute("""SELECT count(*) FROM sova_control.lifecycle_audit
            WHERE action='migration_program_created' AND record_id=%s""", (program.fingerprint,)).fetchone() == (1,)
    phases = {}
    for phase in (MigrationPhase.CUTOVER, MigrationPhase.POSTCHECK):
        step = PlanStep(str(phase), target, "test-ingress", "set_ingress", '{"blocked":true}', "readback")
        actions = (PhaseAction(step.adapter_id, step.action, phase),)
        binding = compile_migration_phase(program, phase, created_by="planner", plan_id=f"plan-{phase}",
                                          steps=(step,), action_registry=actions, valid_until=expiry)
        lifecycle.save_plan(binding.plan)
        programs.save_binding(binding, action_registry=actions, actor_id="program-publisher")
        approval_id = f"human-approval-{phase}"
        lifecycle.save_approval(app, binding.plan.plan_id, approval_id,
                                PlanApproval(binding.plan.fingerprint, "approver", binding.plan.purpose, expiry))
        operations.submit(OperationRequest(tenant, app, run[f"{phase}_operation_id"], binding.plan.plan_id,
                          binding.plan.fingerprint, approval_id, 1, "operator", f"once-{phase}"))
        phases[phase] = binding, actions
    observations = PostgresEvidenceObservations(service["connect"], tenant_id=tenant)
    signed = PostgresSignedEvidence(service["connect"], tenant_id=tenant)
    availability = contract.document["spec"]["availability"]
    summary = {
        "method": CLIENT_COMPLETION_METHOD, "latency_budget_ref": availability["latency_budget_ref"],
        "report_sha256": "e" * 64, "scheduled": 120, "first_attempt_accepted": 120, "client_confirmed": 120,
        "database_reconciled": 120, "maximum_completion_ms": 100, "write_admission_pause_ms": 20,
    }

    def publish(item, offset, reference, *, result=VerificationResult.PASS):
        stamp = now - timedelta(microseconds=10 - offset)
        details = summary if item == client_obligation else {
            "report_sha256": sha256(item.obligation_id.encode()).hexdigest(),
        }
        artifact = bind_program_observation(program, registered.digest, item.obligation_id, details, run=run)
        if reference is None:
            artifact.pop("run")
            artifact["artifact_type"] = "migration_program_observation_v1"
        elif reference != run:
            artifact["run"] = reference
        fingerprint = sha256(observation_text(artifact).encode()).hexdigest()
        proof = EvidenceRecord(f"{item.obligation_id}-{offset}", item.obligation_id, target, revisions,
                               item.verifier_version, stamp, expiry, result, "controlled-test", fingerprint)
        envelope = signer.sign(proof, issued_at=stamp)
        body = {"envelope": envelope.document, "artifact": artifact}
        response = client.post(publish_url, headers=publisher, json=body)
        if reference == run:
            assert response.status_code == 201, response.text
            assert response.json() == {"evidence_id": proof.evidence_id, "artifact_sha256": fingerprint,
                                       "program_sha256": program.fingerprint, "authorizes_execution": False}
        else:
            assert response.status_code == 422
            assert observations.get(app, fingerprint) is None
            # Exercise the fail-closed reader with a newer legacy producer on
            # the same channel, even though the native publisher rejects it.
            assert observations.record(app, item.obligation_id, artifact) == fingerprint
            signed.save_envelope(envelope)
        return proof

    spec = {"program_sha256": program.fingerprint, "contract_sha256": registered.digest,
            "issuers": dict.fromkeys(verifiers, signer.issuer_id), "run": run}
    reader = OperationalReadModels([{"tenant_id": tenant, "application_id": app, "health": None,
                                    "cost": None, "migration_program": spec}])
    url = f"/v1/tenants/{tenant}/applications/{app}/migration-readiness"
    publish_url = url.replace("migration-readiness", "migration-observations")
    headers = issuer.token(tenant, "auditor")
    publisher = issuer.token(tenant, "attestor")
    with TestClient(create_app(plane, auth, operational_reads=reader)) as client:
        def read():
            response = client.get(url, headers=headers)
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
            report = response.json()["report"]
            assert not report["execution_authorized"]
            return report["run_verification"]

        assert client.post(publish_url, headers=headers, json={}).status_code == 403
        evidence = tuple(publish(it, 1, run) for it in obligations)
        initial = evidence[0]
        stored = observations.get(app, initial.artifact_digest)["observation"]
        duplicate = {"envelope": signer.sign(initial, issued_at=initial.observed_at).document, "artifact": stored}
        assert client.post(publish_url, headers=publisher, json=duplicate).status_code == 201
        tampered = stored | {"observation": {"report_sha256": "f" * 64}}
        assert client.post(publish_url, headers=publisher, json=duplicate | {"artifact": tampered}).status_code == 422
        forged = duplicate["envelope"] | {"signature": "0" * 128}
        assert client.post(publish_url, headers=publisher, json=duplicate | {"envelope": forged}).status_code == 422
        changed_digest = sha256(observation_text(tampered).encode()).hexdigest()
        conflicting = signer.sign(replace(initial, artifact_digest=changed_digest), issued_at=initial.observed_at)
        assert client.post(publish_url, headers=publisher,
                           json={"envelope": conflicting.document, "artifact": tampered}).status_code == 409
        assert observations.get(app, changed_digest) is None
        extra = stored | {"observation": {"report_sha256": "f" * 64, "entry": "unexpected example data"}}
        extra_digest = sha256(observation_text(extra).encode()).hexdigest()
        extra_proof = signer.sign(replace(initial, evidence_id="unexpected-data", artifact_digest=extra_digest),
                                  issued_at=initial.observed_at)
        assert client.post(publish_url, headers=publisher,
                           json={"envelope": extra_proof.document, "artifact": extra}).status_code == 422
        assert observations.get(app, extra_digest) is None
        with lifecycle.transaction() as conn:
            assert conn.execute("""SELECT count(*) FROM sova_control.lifecycle_audit
                                   WHERE action='migration_observation_published'""").fetchone() == (25,)
        foreign_signer = Ed25519EvidenceSigner(Ed25519PrivateKey.generate(), issuer_id="other-verifier", key_id="test-key")
        other_trust = replace(trust, issuer_id=foreign_signer.issuer_id, public_key_hex=foreign_signer.public_key_hex)
        PostgresVerifierRegistry(service["connect"], tenant_id=tenant, application_id=app).publish(
            VerifierTrustChange(tenant, app, 1, other_trust, "requester", "approver", "another trusted verifier", now, expiry),
        )
        wrong_channel = replace(initial, evidence_id="foreign-channel")
        wrong_envelope = foreign_signer.sign(wrong_channel, issued_at=wrong_channel.observed_at)
        assert client.post(publish_url, headers=publisher,
                           json={"envelope": wrong_envelope.document, "artifact": stored}).status_code == 422
        signed.save_envelope(wrong_envelope)
        with pytest.raises(ContractError, match="another verifier channel"):
            programs.require_evidence(phases[MigrationPhase.CUTOVER][0], (wrong_channel, *evidence[1:]),
                                      operation_id=run["cutover_operation_id"])
        assert read()["reason"] == "cutover_unverified"
        other_run = publish(obligations[0], 2, run | {"run_id": "foreign-run"})
        assert read()["reason"] == "evidence_missing"
        publish(obligations[0], 3, run | {"postcheck_operation_id": "other-operation"})
        assert read()["reason"] == "evidence_missing"
        legacy = publish(obligations[0], 4, None)
        assert read()["reason"] == "evidence_missing"
        cutover_binding, _ = phases[MigrationPhase.CUTOVER]
        with pytest.raises(ContractError, match="superseded"):
            programs.require_evidence(cutover_binding, evidence, operation_id=run["cutover_operation_id"])
        with pytest.raises(ContractError, match="mixes different"):
            programs.require_evidence(cutover_binding, (legacy, *evidence[1:]),
                                      operation_id=run["cutover_operation_id"])
        with pytest.raises(ContractError, match="no phase evidence"):
            programs.require_evidence(cutover_binding, (), operation_id=run["cutover_operation_id"])
        with pytest.raises(ContractError, match="compiled migration run"):
            bind_program_observation(program, registered.digest, obligations[0].obligation_id,
                                     {"report_sha256": "f" * 64})
        latest = publish(obligations[0], 5, run)
        current = (latest, *evidence[1:])
        cutover_binding, _ = phases[MigrationPhase.CUTOVER]
        postcheck_binding, _ = phases[MigrationPhase.POSTCHECK]
        with pytest.raises(ContractError, match="different migration runs"):
            programs.require_evidence(cutover_binding, (other_run, *current[1:]),
                                      operation_id=run["cutover_operation_id"])
        with pytest.raises(ContractError, match="differs from the signed migration run"):
            programs.require_evidence(cutover_binding, current, operation_id="other-cutover")
        with pytest.raises(ContractError, match="no verified cutover"):
            programs.require_evidence(postcheck_binding, current, operation_id=run["postcheck_operation_id"])
        receipts = {}
        for phase in (MigrationPhase.CUTOVER, MigrationPhase.POSTCHECK):
            services = programs, operations, PostgresExecutionOwnership(lifecycle)
            binding, actions = phases[phase]
            with lifecycle.transaction() as conn:
                database_now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            def observed_now():
                # Preserve causal ordering across the two already registered
                # operations while using a fresh time for delayed readbacks.
                return max(database_now, datetime.now(UTC) - timedelta(seconds=1))

            engine = runner((programs, binding, actions, current), services, database_now, clock=observed_now,
                            governance_guard=lambda *_: observed_now() + timedelta(seconds=45))
            ended = engine.run(app, run[f"{phase}_operation_id"], owner_id="worker", evidence=current,
                               adapter_factory=lambda *_: type(adapter)())
            _, stored_phase = programs.get_phase_completion(operations, app, run[f"{phase}_operation_id"])
            assert stored_phase.run_digest == program_run_digest(run) and stored_phase.document["schema_version"] == 2
            receipts[str(phase)] = ended["completion_digest"]
            if phase == MigrationPhase.CUTOVER:
                assert read()["reason"] == "postcheck_unverified"
        assert read() == {
            "run_id": "trial-one", "reason": None, "status": "verified",
            "phase_receipts": receipts,
        }
        read_receipts = program_observation._run_verification
        receipt_reads = 0

        def read_with_new_evidence(*args, **kwargs):
            nonlocal receipt_reads
            result = read_receipts(*args, **kwargs)
            receipt_reads += 1
            if receipt_reads == 2:
                publish(obligations[0], 6, run, result=VerificationResult.FAIL)
            return result

        with monkeypatch.context() as race:
            race.setattr(program_observation, "_run_verification", read_with_new_evidence)
            response = client.get(url, headers=headers)
            assert response.status_code == 200 and response.json()["status"] == "unavailable"
        assert receipt_reads == 2 and read()["reason"] == "evidence_missing"
        PostgresSecurityHolds(service["connect"], tenant_id=tenant).open_hold(
            SecurityHold("held", target, "security", "Controlled hold after postcheck", now),
        )
        assert read()["reason"] == "active_security_hold"
