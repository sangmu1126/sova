"""Exercise the actual retained restore condition of an admitted PostgreSQL handoff."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import ssl
from tempfile import TemporaryDirectory
from uuid import uuid4

from contract_world import profiles
from fastapi.testclient import TestClient
import httpx
from oidc_fixture import AUDIENCE, ISSUER, Issuer
import pytest
from qualification_native_pitr import retained_report, run_owned
from qualification_orders import application, serve
from qualification_postgres import certificates
from qualification_private_files import private_file
from qualification_retained_pitr import archive_profile
from test_order_intake import independent_business
from test_service_worker import admitted, publish_program_proofs, worker

from sova.adapters.postgres_plans import PostgresLifecycleRepository
from sova.application.handoff_coordinator import ProtectionBlocked
from sova.application.service_contracts import example_service_contract
from sova.domain import retained_restore
from sova.domain.evidence import Gate
from sova.qualification.__main__ import main as qualify
from sova.service.api import create_app
from sova.service.auth import BearerAuthenticator
from sova.service.control_plane import Role

pytestmark = [pytest.mark.postgres, pytest.mark.postgres_tls]


def signed_restore(directory, h, actual, archive_sha256, capsys):
    program, _, reference = h["program_gate"]
    contract = h["world"]["contract"]
    signer, key = h["restore_verifier"]
    binding = {"program_sha256": program.fingerprint, "run": reference.run}
    report = retained_report(actual, binding | {"contract_sha256": contract.fingerprint,
        "environment_id": program.target_scope.environment_id, "archive_profile_sha256": archive_sha256})
    raw = json.dumps(report, sort_keys=True)
    files = {
        "program": json.dumps(program.document), "contract": contract.canonical, "run-binding": json.dumps(binding),
        "restore-report": raw, "key-file": key.private_bytes_raw().hex(),
    }
    inputs = [arg for name, value in files.items() for arg in ("--" + name,
              str(private_file(directory / (name + ".private"), value)))]
    output = directory / "signed-restore.json"
    try:
        assert qualify(["sign-retained-restore-observation", *inputs,
                        "--restore-report-sha256", sha256(raw.encode()).hexdigest(),
                        "--key-id", signer.key_id, "--issuer", signer.issuer_id, "--output", str(output)]) == 0
    finally:
        (directory / "key-file.private").unlink()
    assert json.loads(capsys.readouterr().out)["authorizes_execution"] is False
    return json.loads(output.read_text()), sha256(raw.encode()).hexdigest()


def plan_restore_drill(directory):
    tenant = "restore-" + uuid4().hex
    app = example_service_contract().service_id
    source, _ = profiles()
    archive_scope = {"tenant_id": tenant, "application_id": app, "environment_id": source.profile_id}
    bucket = "sova-pitr-" + uuid4().hex[:20]
    pinned_archive = archive_profile(archive_scope, bucket, directory)
    policy = {"archive_profile_sha256": pinned_archive, "maximum_recovery_ms": 60_000,
              "maximum_recovery_point_gap_ms": 1000, "minimum_retention_seconds": 3600}
    return archive_scope, bucket, policy


def restore_and_publish(directory, h, reader, archive_scope, bucket, policy, capsys):
    tools = json.loads(os.environ["SOVA_TEST_RETAINED_HANDOFF_TOOLS"])
    pg = Path(tools["pg"])
    archive_tools = tuple(Path(tools[key]) for key in ("age", "age-keygen"))
    outputs = directory / "actual-recovery"
    outputs.mkdir(mode=0o700)
    process_env = {name: os.environ[name] for name in ("HOME", "PATH", "PYTHONPATH") if name in os.environ}
    process_env.update(LC_ALL="C", TZ="UTC", PYTHONDONTWRITEBYTECODE="1")
    with TemporaryDirectory(prefix="sova-enrolled-rehearsal-") as owned:
        rehearsal = run_owned(Path(owned), outputs, pg, process_env, archive_tools,
                              archive_bucket=bucket, archive_scope=archive_scope)
    assert not Path(owned).exists()
    pinned_archive = policy["archive_profile_sha256"]
    assert rehearsal["retained_backup"]["archive_profile_sha256"] == pinned_archive
    capsys.readouterr()
    signed, report_hash = signed_restore(directory, h, rehearsal, pinned_archive, capsys)

    tenant, app = h["tenant"], h["app"]
    issuer = Issuer()
    auth = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=issuer.jwks)
    base = f"/v1/tenants/{tenant}/applications/{app}"
    with TestClient(create_app(h["plane"], auth, operational_reads=reader)) as api:
        assert api.post(base + "/migration-observations", headers=issuer.token(tenant, "auditor"), json=signed).status_code == 403
        response = api.post(base + "/migration-observations", headers=issuer.token(tenant, "attestor"), json=signed)
        assert response.status_code == 201, response.text
        assert response.json()["authorizes_execution"] is False
        readiness = api.get(base + "/migration-readiness", headers=issuer.token(tenant, "auditor"))
        restore, = [row for area in readiness.json()["report"]["areas"] for row in area["requirements"]
                    if row["id"] == retained_restore.OBLIGATION]
        assert restore["result"] == "pass" and restore["proof"]["retained_restore"]["recovered_rows"] == 2
    return signed, {
        "archive_profile_sha256": pinned_archive, "retained_restore_report_sha256": report_hash,
        "restored_rehearsal_rows": rehearsal["recovered_rows"],
        "excluded_rehearsal_rows": rehearsal["source_rows"] - rehearsal["recovered_rows"],
        "rehearsal_database_removed": not Path(owned).exists(), "isolated_rehearsal_data": True,
    }


def test_retained_restore_is_required_by_the_actual_handoff(postgres_database, now, tmp_path, capsys):
    if not os.environ.get("SOVA_TEST_RETAINED_HANDOFF_TOOLS"):
        pytest.skip("Explicit owned HTTPS store and pinned recovery tools required")
    business = independent_business(postgres_database[0])
    names = business["names"]
    archive_scope, bucket, policy = plan_restore_drill(tmp_path)
    tenant, app = archive_scope["tenant_id"], archive_scope["application_id"]
    h = admitted(postgres_database, now, business, witness_dir=tmp_path, program_gate=True, tenant_id=tenant,
                 restore_policy=policy, valid_for=timedelta(minutes=6))
    program, _, reference = h["program_gate"]
    assert (program.source_scope.tenant_id, program.source_scope.application_id) == (tenant, app)
    run_worker = worker(h, "retained-restore-worker")

    def drive():
        return run_worker.drive(tenant, app, h["unit"])

    def writer_enabled(database):
        with business["connect"](database) as conn:
            return conn.execute("SELECT has_table_privilege(%s, 'public.orders', 'INSERT')",
                                (business["app"],)).fetchone()[0]

    reader = publish_program_proofs(h, include=lambda ob: ob.due_gate <= Gate.PREFLIGHT
                                    and ob.obligation_id != retained_restore.OBLIGATION)
    with pytest.raises(ProtectionBlocked, match="observations are incomplete"):
        drive()
    assert h["route"].get() == names["src"] and writer_enabled(names["src"]) and not writer_enabled(names["tgt"])
    auditor = h["people"][Role.AUDITOR]
    assert h["plane"].plan_detail(auditor, app, h["plan"].plan_id)["recorded_gate_checks"] == []

    signed, restore_proof = restore_and_publish(tmp_path, h, reader, archive_scope, bucket, policy, capsys)

    tls = tmp_path / "orders-health"
    tls.mkdir(mode=0o700)
    certificates(tls)
    token = uuid4().hex
    scope = {"tenant_id": tenant, "run_id": reference.run_id}
    headers = {"authorization": "Bearer " + token, "x-qualification-tenant": tenant, "x-qualification-run": reference.run_id}
    sides = {names["src"]: "source", names["tgt"]: "target"}
    order = {"customer": "customer-1", "idempotency_key": "key-1"}
    with serve(application(business, h["route"], scope, token, database_sides=sides),
               certificate=tls / "server/server.pem", key=tls / "server/server-key.pem") as origin, httpx.Client(
                   verify=ssl.create_default_context(cafile=str(tls / "ca.pem")), trust_env=False, timeout=5) as client:
        before = client.get(origin + "/orders", headers=headers, params=order)
        assert before.status_code == 200 and before.headers["x-sova-side"] == "source"
        with pytest.raises(ProtectionBlocked, match="predates its required handoff step"):
            drive()
        assert not writer_enabled(names["src"]) and not writer_enabled(names["tgt"])
        publish_program_proofs(h, include=lambda ob: ob.due_gate == Gate.PREFLIGHT)
        with pytest.raises(ProtectionBlocked, match="observations are incomplete"):
            drive()
        after = client.get(origin + "/orders", headers=headers, params=order)
        assert after.status_code == 200 and after.headers["x-sova-side"] == "target" and after.json() == before.json()
    assert not writer_enabled(names["src"]) and writer_enabled(names["tgt"])

    with PostgresLifecycleRepository(h["connect"], tenant_id=tenant).transaction() as conn:
        activation, = conn.execute("""SELECT program_gate_receipt FROM sova_control.handoff_authority_events
            WHERE tenant_id=%s AND application_id=%s AND unit_digest=%s AND plan_digest=%s
              AND program_gate_receipt IS NOT NULL""", (tenant, app, h["unit"], h["plan"].fingerprint)).fetchone()
    assert activation["gate"] == Gate.PREFLIGHT and activation["program_sha256"] == program.fingerprint
    provenance, = [item for item in activation["evidence"] if item["obligation_id"] == retained_restore.OBLIGATION]
    record = signed["envelope"]["evidence"]
    assert (provenance["artifact_sha256"], provenance["evidence_id"]) == (record["artifact_digest"], record["evidence_id"])
    gate, = h["plane"].plan_detail(auditor, app, h["plan"].plan_id)["recorded_gate_checks"]
    assert gate["phase"] == "before_activation"
    destination = Path(os.environ["SOVA_TEST_QUALIFICATION_ARTIFACTS"])
    private_file(destination / "retained-restore-handoff.json", json.dumps(restore_proof | {
        "same_run": signed["artifact"]["run"] == reference.run,
        "restore_artifact_sha256": provenance["artifact_sha256"],
        "activation_gate_receipt_sha256": gate["receipt_sha256"],
        "missing_restore_preserved_source_writer": True, "independent_restore_signature_selected": True,
        "same_https_order_receipt_in_destination": True, "stabilization_verified": False,
        "recorded_at": datetime.now(UTC).isoformat(),
    }, sort_keys=True))
