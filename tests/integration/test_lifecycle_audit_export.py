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
from sova.interfaces.lifecycle_audit import capture_snapshot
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
