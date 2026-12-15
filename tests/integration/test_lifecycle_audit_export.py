"""Capture, seal and compare actual committed lifecycle audit records."""

from datetime import timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest

from sova.adapters.postgres_plans import PostgresLifecycleRepository
from sova.domain.contracts import ContractError, utc
from sova.interfaces.cli import main as cli
from sova.interfaces.lifecycle_audit import capture_snapshot, compare_archives
from sova.service.schema import grant_lifecycle_audit_export


pytestmark = [pytest.mark.postgres, pytest.mark.postgres_tls]


@pytest.fixture
def audit_export(postgres_database):
    dsn, runtime = postgres_database
    tenant = "export-" + uuid4().hex
    app, role = "orders", "audit_reader_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(sql.Identifier(role)))
        now, = admin.execute("SELECT clock_timestamp()").fetchone()
        grant_lifecycle_audit_export(admin, role, tenant_id=tenant, application_id=app, expires_at=now + timedelta(minutes=5))

    def connect():
        return psycopg.connect(dsn, user=role)

    repo = PostgresLifecycleRepository(lambda: psycopg.connect(dsn, user=runtime), tenant_id=tenant)
    with repo.transaction() as conn:
        repo.audit(conn, tenant, app, "pre-approval-record", "registered_plan", "restricted-operator-one", 1)
        repo.audit(conn, tenant, app, "approval-record", "approved_plan", "restricted-operator-two", 1)
        repo.audit(conn, tenant, "other-app", "foreign-record", "registered_plan", "foreign-operator", 1)
    with connect() as conn:
        end, = conn.execute("SELECT clock_timestamp()").fetchone()
    scope = {"tenant_id": tenant, "application_id": app, "stream_id": "owned-control-archive",
             "window_start": utc(now - timedelta(seconds=1)).isoformat(), "window_end": utc(end).isoformat()}
    return dsn, role, connect, scope


def test_lifecycle_audit_archive_login_is_read_only_scoped_and_expiring(audit_export):
    dsn, role, connect, scope = audit_export
    result = capture_snapshot(connect, scope, max_rows=2)
    assert [event["record_id"] for event in result["events"]] == ["pre-approval-record", "approval-record"]
    with pytest.raises(ContractError, match="row bound"):
        capture_snapshot(connect, scope, max_rows=1)
    for extended in (scope | {"application_id": "other-app"}, scope | {"tenant_id": "another-tenant"}):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            capture_snapshot(connect, extended, max_rows=2)
    for query in ("SELECT * FROM sova_control.lifecycle_audit", "SELECT * FROM sova_audit_export.bindings",
                  "DELETE FROM sova_control.lifecycle_audit"):
        with connect() as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(query)
    with psycopg.connect(dsn, autocommit=True) as admin:
        assert admin.execute("DELETE FROM sova_audit_export.bindings WHERE role_id = (SELECT oid FROM pg_roles WHERE rolname=%s)",
                             (role,)).rowcount == 1
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        capture_snapshot(connect, scope, max_rows=2)


def test_encrypted_audit_snapshot_detects_a_recovered_row_change(audit_export, tmp_path, capsys):
    from psycopg.conninfo import make_conninfo

    if not os.environ.get("SOVA_TEST_AUDIT_AGE"):
        pytest.skip("The pinned independent audit encryption toolchain was not selected")
    age = Path(os.environ["SOVA_TEST_AUDIT_AGE"])
    age_pin = os.environ["SOVA_TEST_AUDIT_AGE_SHA256"]
    keygen = age.with_name("age-keygen")
    assert sha256(keygen.read_bytes()).hexdigest() == os.environ["SOVA_TEST_AUDIT_AGE_KEYGEN_SHA256"]
    dsn, role, _, scope = audit_export
    destination = tmp_path / "private-artifacts"
    destination.mkdir(mode=0o700)
    identity = destination / "restore-key"
    subprocess.run([str(keygen), "-o", str(identity)], capture_output=True, check=True, timeout=5)
    public = subprocess.run([str(keygen), "-y", str(identity)], capture_output=True, check=True, timeout=5).stdout

    def private(name, data):
        file = destination / name
        file.touch(mode=0o600, exist_ok=False)
        file.write_bytes(data)
        return file, sha256(data).hexdigest()

    recipients, recipient_hash = private("recipients", public)
    connection, _ = private("control-database.dsn", make_conninfo(dsn, user=role).encode())
    config, registration_hash = private("registration.json", json.dumps(scope | {
        "max_rows": 4, "recipient_file_sha256": recipient_hash,
    }).encode())

    def seal(name):
        cipher = destination / f"{name}.age"
        assert cli(["seal-lifecycle-audit", "--registration", str(config), "--registration-sha256", registration_hash,
                    "--dsn-file", str(connection), "--recipient-file", str(recipients), "--age", str(age),
                    "--age-sha256", age_pin, "--output", str(cipher)]) == 0
        exposed = capsys.readouterr().out
        summary = json.loads(exposed)
        assert summary["provider_coverage"] == "UNKNOWN" and summary["authorizes_execution"] is False
        assert "restricted-operator-" not in exposed and b"restricted-operator-" not in cipher.read_bytes()
        assert sha256(cipher.read_bytes()).hexdigest() == summary["sealed_sha256"]
        assert cipher.stat().st_mode & 0o777 == 0o600
        clear = subprocess.run([str(age), "--decrypt", "--identity", str(identity), str(cipher)],
                               capture_output=True, check=True, timeout=5).stdout
        file, pin = private(f"{name}.private.json", clear)
        assert pin == summary["snapshot_sha256"]
        return file, pin

    before, first = seal("before")
    same, second = seal("same")
    copied, copied_pin = private("copied-snapshot.json", before.read_bytes())
    with pytest.raises(ContractError, match="separately captured"):
        compare_archives(before, first, copied, copied_pin)
    reformatted, reformatted_pin = private("reformatted-snapshot.json", before.read_bytes() + b"\n")
    with pytest.raises(ContractError, match="separately captured"):
        compare_archives(before, first, reformatted, reformatted_pin)

    def compare(path, expected, result):
        assert cli(["compare-lifecycle-audit", "--baseline", str(before), "--baseline-sha256", first,
                    "--candidate", str(path), "--candidate-sha256", expected]) == result
        return json.loads(capsys.readouterr().out)

    assert compare(same, second, 0)["matched_records"] == 2
    with psycopg.connect(dsn, autocommit=True) as admin:
        changed = admin.execute("UPDATE sova_control.lifecycle_audit SET actor_id='different-fixture-operator' "
                                "WHERE tenant_id=%s AND application_id=%s AND record_id='approval-record'",
                                (scope["tenant_id"], scope["application_id"]))
        assert changed.rowcount == 1
    altered, third = seal("altered")
    actual = compare(altered, third, 3)
    assert actual["state"] == "changed" and actual["changed_records"] == 1 and actual["missing_records"] == 0


def test_destination_audit_continuity_uses_the_current_run_and_nonempty_pinned_snapshot(
        audit_export, postgres_database, tmp_path, capsys):
    from dataclasses import asdict, replace
    from datetime import UTC, datetime

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from fastapi.testclient import TestClient
    from oidc_fixture import AUDIENCE, ISSUER, Issuer
    from qualification_private_files import private_file

    from sova.adapters.ed25519_evidence import Ed25519EvidenceSigner
    from sova.adapters.postgres_migration_programs import PostgresMigrationProgramRepository
    from sova.adapters.postgres_verifier_registry import PostgresVerifierRegistry
    from sova.adapters.registration.registry_codec import encode
    from sova.application.service_contracts import example_service_contract
    from sova.domain import audit_continuity
    from sova.domain.contracts import ResourceScope
    from sova.domain.evidence import Gate, RevisionSet, VerificationObligation
    from sova.domain.migration_program import MigrationArea, ProgramRequirement, six_area_program
    from sova.domain.service_contracts import ServiceContract
    from sova.domain.signed_evidence import VerifierTrust
    from sova.domain.verifier_registry import VerifierTrustChange
    from sova.qualification.__main__ import main as qualification
    from sova.service.api import create_app
    from sova.service.auth import BearerAuthenticator
    from sova.service.control_plane import ControlPlane, Principal, Role, Settings
    from sova.service.operational_reads import OperationalReadModels

    dsn, _, reader, scope = audit_export
    _, runtime = postgres_database
    tenant, app = scope["tenant_id"], scope["application_id"]
    source = ResourceScope(tenant, app, "source", "active-audit")
    target = ResourceScope(tenant, app, "target", "destination-audit")
    baseline = json.dumps(capture_snapshot(reader, scope, max_rows=4))
    issued = datetime.now(UTC)
    expiry = issued + timedelta(minutes=2)
    content = example_service_contract().document
    content["metadata"].update(tenant_id=tenant, id=app)
    content["spec"]["security"]["program_gate_required"] = True
    content["spec"]["operations"][audit_continuity.POLICY_FIELD] = {
        "baseline_sha256": sha256(baseline.encode()).hexdigest(), "stream_id": scope["stream_id"],
        "minimum_records": 2, "maximum_age_seconds": 90,
    }
    contract = ServiceContract.from_document(content)

    def connect():
        return psycopg.connect(dsn, user=runtime)

    clock = lambda: datetime.now(UTC)  # noqa: E731
    plane = ControlPlane(connect, clock=clock, settings=Settings("registration", "audit-worker", "worker", lambda _: None))
    plane.register(Principal("registrar", tenant, frozenset({Role.REGISTRAR})), "service_contract", app,
                   encode(contract), expected_revision=0)
    run = {"run_id": "audit-test-run", "cutover_operation_id": "audit-cutover", "postcheck_operation_id": "audit-watch"}
    base = six_area_program(source, target, RevisionSet(*("a" * 64,) * 4), issued_at=issued, valid_until=expiry, run=run)
    requirement = ProgramRequirement(MigrationArea.DESTINATION,
        VerificationObligation(audit_continuity.OBLIGATION, target, Gate.PROTECTION, audit_continuity.VERIFIER),
        "Compare retained and destination audit rows")
    key = Ed25519PrivateKey.generate()
    signer = Ed25519EvidenceSigner(key, issuer_id="audit-verifier", key_id="scoped-audit-key")
    issuers = {item.obligation.verifier_version: "other-verifier" for item in base.requirements}
    issuers[audit_continuity.VERIFIER] = signer.issuer_id
    options = {"verifier_issuers": tuple(sorted(issuers.items())), "service_contract_digest": contract.fingerprint}
    programs = PostgresMigrationProgramRepository(PostgresLifecycleRepository(connect, tenant_id=tenant))
    with pytest.raises(ContractError, match="own pinned destination verification channel"):
        programs.save_program(replace(base, verifier_issuers=tuple(sorted(
            (key, value) for key, value in issuers.items() if key != audit_continuity.VERIFIER)),
            service_contract_digest=contract.fingerprint), actor_id="audit-registrar")
    program = replace(base, requirements=base.requirements + (requirement,), **options)
    programs.save_program(program, actor_id="audit-registrar")
    PostgresVerifierRegistry(connect, tenant_id=tenant, application_id=app).publish(VerifierTrustChange(
        tenant, app, 1, VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex, (target,),
            (audit_continuity.VERIFIER,), issued, expiry), "audit-requester", "audit-approver",
        "Register scoped audit verifier", issued, expiry))

    def file(name, value):
        return private_file(tmp_path / name, value)

    binding = {"program_sha256": program.fingerprint, "run": run}
    after = capture_snapshot(reader, scope, max_rows=4)
    candidate = binding | {"version": 1, "contract_sha256": contract.fingerprint, "target": asdict(target), "snapshot": after}
    signed_file = tmp_path / "signed-audit"
    command = ["sign-audit-continuity", "--program", str(file("program", json.dumps(program.document))),
        "--contract", str(file("contract", contract.canonical)), "--run-binding", str(file("run", json.dumps(binding))),
        "--audit-baseline", str(file("baseline", baseline)), "--issuer", signer.issuer_id, "--key-id", signer.key_id,
        "--key-file", str(file("key", key.private_bytes_raw().hex())), "--output", str(signed_file), "--audit-candidate"]

    def sign(name, value, code):
        path = file(name, json.dumps(value))
        assert qualification(command + [str(path), "--audit-candidate-sha256", sha256(path.read_bytes()).hexdigest()]) == code
        return capsys.readouterr().out

    assert sign("old", candidate | {"snapshot": json.loads(baseline)}, 2) == ""
    assert sign("foreign-run", candidate | {"run": run | {"run_id": "other"}}, 2) == ""
    truncated = after | {"events": after["events"][:1]}
    assert sign("missing-row", candidate | {"snapshot": truncated}, 2) == ""
    assert not signed_file.exists()
    assert json.loads(sign("target", candidate, 0))["signed"]
    signed = json.loads(signed_file.read_text())
    assert "restricted-operator" not in signed_file.read_text()
    entries = OperationalReadModels([{"tenant_id": tenant, "application_id": app, "health": None, "cost": None,
        "migration_program": binding | {"contract_sha256": contract.fingerprint, "issuers": issuers}}])
    oidc = Issuer()
    auth = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=oidc.jwks)
    root = f"/v1/tenants/{tenant}/applications/{app}"
    with TestClient(create_app(plane, auth, operational_reads=entries)) as api:
        audit = oidc.token(tenant, "auditor")
        publish = root + "/migration-observations"
        assert api.post(publish, json=signed, headers=audit).status_code == 403
        response = api.post(publish, json=signed, headers=oidc.token(tenant, "attestor"))
        assert response.status_code == 201 and response.json()["authorizes_execution"] is False
        result = api.get(root + "/migration-readiness", headers=audit)
        assert result.status_code == 200 and "restricted-operator" not in result.text
        row = next(row for area in result.json()["report"]["areas"] for row in area["requirements"]
                   if row["id"] == audit_continuity.OBLIGATION)
        assert row["result"] == "pass"
        assert row["proof"]["audit_continuity"] == {"matched_records": 2, "new_records": 0, "provider_coverage": "UNKNOWN"}
