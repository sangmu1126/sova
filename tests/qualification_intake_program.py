"""Connect the native intake workload to the admitted service worker and its evidence API."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import ssl
from uuid import uuid4

import httpx
from oidc_fixture import AUDIENCE, ISSUER, Issuer
import psycopg
from psycopg import sql
import pytest
from qualification_orders import serve
from qualification_runtime import private_file
from test_service_control_plane import feeds_complete
from test_service_worker import admitted, publish_program_proofs, worker

from sova.adapters.postgres_effects import PostgresEffectJournal, read_handoff_admission_window
from sova.adapters.postgres_evidence_observations import observation_text
from sova.adapters.postgres_plans import PostgresLifecycleRepository
from sova.application.handoff_coordinator import ProtectionBlocked
from sova.domain.evidence import EvidenceRecord, Gate, VerificationResult
from sova.domain.handoff_authority import HandoffState
from sova.domain.migration_program import CLIENT_COMPLETION_VERIFIER, bind_program_observation
from sova.qualification.client_completion import build_completion_report, read_fenced_intake_witness
from sova.qualification.program_delivery import publish_observation
from sova.service.api import create_app
from sova.service.auth import BearerAuthenticator
from sova.service.control_plane import Role


def prepare_intake_program(postgres_database, business, witness_dir, profile, budgets):
    return admitted(
        postgres_database, datetime.now(UTC) - timedelta(seconds=1), business, witness_dir=witness_dir,
        strategy="snapshot-cdc", valid_for=timedelta(minutes=20), program_gate=True, client_workload_profile=profile,
        pause_budget_ms=budgets["max_write_admission_pause_ms"],
        client_completion_budget_ms=budgets["max_client_completion_wait_ms"],
    )


def allow_intake_witness(admin_dsn, role):
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        for grant in (
            "GRANT USAGE ON SCHEMA sova_control TO {}",
            "GRANT SELECT(tenant_id,application_id,plan_digest,document) ON sova_control.handoff_authority TO {}",
            "GRANT SELECT(tenant_id,application_id,idempotency_key,operation_id,command_document,"
            "fingerprint,status,revision,observation_document) ON sova_control.effects TO {}",
            "GRANT SELECT(tenant_id,application_id,idempotency_key,recorded_at,status,revision,"
            "observation_document) ON sova_control.effect_events TO {}",
        ):
            admin.execute(sql.SQL(grant).format(sql.Identifier(role)))


def route_intake_program(handoff, observer, *, wait_for_fenced_order):
    plan = handoff["plan"]
    _, _, reference = handoff["program_gate"]
    runner = worker(handoff, "sustained-intake-worker")
    publish_program_proofs(handoff, include=lambda ob: ob.due_gate <= Gate.PROTECTION)
    with pytest.raises(ProtectionBlocked, match="observations are incomplete"):
        runner.drive(handoff["tenant"], handoff["app"], handoff["unit"])

    wait_for_fenced_order()
    fenced = read_fenced_intake_witness(observer.connect, reference=reference, plan=plan)
    assert fenced["admissions"], "The independent witness must see a committed intake receipt before activation"
    publish_program_proofs(handoff, include=lambda ob: ob.due_gate == Gate.PREFLIGHT)
    with pytest.raises(ProtectionBlocked, match="observations are incomplete"):
        runner.drive(handoff["tenant"], handoff["app"], handoff["unit"])
    return runner, fenced


def sign_intake_program(handoff, routed, *, journal, database, directory, ca, certificate, key):
    runner, fenced = routed
    plan = handoff["plan"]
    program, signer, reference = handoff["program_gate"]
    lifecycle = PostgresLifecycleRepository(handoff["connect"], tenant_id=handoff["tenant"])
    actions = ("pause_admission", "activate_target", "commit_route")
    with lifecycle.transaction() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        rows = conn.execute("""SELECT fingerprint,command_document,status,revision,observation_document
            FROM sova_control.effects WHERE tenant_id=%s AND application_id=%s AND operation_id=%s
              AND command_document->>'action'=ANY(%s::text[]) AND status='confirmed_applied'""",
                            (handoff["tenant"], handoff["app"], plan.plan_id, list(actions))).fetchall()
        window = read_handoff_admission_window(conn, plan)
    assert len(rows) == len(actions)
    effects = {row[1]["action"]: PostgresEffectJournal._decode(row) for row in rows}
    availability = handoff["world"]["contract"].document["spec"]["availability"]
    profile = availability["client_workload_profile"]
    summary, decision, raw = build_completion_report(
        reference=reference, plan=plan, workload_profile_digest=profile["sha256"], scheduled=profile["scheduled_requests"],
        journal=journal, database_readback=database, authority_effects=tuple(effects[action] for action in actions),
        admission_window=window, availability=availability, fenced_intake=fenced)
    private_file(Path(directory) / "intake-program-client-report.json", raw.decode())

    live_profile = publish_program_proofs(handoff, include=lambda ob: ob.due_gate == Gate.POSTFLIGHT
                                          and ob.verifier_version != CLIENT_COMPLETION_VERIFIER)
    obligation, = (req.obligation for req in program.requirements
                   if req.obligation.verifier_version == CLIENT_COMPLETION_VERIFIER)
    artifact = bind_program_observation(program, program.service_contract_digest, obligation.obligation_id,
                                        summary, run=reference.run)

    def submission(document):
        at = datetime.now(UTC) - timedelta(milliseconds=1)
        record = EvidenceRecord("intake-" + uuid4().hex, obligation.obligation_id, obligation.scope,
                                program.revisions, obligation.verifier_version, at, program.valid_until,
                                decision, "qualification-observation", sha256(observation_text(document).encode()).hexdigest())
        return {"envelope": signer.sign(record, issued_at=at).document, "artifact": document}

    issuer = Issuer()
    authenticate = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=issuer.jwks)
    app = create_app(handoff["plane"], authenticate, operational_reads=live_profile)
    tls = ssl.create_default_context(cafile=ca)
    url = f"/v1/tenants/{handoff['tenant']}/applications/{handoff['app']}/migration-observations"
    with (serve(app, certificate=certificate, key=key) as origin,
          httpx.Client(verify=tls, trust_env=False, timeout=5) as api):
        endpoint = origin + url
        headers = issuer.token(handoff["tenant"], "attestor")
        signed = submission(artifact)
        assert api.post(endpoint, headers=issuer.token(handoff["tenant"], "auditor"), json=signed).status_code == 403
        other_run = artifact | {"run": reference.run | {"run_id": "unregistered-intake-run"}}
        rejected = api.post(endpoint, headers=headers, json=submission(other_run))
        assert rejected.status_code == 422, rejected.text
        assert "registered program" in rejected.text
        token = private_file(Path(directory) / "intake-program-publication.token",
                             headers["authorization"].removeprefix("Bearer "))
        try:
            delivery = endpoint, origin.removeprefix("https://"), "localhost", tls, token
            result = publish_observation(delivery, program, reference.run, handoff["world"]["contract"].document["spec"],
                                         signed, clock=handoff["clock"], expected_obligation=obligation.obligation_id)
            assert result["published"] and result["authorizes_execution"] is False
            assert publish_observation(delivery, program, reference.run, handoff["world"]["contract"].document["spec"],
                                       signed, clock=handoff["clock"], expected_obligation=obligation.obligation_id) == result
        finally:
            token.unlink()

    feeds_complete(handoff, handoff["compiled"])
    result_args = handoff["tenant"], handoff["app"], handoff["unit"]
    if decision == VerificationResult.PASS:
        assert runner.drive(*result_args).state == HandoffState.HANDOFF_COMPLETE
    else:
        with pytest.raises(ProtectionBlocked, match="Required program observations have not passed"):
            runner.drive(*result_args)
    auditor = handoff["people"][Role.AUDITOR]
    report = handoff["plane"].migration_readiness(auditor, handoff["app"], live_profile)["report"]
    verification = report["run_verification"]
    if decision == VerificationResult.PASS:
        assert verification["status"] == "verified", verification
        observed, = (item["proof"]["client_completion"] for area in report["areas"] for item in area["requirements"]
                     if "client_completion" in item.get("proof", {}))
        assert observed["requests"] == profile["scheduled_requests"]
    else:
        assert verification["status"] != "verified", verification
    proof = {"plan_sha256": plan.fingerprint, "program_sha256": program.fingerprint, "run": reference.run,
             "status": verification["status"], "phase_receipts": verification["phase_receipts"], "summary": summary,
             "signed_submission": signed, "signer_public_key_hex": signer.public_key_hex,
             "published_http_status": 201, "publication_transport": "verified-tls", "different_run_rejected": True,
             "published_decision": decision.value, "logins_separated": True, "authorizes_execution": False}
    private_file(Path(directory) / "intake-program-signed-receipt.json", json.dumps(proof, sort_keys=True))
    return proof
