"""Connect the native intake workload to the admitted service worker and its evidence API."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from math import ceil
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
from time import monotonic_ns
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

from sova.adapters.postgres_evidence_observations import observation_text
from sova.adapters.postgres_effects import read_confirmed_handoff_steps, read_handoff_pause_start
from sova.adapters.postgres_plans import PostgresLifecycleRepository
from sova.application.handoff_coordinator import ProtectionBlocked
from sova.application.operation_timing import observe_duration
from sova.domain.evidence import EvidenceRecord, Gate, VerificationResult
from sova.domain.handoff_authority import HandoffState
from sova.domain.migration_program import CLIENT_COMPLETION_VERIFIER
from sova.qualification.program_delivery import publish_observation
from sova.service.api import create_app
from sova.service.auth import BearerAuthenticator
from sova.service.control_plane import Role


def prepare_intake_program(postgres_database, business, witness_dir, profile, budgets):
    final_changes_timings = []
    control_operation_timings = []
    timeline_start = monotonic_ns()

    def record_phase(phase, elapsed_ns):
        final_changes_timings.append({"phase": phase, "elapsed_ns": elapsed_ns})

    def record_control(action, phase, start_ns, elapsed_ns):
        control_operation_timings.append({"action": action, "phase": phase,
                                          "start_offset_ns": start_ns - timeline_start, "elapsed_ns": elapsed_ns})

    handoff = admitted(
        postgres_database, datetime.now(UTC) - timedelta(seconds=1), business, witness_dir=witness_dir,
        strategy="snapshot-cdc", valid_for=timedelta(minutes=20), program_gate=True, client_workload_profile=profile,
        pause_budget_ms=budgets["max_write_admission_pause_ms"],
        client_completion_budget_ms=budgets["max_client_completion_wait_ms"],
        final_changes_timing=record_phase,
    )
    return handoff | {"final_changes_timings": final_changes_timings,
                      "control_operation_timings": control_operation_timings, "record_control_timing": record_control}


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


def _receipt_command(*args, expected=(0,)):
    command = subprocess.run([sys.executable, "-m", "sova.qualification", *map(str, args)],
                             capture_output=True, timeout=20, check=False)
    refusal = re.fullmatch(r"Qualification measurement input is invalid or unavailable \[([a-z_]{1,64})\]\s*",
                           command.stderr.decode(errors="replace"))
    reason = f" ({refusal.group(1)})" if refusal else ""
    assert command.returncode in expected, f"Registered client evidence command {args[0]} exited {command.returncode}{reason}"
    return json.loads(command.stdout)


def capture_held_intake(handoff, record):
    plan = handoff["plan"]
    lifecycle = PostgresLifecycleRepository(handoff["connect"], tenant_id=handoff["tenant"])
    steps = [step for step in plan.steps if step.action in {
        "pause_admission", "fence_source_writes", "apply_final_changes", "copy_content",
        "verify_final_state", "activate_target", "commit_route",
    }]
    with lifecycle.transaction() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL statement_timeout='2s'")
        action, held_at, observed = conn.execute("""SELECT action,recorded_at,document
            FROM sova_control.handoff_authority_events
            WHERE tenant_id=%s AND application_id=%s AND unit_digest=%s AND plan_digest=%s AND revision=%s""",
            (record.tenant_id, record.application_id, record.unit_digest, record.plan_digest, record.revision),
        ).fetchone()
        assert observed == record.document and record.plan_digest == plan.fingerprint
        confirmed = read_confirmed_handoff_steps(conn, plan, {step.step_id for step in steps})
        pause = next(step for step in steps if step.action == "pause_admission")
        started = read_handoff_pause_start(conn, plan) if pause.step_id in confirmed else None
    observations = {}
    elapsed = None
    if started is not None:
        assert all(started <= row[2] <= held_at for row in confirmed.values())
        observations = {step.action: ceil((confirmed[step.step_id][2] - started).total_seconds() * 1000)
                        for step in steps if step.step_id in confirmed}
        elapsed = ceil((held_at - started).total_seconds() * 1000)
    return {"state": str(record.state), "reason": record.reason, "action": action,
            "source_fence_verified": record.fence_verified, "activation_possible": record.activation_possible,
            "confirmed_write_steps": [step.action for step in steps if step.step_id in confirmed],
            "pause_to_confirmation_ms": observations, "pause_to_hold_ms": elapsed,
            "clock": "control_database", "authorizes_execution": False}


def route_intake_program(handoff, registration, *, wait_for_fenced_order):
    timing_observer = handoff["record_control_timing"]
    runner = worker(handoff, "sustained-intake-worker", operation_timing=timing_observer)

    def advance_until_evidence_needed(stage):
        try:
            with observe_duration(timing_observer, stage, "drive_worker"):
                record = runner.drive(handoff["tenant"], handoff["app"], handoff["unit"])
        except ProtectionBlocked as error:
            assert "observations are incomplete" in str(error)
            return
        state = str(record.state) if record is not None else "no_execution_lease"
        if record is not None and record.state == HandoffState.SAFE_HOLD:
            timing = capture_held_intake(handoff, record) | {
                "postgres_final_changes_phases": handoff["final_changes_timings"],
                "control_operation_timings": handoff["control_operation_timings"],
            }
            if (pool := handoff.get("business_admin_pool")) is not None:
                timing["handoff_admin_connections_opened"] = pool.opened
            if directory := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS"):
                private_file(Path(directory) / "intake-cutover-held.json",
                             json.dumps(timing | {"stage": stage}, sort_keys=True))
            pytest.fail(f"Intake cutover held at {stage}: {timing['action']}")
        pytest.fail(f"Expected the independently signed evidence gate at {stage}. Worker returned {state}")

    with observe_duration(timing_observer, "before_pause", "publish_protection_evidence"):
        publish_program_proofs(handoff, include=lambda ob: ob.due_gate <= Gate.PROTECTION)
    advance_until_evidence_needed("before_activation")

    with observe_duration(timing_observer, "before_activation", "wait_for_fenced_order"):
        wait_for_fenced_order()
    folder, arguments, _, _ = registration
    witness = folder / "fenced.json"
    with observe_duration(timing_observer, "before_activation", "capture_fenced_witness"):
        captured = _receipt_command("capture-fenced-intake", *arguments, "--output", witness)
    assert json.loads(witness.read_bytes())["admissions"], "The independent reader must see an intake receipt before activation"
    with observe_duration(timing_observer, "before_activation", "publish_preflight_evidence"):
        publish_program_proofs(handoff, include=lambda ob: ob.due_gate == Gate.PREFLIGHT)
    advance_until_evidence_needed("before_stabilization")
    return runner, witness, captured["fenced_witness_sha256"]


def sign_intake_program(handoff, routed, *, registration, journals, directory, ca, certificate, key):
    runner, witness, witness_pin = routed
    plan = handoff["plan"]
    program, signer, reference = handoff["program_gate"]
    folder, arguments, target_dsn, _ = registration
    snapshot = folder / "journal.json"
    frozen = _receipt_command("snapshot-intake-journals", "--output", snapshot,
                              *(arg for path in journals for arg in ("--journal", path)))
    sealed_path = folder / "signed.json"
    profile = handoff["world"]["contract"].document["spec"]["availability"]["client_workload_profile"]
    signing_key = private_file(folder / "commitment-key", handoff["program_signing_key"].private_bytes_raw().hex())
    offer_schedule_rejected = False

    def sign(journal_file, journal_digest, report_file, signed_file):
        return _receipt_command("sign-client-completion", *arguments, "--destination-dsn-file", target_dsn,
            "--journal-snapshot", journal_file, "--journal-sha256", journal_digest,
            "--fenced-witness", witness, "--fenced-witness-sha256", witness_pin,
            "--key-file", signing_key, "--issuer", signer.issuer_id, "--key-id", signer.key_id,
            "--report-output", report_file, "--output", signed_file,
            expected=(0, 3))

    try:
        sealed = sign(snapshot, frozen["journal_sha256"],
                      Path(directory) / "intake-program-client-report.json", sealed_path)
        if "offer_schedule" in profile:
            off_schedule = json.loads(snapshot.read_bytes())
            off_schedule["offers"][-1]["offered_ns"] -= 1
            edited = json.dumps(off_schedule, sort_keys=True, separators=(",", ":"))
            changed = private_file(folder / "journal-off-schedule.json", edited)
            excluded_report = folder / "off-schedule-report.json"
            excluded_signature = folder / "off-schedule.json"
            excluded = sign(changed, sha256(edited.encode()).hexdigest(), excluded_report, excluded_signature)
            assert excluded["verification_result"] == "unknown"
            assert json.loads(excluded_report.read_bytes())["verified_offer_slots"] is None
            assert set(json.loads(excluded_signature.read_bytes())["artifact"]["observation"]) == {"report_sha256"}
            offer_schedule_rejected = True
    finally:
        signing_key.unlink()
    signed = json.loads(sealed_path.read_bytes())
    decision = VerificationResult(sealed["verification_result"])
    artifact = signed["artifact"]
    summary = artifact["observation"]

    live_profile = publish_program_proofs(handoff, include=lambda ob: ob.due_gate == Gate.POSTFLIGHT
                                          and ob.verifier_version != CLIENT_COMPLETION_VERIFIER)
    obligation, = (req.obligation for req in program.requirements
                   if req.obligation.verifier_version == CLIENT_COMPLETION_VERIFIER)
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
        assert api.post(endpoint, headers=issuer.token(handoff["tenant"], "auditor"), json=signed).status_code == 403
        other_run = artifact | {"run": reference.run | {"run_id": "unregistered-intake-run"}}
        rejected = api.post(endpoint, headers=headers, json=submission(other_run))
        assert rejected.status_code == 422, rejected.text
        assert "registered program" in rejected.text
        if "verified_offer_slots" in summary or "first_upload_overage" in summary:
            if "first_upload_overage" in summary:
                observation = summary | {"first_upload_overage": {key: value for key, value in
                    summary["first_upload_overage"].items() if key != "verified_offer_slots"}}
            else:
                observation = {key: value for key, value in summary.items() if key != "verified_offer_slots"}
            missing_schedule = api.post(endpoint, headers=headers, json=submission(artifact | {"observation": observation}))
            assert missing_schedule.status_code == 422, missing_schedule.text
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
             "published_decision": decision.value, "registered_reader_commands": True,
             "off_schedule_journal_refused": offer_schedule_rejected,
             "logins_separated": True, "authorizes_execution": False}
    private_file(Path(directory) / "intake-program-signed-receipt.json", json.dumps(proof, sort_keys=True))
    return proof
