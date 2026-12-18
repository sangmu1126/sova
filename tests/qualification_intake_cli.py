"""Exercise the receipt commands with independent database logins."""

from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from oidc_fixture import AUDIENCE, ISSUER, Issuer
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest
from qualification_runtime import private_file
from sova.adapters.postgres_effects import read_handoff_write_timeline
from sova.domain.contracts import ContractError
from sova.qualification.__main__ import main
from sova.service.api import create_app
from sova.service.auth import BearerAuthenticator


def _identity(admin, role):
    filename, oid, cluster = admin.execute("""SELECT datname,oid,system_identifier::text FROM pg_database
        CROSS JOIN pg_control_system() WHERE datname=current_database()""").fetchone()
    return {"database_name": filename, "database_oid": oid, "system_identifier": cluster, "reader_role": role}


def prepare_receipt_registration(tmp_path, request, postgres_database, business, handoff, observer_role):
    folder = tmp_path / "receipt-cli"
    folder.mkdir(mode=0o700)
    dsn = postgres_database[0]
    destination = business["names"]["tgt"]
    reader = "receipt_" + uuid4().hex
    login = sql.Identifier(reader)
    password = uuid4().hex
    program, _, reference = handoff["program_gate"]
    with psycopg.connect(dsn) as admin:
        who = sql.Identifier(observer_role)
        admin.execute(sql.SQL("GRANT SELECT ON sova_control.program_handoff_bindings,sova_control.plans TO {}").format(who))
        admin.execute(sql.SQL("GRANT EXECUTE ON FUNCTION pg_control_system() TO {}").format(who))
        control = _identity(admin, observer_role)

    with business["connect"](destination) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(login, sql.Literal(password)))
        admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(destination), login))
        admin.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(login))
        admin.execute(sql.SQL("GRANT EXECUTE ON FUNCTION pg_control_system() TO {}").format(login))
        admin.execute(sql.SQL("GRANT SELECT ON orders,work_items,idempotency_results TO {}").format(login))
        target = _identity(admin, reader)

    def cleanup():
        with business["connect"](destination) as admin:
            admin.execute(sql.SQL("DROP OWNED BY {}").format(login))
            admin.execute(sql.SQL("DROP ROLE {}").format(login))

    request.addfinalizer(cleanup)
    raw_registration = json.dumps({"reference": reference.document, "control": control, "destination": target})
    program_path = private_file(folder / "program.json", json.dumps(program.document))
    binding = private_file(folder / "run.json", json.dumps(reference.document))
    contract = private_file(folder / "contract.json", handoff["world"]["contract"].canonical)
    registration = private_file(folder / "registration.json", raw_registration)
    parameters = conninfo_to_dict(business["admin_dsns"][destination])
    transport = {key: parameters[key] for key in (
        "host", "hostaddr", "port", "sslmode", "sslrootcert", "sslcert", "sslkey", "connect_timeout",
    ) if key in parameters}
    target_dsn = private_file(folder / "target.dsn", make_conninfo(dbname=destination, user=reader,
                                                                 password=password, **transport))
    arguments = ["--program", str(program_path), "--contract", str(contract), "--run-binding", str(binding),
                 "--read-registration", str(registration), "--read-registration-sha256", sha256(raw_registration.encode()).hexdigest(),
                 "--control-dsn-file", str(tmp_path / observer_role)]
    return folder, arguments, str(target_dsn), login


def capture_receipt_program(tmp_path, request, capsys, postgres_database, business, handoff, observer_role):
    folder, arguments, target_dsn, login = prepare_receipt_registration(
        tmp_path, request, postgres_database, business, handoff, observer_role)
    witness = folder / "fenced.json"
    assert main(["capture-fenced-intake", *arguments, "--output", str(witness)]) == 0
    fingerprint = json.loads(capsys.readouterr().out)["fenced_witness_sha256"]
    return folder, arguments, str(target_dsn), witness, fingerprint, login


def sign_and_publish_receipt_program(prepared, capsys, business, handoff, journal, model):
    folder, arguments, target_dsn, witness, fingerprint, login = prepared
    _, signer, _ = handoff["program_gate"]
    snapshot, output, raw = (folder / filename for filename in ("journal.json", "signed.json", "report.json"))
    assert main(["snapshot-intake-journals", "--journal", str(journal.path), "--output", str(snapshot)]) == 0
    journal_pin = json.loads(capsys.readouterr().out)["journal_sha256"]
    key = private_file(folder / "key", handoff["program_signing_key"].private_bytes_raw().hex())
    command = ["sign-client-completion", *arguments, "--destination-dsn-file", target_dsn,
               "--journal-snapshot", str(snapshot), "--journal-sha256", journal_pin, "--fenced-witness", str(witness),
               "--fenced-witness-sha256", fingerprint, "--key-file", str(key), "--issuer", signer.issuer_id,
               "--key-id", signer.key_id, "--report-output", str(raw), "--output", str(output)]
    destination = business["names"]["tgt"]

    def with_options(**replacements):
        candidate = command.copy()
        for option, value in replacements.items():
            candidate[candidate.index("--" + option.replace("_", "-")) + 1] = value
        return candidate

    def refused(*, reason=None, **replacements):
        assert main(with_options(**replacements)) == 2
        assert not output.exists() and not raw.exists()
        warning = capsys.readouterr().err
        assert "unavailable" in warning
        if reason is not None:
            assert warning.strip() == f"Qualification measurement input is invalid or unavailable [{reason}]"

    try:
        refused(reason="receipt_signing_rejected", issuer="unregistered-receipt-issuer")
        refused(report_output=str(output))
        conflicting_report = private_file(folder / "conflicting-report.json", "{}")
        refused(report_output=str(conflicting_report))
        assert conflicting_report.read_bytes() == b"{}"
        refused(journal_sha256="0" * 64)
        enrollment = json.loads(Path(arguments[arguments.index("--read-registration") + 1]).read_text())
        enrollment["destination"]["database_oid"] += 1
        wrong_database = json.dumps(enrollment)
        wrong_registration = private_file(folder / "wrong-registration.json", wrong_database)
        refused(read_registration=str(wrong_registration),
                read_registration_sha256=sha256(wrong_database.encode()).hexdigest())

        changed = json.loads(witness.read_text())
        changed["admissions"][0]["amount"] = "99.00"
        changed_witness = json.dumps(changed)
        wrong_witness = private_file(folder / "wrong-witness.json", changed_witness)
        refused(reason="fenced_witness_changed", fenced_witness=str(wrong_witness),
                fenced_witness_sha256=sha256(changed_witness.encode()).hexdigest())
        with business["connect"](destination) as admin:
            admin.execute(sql.SQL("GRANT UPDATE(amount) ON orders TO {}").format(login))
        try:
            refused()
        finally:
            with business["connect"](destination) as admin:
                admin.execute(sql.SQL("REVOKE UPDATE(amount) ON orders FROM {}").format(login))

        writer_role = "receipt_writer_" + uuid4().hex
        writer = sql.Identifier(writer_role)
        with business["connect"](destination) as admin:
            admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(writer))
            admin.execute(sql.SQL("GRANT UPDATE(amount) ON orders TO {}").format(writer))
            admin.execute(sql.SQL("GRANT {} TO {}").format(writer, login))
        try:
            with psycopg.connect(Path(target_dsn).read_text()) as receipt_reader:
                assert receipt_reader.execute(
                    "SELECT pg_has_role(current_user,%s,'MEMBER'),"
                    "has_column_privilege('orders','amount','UPDATE')", (writer_role,)
                ).fetchone() == (True, False)
            refused()
        finally:
            with business["connect"](destination) as admin:
                admin.execute(sql.SQL("DROP OWNED BY {}").format(writer))
                admin.execute(sql.SQL("DROP ROLE {}").format(writer))

        fenced_order = json.loads(witness.read_text())["admissions"][0]
        identity = fenced_order["customer"], fenced_order["idempotency_key"]
        mismatch_report, mismatch_output = folder / "mismatch-report.json", folder / "signed-mismatch.json"
        with business["connect"](destination) as admin:
            changed_order = admin.execute("""UPDATE orders SET amount=amount+1
                WHERE customer=%s AND idempotency_key=%s""", identity)
            assert changed_order.rowcount == 1
        try:
            assert main(with_options(report_output=str(mismatch_report), output=str(mismatch_output))) == 3
            mismatch = json.loads(capsys.readouterr().out)
            assert mismatch["verification_result"] == "fail" and mismatch["authorizes_execution"] is False
            retained_failure = mismatch_report.read_bytes()
            failure = json.loads(mismatch_output.read_bytes())
            assert failure["artifact"]["observation"] == {"report_sha256": sha256(retained_failure).hexdigest()}
            changed_row, = (row for row in json.loads(retained_failure)["database_readback"]["orders"]
                            if (row["customer"], row["idempotency_key"]) == identity)
            assert changed_row["amount"] != fenced_order["amount"]
        finally:
            with business["connect"](destination) as admin:
                restored = admin.execute("""UPDATE orders SET amount=%s
                    WHERE customer=%s AND idempotency_key=%s""", (fenced_order["amount"], *identity))
                assert restored.rowcount == 1

        assert main(command) == 0
        result = json.loads(capsys.readouterr().out)
        retained = raw.read_bytes()
        retry = folder / "retried-signature.json"
        assert main(with_options(output=str(retry))) == 0
        retried = json.loads(capsys.readouterr().out)
        assert retried["report_sha256"] == result["report_sha256"] and raw.read_bytes() == retained
        assert json.loads(retry.read_bytes())["artifact"] == json.loads(output.read_bytes())["artifact"]
    finally:
        key.unlink()
    assert result["verification_result"] == "pass" and result["authorizes_execution"] is False
    assert sha256(raw.read_bytes()).hexdigest() == result["report_sha256"]
    measured = json.loads(raw.read_bytes())
    timeline = measured["write_timeline"]
    assert timeline["state"] == "observed" and timeline["clock"] == "control_database", timeline
    phases = [step["action"] for step in timeline["steps"]]
    assert phases == ["pause_admission", "fence_source_writes", "copy_content",
                      "verify_final_state", "activate_target", "commit_route"]
    assert timeline["steps"][0]["dispatched_at"] == measured["admission_window"]["pause_dispatched_at"]
    assert timeline["steps"][-1]["confirmed_at"] == measured["admission_window"]["route_confirmed_at"]
    pause, route = (datetime.fromisoformat(measured["admission_window"][name])
                    for name in ("pause_dispatched_at", "route_confirmed_at"))
    control_file = Path(arguments[arguments.index("--control-dsn-file") + 1])
    with psycopg.connect(control_file.read_text()) as reader:
        reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        reader.execute("SELECT set_config('sova.tenant_id',%s,true)", (handoff["tenant"],))
        with pytest.raises(ContractError, match="differs from the durable pause and route bounds"):
            read_handoff_write_timeline(reader, handoff["plan"], (pause - timedelta(milliseconds=1), route))
    candidate = json.loads(output.read_bytes())
    issuer = Issuer()
    authenticate = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=issuer.jwks)
    path = f"/v1/tenants/{handoff['tenant']}/applications/{handoff['app']}/migration-observations"
    with TestClient(create_app(handoff["plane"], authenticate, operational_reads=model)) as api:
        blocked = api.post(path, headers=issuer.token(handoff["tenant"], "attestor"), json=failure)
        assert blocked.status_code == 201 and blocked.json()["evidence_id"] == mismatch["evidence_id"]
        auditor = issuer.token(handoff["tenant"], "auditor")
        readiness = api.get(path.replace("migration-observations", "migration-readiness"), headers=auditor)
        assert readiness.status_code == 200
        report = readiness.json()["report"]
        row, = (row for area in report["areas"] for row in area["requirements"]
                if row["id"] == failure["artifact"]["obligation_id"])
        assert row["result"] == "fail" and report["run_verification"]["status"] != "verified"
        assert report["execution_authorized"] is False
        response = api.post(path, headers=issuer.token(handoff["tenant"], "attestor"), json=candidate)
    assert response.status_code == 201, response.text
    assert response.json()["evidence_id"] == result["evidence_id"]
    if directory := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS"):
        observed = candidate["artifact"]["observation"]
        private_file(Path(directory) / "registered-client-mismatch.json", json.dumps({
            "verification_result": row["result"], "publication_status": blocked.status_code,
            "matches_private_report_digest": True, "run_verified": report["run_verification"]["status"] == "verified",
            "authorizes_execution": report["execution_authorized"],
            "restored_receipts": observed["database_reconciled"],
        }, sort_keys=True))
        private_file(Path(directory) / "registered-client-command.json", json.dumps({
            "registered_database_and_run": True, "http_status": response.status_code,
            "receipts": observed["database_reconciled"], "fenced_receipts": observed["fenced_intake"]["confirmed"],
            "wrong_database_denied": True, "wrong_journal_hash_denied": True, "different_fenced_intake_denied": True,
            "destination_write_grant_denied": True, "authorizes_execution": response.json()["authorizes_execution"],
        }, sort_keys=True))
    return candidate
