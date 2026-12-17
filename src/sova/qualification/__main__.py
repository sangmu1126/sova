"""Offline measurement report; exit zero never means operational qualification."""

import argparse
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys

from sova.qualification.requests import RequestJournal, reconcile


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate observation key")
        result[key] = value
    return result


def enrolled_program(args, *, now):
    from sova.adapters.kubernetes.https import private_text
    from sova.adapters.migration_codec import decode_migration_program
    from sova.domain.contracts import ContractError
    from sova.domain.json_documents import json_document
    from sova.domain.migration_program import MigrationProgramReference, program_run_digest
    from sova.domain.service_contracts import ServiceContract

    reference = MigrationProgramReference.from_document(json_document(private_text(args.run_binding, limit=8192), 8192))
    contract = ServiceContract(private_text(args.contract))
    program = decode_migration_program(json_document(private_text(args.program, limit=131072), 131072))
    if (program.fingerprint != reference.program_sha256 or program_run_digest(reference.run) != program.run_digest
            or program.service_contract_digest != contract.fingerprint
            or (program.source_scope.tenant_id, program.source_scope.application_id) != (contract.tenant_id, contract.service_id)
            or not program.issued_at <= now < program.valid_until):
        raise ContractError("Current enrolled migration policy, contract and run required")
    return reference, contract, program


def service_level_registration(args, *, now):
    from sova.domain.contracts import ContractError

    reference, contract, program = enrolled_program(args, now=now)
    policy = contract.document["spec"]["availability"].get("post_change_slo")
    if policy is None:
        raise ContractError("Registered post-change SLO policy required")
    return reference, contract, program, policy


def capture_service_level_window(args, *, now):
    from sova.adapters.kubernetes.https import private_text
    from sova.adapters.local_output import new_owned_output
    from sova.adapters.private_https import registered_tls
    from sova.domain.contracts import ContractError
    from sova.qualification.service_level_https import measure_https_window, read_probe

    reference, _, program, policy = service_level_registration(args, now=now)
    if now + timedelta(seconds=policy["window_seconds"]) >= program.valid_until:
        raise ContractError("The measurement cannot fit in the enrolled program lifetime")
    probe = read_probe(private_text(args.probe, limit=8192).encode(), policy, requests=args.requests)
    tls = registered_tls(args.ca_file, probe["ca_sha256"])
    token = private_text(args.bearer_token_file, limit=4096).strip() if args.bearer_token_file else None
    scope = program.source_scope if args.side == "source" else program.target_scope
    with new_owned_output(args.output, label="SLO measurement") as target:
        summary, private = measure_https_window(
            reference, scope, policy, probe=probe, side=args.side,
            requests=args.requests, tls=tls, token=token,
        )
        if datetime.now(UTC) >= program.valid_until:
            raise ContractError("The migration program expired during measurement")
        target.write(private)
    return {"window": summary, "signed": False, "authorizes_execution": False}


def read_service_level(args, *, now):
    from sova.adapters.kubernetes.https import private_text
    from sova.domain import post_change_slo
    from sova.domain.migration_program import bind_program_observation
    from sova.qualification.service_level import REPORT_MAX_BYTES, service_level_observation, summarize_request_window

    reference, contract, program, policy = service_level_registration(args, now=now)
    before = summarize_request_window(private_text(args.source_report, limit=REPORT_MAX_BYTES).encode(), args.source_report_sha256,
                                      reference, program.source_scope, policy)
    after = summarize_request_window(private_text(args.target_report, limit=REPORT_MAX_BYTES).encode(), args.target_report_sha256,
                                     reference, program.target_scope, policy)
    observed = service_level_observation(policy, before, after)
    post_change_slo.check_observation(observed, policy, source_environment=program.source_scope.environment_id,
        target_environment=program.target_scope.environment_id, program_issued_at=program.issued_at, observed_at=now)
    artifact = bind_program_observation(program, contract.fingerprint, post_change_slo.OBLIGATION, observed, run=reference.run)
    return program, artifact


def read_retained_restore(args, *, now):
    from sova.adapters.kubernetes.https import private_text
    from sova.domain import retained_restore
    from sova.domain.contracts import ContractError, digest, utc
    from sova.domain.json_documents import json_document
    from sova.domain.migration_program import bind_program_observation

    reference, contract, program = enrolled_program(args, now=now)
    policy = contract.document["spec"]["operations"].get(retained_restore.POLICY_FIELD)
    raw = private_text(args.restore_report, limit=65536)
    fingerprint = sha256(raw.encode()).hexdigest()
    if fingerprint != digest(args.restore_report_sha256):
        raise ContractError("Independent retained restore report does not match its pinned digest")
    report = json_document(raw, 65536)
    if (type(report) is not dict or set(report) != {"version", "program_sha256", "contract_sha256", "run", "measurement"}
            or type(report["version"]) is not int or report["version"] != 1
            or report["program_sha256"] != program.fingerprint or report["contract_sha256"] != contract.fingerprint
            or report["run"] != reference.run or type(report["measurement"]) is not dict
            or "report_sha256" in report["measurement"] or policy is None):
        raise ContractError("Retained restore report does not belong to the enrolled policy and run")
    observation = report["measurement"] | {"report_sha256": fingerprint}
    expiry = min(program.valid_until, utc(datetime.fromisoformat(observation["retain_until"])))
    retained_restore.check_observation(observation, policy, environment=program.target_scope.environment_id,
        program_issued_at=program.issued_at, observed_at=now, valid_until=expiry)
    artifact = bind_program_observation(program, contract.fingerprint, retained_restore.OBLIGATION, observation, run=reference.run)
    return program, artifact, expiry


def sign_program_artifact(args, program, artifact, *, channel, observed_at, expires, now, result=None, retained_report=None):
    from uuid import uuid4

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from sova.adapters.ed25519_evidence import Ed25519EvidenceSigner
    from sova.adapters.kubernetes.https import private_text
    from sova.adapters.local_output import new_owned_output
    from sova.domain.contracts import ContractError, canonical_json, utc
    from sova.domain.evidence import EvidenceRecord, VerificationResult

    obligation = next((item.obligation for item in program.requirements
                       if item.obligation.obligation_id == channel.OBLIGATION), None)
    if (obligation is None or obligation.verifier_version != channel.VERIFIER
            or obligation.scope != program.target_scope
            or dict(program.verifier_issuers).get(obligation.verifier_version) != args.issuer
            or not 1 <= args.valid_minutes <= 60):
        raise ContractError("Independent issuer, exact target channel and bounded validity required")
    observed = utc(datetime.fromisoformat(observed_at))
    valid_until = min(expires, observed + timedelta(minutes=args.valid_minutes))
    if not program.issued_at <= observed <= now < valid_until:
        raise ContractError("The measured observation is outside the verifier's allowed lifetime")
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(private_text(args.key_file, limit=128).strip()))
    signer = Ed25519EvidenceSigner(key, issuer_id=args.issuer, key_id=args.key_id)
    fingerprint = sha256(canonical_json(artifact, limit=65536).encode()).hexdigest()
    result = VerificationResult.PASS if result is None else VerificationResult(result)
    record = EvidenceRecord("observation-" + uuid4().hex, obligation.obligation_id, obligation.scope, program.revisions,
                            obligation.verifier_version, observed, valid_until, result,
                            channel.METHOD, fingerprint)
    signed = {"envelope": signer.sign(record, issued_at=now).document, "artifact": artifact}
    payload = (canonical_json(signed, limit=131072) + "\n").encode()
    with new_owned_output(args.output, label="Signed program observation") as output:
        if retained_report is not None:
            path, raw = retained_report
            try:
                with new_owned_output(path, label="Custodied client evidence") as report:
                    report.write(raw)
            except FileExistsError:
                if private_text(path, limit=len(raw)).encode() != raw:
                    raise ContractError("Retained client report differs from the freshly measured observation") from None
        output.write(payload)
    return {"evidence_id": record.evidence_id, "artifact_sha256": fingerprint, "valid_until": valid_until.isoformat(),
            "signed": True, "authorizes_execution": False}


def sign_retained_restore(args, *, now):
    from sova.domain import retained_restore

    program, artifact, expiry = read_retained_restore(args, now=now)
    return sign_program_artifact(args, program, artifact, channel=retained_restore,
                                 observed_at=artifact["observation"]["verified_at"], expires=expiry, now=now)


def sign_service_level(args, *, now):
    from sova.domain import post_change_slo

    program, artifact = read_service_level(args, now=now)
    return sign_program_artifact(args, program, artifact, channel=post_change_slo,
                                 observed_at=artifact["observation"]["after"]["ended_at"], expires=program.valid_until, now=now)


def capture_telemetry(args, *, now):
    from sova.adapters.kubernetes.https import private_text
    from sova.adapters.local_output import new_owned_output
    from sova.domain.contracts import ContractError, canonical_json
    from sova.domain.json_documents import json_document
    from sova.domain.telemetry_window import POLICY_FIELD
    from sova.qualification.telemetry_window import capture, current_frame_window, reconcile

    reference, contract, program = enrolled_program(args, now=now)
    policy = contract.document["spec"]["availability"].get(POLICY_FIELD)
    raw = private_text(args.metrics_backend, limit=8192)
    fingerprint = sha256(raw.encode()).hexdigest()
    if policy is None or fingerprint != policy["backend_sha256"]:
        raise ContractError("A pinned backend registration for the enrolled program is required")
    clock = lambda: datetime.now(UTC)  # noqa: E731
    first, last = capture(program, policy, json_document(raw, 8192), clock=clock)
    _, _, valid_until = current_frame_window(program, policy, first, last, clock=clock)
    try:
        observation, _, _ = reconcile(program, policy, first, last, clock=clock)
    except ContractError:
        observation = None
    report = {"version": 1, "program_sha256": program.fingerprint, "contract_sha256": contract.fingerprint,
              "run": reference.run, "backend_sha256": fingerprint, "first_frame": first, "last_frame": last}
    encoded = canonical_json(report, limit=65536).encode()
    with new_owned_output(args.output, label="Telemetry measurement") as target:
        target.write(encoded)
    return {"report_sha256": sha256(encoded).hexdigest(), "window": observation,
            "valid_until": valid_until.isoformat(), "signed": False, "authorizes_execution": False}


def sign_telemetry(args, *, now):
    from sova.adapters.kubernetes.https import private_text
    from sova.domain import telemetry_window
    from sova.domain.contracts import ContractError, digest
    from sova.domain.json_documents import json_document
    from sova.domain.migration_program import bind_program_observation
    from sova.qualification.telemetry_window import current_frame_window, reconcile

    reference, contract, program = enrolled_program(args, now=now)
    policy = contract.document["spec"]["availability"].get(telemetry_window.POLICY_FIELD)
    raw = private_text(args.telemetry_report, limit=65536)
    if sha256(raw.encode()).hexdigest() != digest(args.telemetry_report_sha256):
        raise ContractError("Telemetry report differs from its pinned digest")
    report = json_document(raw, 65536)
    if (policy is None or type(report) is not dict or set(report) != {
        "version", "program_sha256", "contract_sha256", "run", "backend_sha256", "first_frame", "last_frame",
    } or type(report["version"]) is not int or report["version"] != 1
            or report["program_sha256"] != program.fingerprint or report["contract_sha256"] != contract.fingerprint
            or report["run"] != reference.run or report["backend_sha256"] != policy["backend_sha256"]):
        raise ContractError("Telemetry report must bind the same enrolled plan and backend")
    first, last = report["first_frame"], report["last_frame"]
    _, end, expiry = current_frame_window(program, policy, first, last, clock=lambda: now)
    try:
        observed, _, _ = reconcile(program, policy, first, last, clock=lambda: now)
        verdict = "pass"
    except ContractError as error:
        observed = {"report_sha256": args.telemetry_report_sha256}
        verdict = "fail" if isinstance(error, telemetry_window.ObservedHTTPFailure) else "unknown"
    artifact = bind_program_observation(program, contract.fingerprint, telemetry_window.OBLIGATION,
                                        observed, run=reference.run)
    signed = sign_program_artifact(args, program, artifact, channel=telemetry_window,
                                   observed_at=end.isoformat(), expires=expiry, now=now, result=verdict)
    return signed | {"result": verdict}


def deliver_observation(args, *, capture_window, telemetry_only):
    from sova.adapters.kubernetes.https import private_text
    from sova.domain.contracts import ContractError, digest
    from sova.domain.json_documents import json_document
    from sova.domain.telemetry_window import OBLIGATION
    from sova.qualification.program_delivery import publish_observation, read_delivery

    reference, contract, program = enrolled_program(args, now=datetime.now(UTC))
    delivery = read_delivery(args.publication_profile, args.publication_profile_sha256, program)
    if capture_window:
        raw_args = argparse.Namespace(**(vars(args) | {"output": args.report_output}))
        observed = capture_telemetry(raw_args, now=datetime.now(UTC))
        signing_args = argparse.Namespace(**(vars(args) | {"telemetry_report": args.report_output,
                                                           "telemetry_report_sha256": observed["report_sha256"]}))
        sign_telemetry(signing_args, now=datetime.now(UTC))
        sealed_file = args.output
    else:
        sealed_file = args.signed_file
    raw = private_text(sealed_file, limit=131072)
    if not telemetry_only and sha256(raw.encode()).hexdigest() != digest(args.signed_sha256):
        raise ContractError("The signed observation differs from its retained file")
    signed = json_document(raw, 131072)
    return publish_observation(delivery, program, reference.run, contract.document["spec"], signed,
        clock=lambda: datetime.now(UTC), expected_obligation=OBLIGATION if telemetry_only else None)


def intake_evidence_command(args):
    from types import SimpleNamespace

    from sova.adapters.local_output import new_owned_output
    from sova.domain.contracts import ContractError, canonical_json
    from sova.domain.migration_program import CLIENT_COMPLETION_METHOD, CLIENT_COMPLETION_VERIFIER, bind_program_observation
    from sova.qualification.client_completion_runtime import (
        _MAX_JOURNAL_BYTES, IntakeEvidenceRefusal, capture, measure, read_registration, snapshot_journals,
    )

    def write(path, contents):
        with new_owned_output(path, label="Custodied client evidence") as output:
            output.write(contents)

    if args.command == "snapshot-intake-journals":
        raw = canonical_json(snapshot_journals(args.journal), limit=_MAX_JOURNAL_BYTES).encode()
        write(args.output, raw)
        return {"journal_sha256": sha256(raw).hexdigest(), "signed": False, "authorizes_execution": False}

    reference, contract, program = enrolled_program(args, now=datetime.now(UTC))
    readers = read_registration(args.read_registration, args.read_registration_sha256, reference)
    if args.command == "capture-fenced-intake":
        raw = canonical_json(capture(args, program, reference, readers), limit=_MAX_JOURNAL_BYTES).encode()
        write(args.output, raw)
        return {"fenced_witness_sha256": sha256(raw).hexdigest(), "signed": False, "authorizes_execution": False}

    if (args.fenced_witness is None) != (args.fenced_witness_sha256 is None):
        raise ContractError("The fenced witness needs both a file and its retained pin")
    try:
        same_output = args.output.resolve() == args.report_output.resolve()
    except (OSError, RuntimeError) as exc:
        raise ContractError("Client evidence output paths could not be resolved") from exc
    if same_output:
        raise ContractError("Signed observation and retained client report require distinct outputs")
    observed, result, raw = measure(args, program, contract, reference, readers)
    obligation, = (item.obligation for item in program.requirements
                   if item.obligation.verifier_version == CLIENT_COMPLETION_VERIFIER)
    channel = SimpleNamespace(OBLIGATION=obligation.obligation_id, VERIFIER=CLIENT_COMPLETION_VERIFIER,
                              METHOD=observed.get("method", CLIENT_COMPLETION_METHOD))
    try:
        artifact = bind_program_observation(program, contract.fingerprint, channel.OBLIGATION, observed, run=reference.run)
    except ContractError as exc:
        raise IntakeEvidenceRefusal("observation_binding_rejected", "The observation could not be bound to its run") from exc
    now = datetime.now(UTC)
    try:
        signed = sign_program_artifact(args, program, artifact, channel=channel,
            observed_at=now.isoformat(), expires=program.valid_until, now=now, result=result,
            retained_report=(args.report_output, raw))
    except (ValueError, OSError) as exc:
        raise IntakeEvidenceRefusal("receipt_signing_rejected", "The signed receipt could not be retained") from exc
    return signed | {"report_sha256": observed["report_sha256"], "verification_result": result.value}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Order-result measurement, not a production qualification")
    sub = parser.add_subparsers(dest="command", required=True)
    report = sub.add_parser("reconcile")
    report.add_argument("--journal", type=Path, required=True)
    report.add_argument("--observation", type=Path, required=True)
    snapshot = sub.add_parser("snapshot-intake-journals", help="Freeze private request journals after their writers have stopped")
    snapshot.add_argument("--journal", type=Path, action="append", required=True)
    snapshot.add_argument("--output", type=Path, required=True)
    fenced_intake = sub.add_parser("capture-fenced-intake", help="Read and retain a current fenced intake witness")
    client_completion = sub.add_parser("sign-client-completion", help="Reconcile and sign receipts from registered read-only databases")
    for read_parser in (fenced_intake, client_completion):
        read_parser.add_argument("--read-registration", type=Path, required=True)
        read_parser.add_argument("--read-registration-sha256", required=True)
        read_parser.add_argument("--control-dsn-file", type=Path, required=True)
    fenced_intake.add_argument("--output", type=Path, required=True)
    for field in ("destination-dsn-file", "journal-snapshot", "report-output"):
        client_completion.add_argument("--" + field, type=Path, required=True)
    client_completion.add_argument("--journal-sha256", required=True)
    client_completion.add_argument("--fenced-witness", type=Path)
    client_completion.add_argument("--fenced-witness-sha256")
    slo = sub.add_parser("post-change-slo", help="Prepare an unsigned observation from two pinned private request reports")
    signed_slo = sub.add_parser("sign-post-change-slo", help="Sign independently measured HTTPS windows offline")
    capture = sub.add_parser("measure-slo-window", help="Record one registered HTTPS measurement window")
    restore = sub.add_parser("retained-restore-observation", help="Prepare an unsigned observation for a pinned restore report")
    signed_restore = sub.add_parser("sign-retained-restore-observation", help="Sign a pinned restore report offline")
    blob = sub.add_parser("measure-azure-blob-parity", help="Compare private Blob contents for an enrolled migration run")
    signed_blob = sub.add_parser("sign-azure-blob-parity", help="Sign a pinned private Blob parity report offline")
    vault = sub.add_parser("measure-azure-vault-parity", help="Compare the private Azure Key Vault version for this run")
    signed_vault = sub.add_parser("sign-azure-vault-parity", help="Sign a pinned Key Vault comparison offline")
    ai_ids = sub.add_parser("ai-dispatch-request-ids", help="Show the approved probe request IDs for the migration run")
    signed_ai = sub.add_parser("sign-ai-dispatch-receipts", help="Sign pinned auditor receipts for AI provider attempts")
    signed_ai_quality = sub.add_parser("sign-ai-quality-evidence", help="Sign the registered model's redacted evaluation")
    signed_ai_quality.add_argument("--record-failure", action="store_true", help="Sign a complete assessment that fails its enrolled bounds")
    signed_harbor = sub.add_parser("sign-harbor-runtime-observation", help="Sign a pinned running image report for this migration run")
    signed_harbor_kube = sub.add_parser("sign-harbor-kubernetes-runtime", help="Sign a pinned Kubernetes rollout collector result")
    signed_cost = sub.add_parser("sign-priced-comparison", help="Sign the exact enrolled cost estimate for this migration run")
    signed_audit = sub.add_parser("sign-audit-continuity", help="Sign the destination audit snapshot comparison")
    telemetry = sub.add_parser("measure-telemetry-window", help="Capture a short registered two-environment metrics window")
    signed_telemetry = sub.add_parser("sign-telemetry-window", help="Sign a current pinned metrics window")
    fresh_delivery = sub.add_parser("measure-publish-telemetry-window", help="Measure, sign and submit one fresh window")
    sealed_delivery = sub.add_parser("publish-telemetry-window", help="Submit the exact unexpired, sealed window")
    observation_delivery = sub.add_parser("publish-observation", help="Submit a pinned sealed observation to its private program API")
    for field in ("program", "contract", "run-binding"):
        for input_parser in (slo, signed_slo, capture, restore, signed_restore, telemetry, signed_telemetry,
                             fresh_delivery, sealed_delivery, blob, signed_blob, vault, signed_vault, ai_ids, signed_ai, signed_ai_quality,
                             signed_harbor, signed_harbor_kube,
                             signed_cost, signed_audit, observation_delivery, fenced_intake, client_completion):
            input_parser.add_argument("--" + field, type=Path, required=True)
    for restore_parser in (restore, signed_restore):
        restore_parser.add_argument("--restore-report", type=Path, required=True)
        restore_parser.add_argument("--restore-report-sha256", required=True)
    for signed_parser in (signed_restore, signed_slo, signed_telemetry, fresh_delivery, signed_blob, signed_vault, signed_ai,
                          signed_ai_quality, signed_harbor,
                          signed_harbor_kube, signed_cost, signed_audit, client_completion):
        signed_parser.add_argument("--key-file", type=Path, required=True)
        signed_parser.add_argument("--issuer", required=True)
        signed_parser.add_argument("--key-id", required=True)
        signed_parser.add_argument("--valid-minutes", type=int, default=30)
        signed_parser.add_argument("--output", type=Path, required=True)
    telemetry.add_argument("--metrics-backend", type=Path, required=True)
    for field in ("registration", "source-manifest", "arm-token-file", "blob-token-file", "ca-file", "output"):
        blob.add_argument("--" + field, type=Path, required=True)
    signed_blob.add_argument("--blob-report", type=Path, required=True)
    signed_blob.add_argument("--blob-report-sha256", required=True)
    for field in ("registration", "arm-token-file", "vault-token-file", "ca-file", "comparison-key-file", "output"):
        vault.add_argument("--" + field, type=Path, required=True)
    signed_vault.add_argument("--vault-report", type=Path, required=True)
    signed_vault.add_argument("--vault-report-sha256", required=True)
    for signed_ai_parser in (signed_ai, signed_ai_quality):
        signed_ai_parser.add_argument("--ai-receipts", type=Path, required=True)
        signed_ai_parser.add_argument("--ai-receipts-sha256", required=True)
    signed_ai_quality.add_argument("--quality-suite", type=Path, required=True)
    signed_ai_quality.add_argument("--quality-report", type=Path, required=True)
    signed_ai_quality.add_argument("--quality-report-sha256", required=True)
    signed_harbor.add_argument("--runtime-report", type=Path, required=True)
    signed_harbor.add_argument("--runtime-report-sha256", required=True)
    signed_harbor_kube.add_argument("--runtime-snapshot", type=Path, required=True)
    signed_harbor_kube.add_argument("--runtime-snapshot-sha256", required=True)
    signed_cost.add_argument("--cost-quotes", type=Path, required=True)
    signed_audit.add_argument("--audit-baseline", type=Path, required=True)
    signed_audit.add_argument("--audit-candidate", type=Path, required=True)
    signed_audit.add_argument("--audit-candidate-sha256", required=True)
    telemetry.add_argument("--output", type=Path, required=True)
    signed_telemetry.add_argument("--telemetry-report", type=Path, required=True)
    signed_telemetry.add_argument("--telemetry-report-sha256", required=True)
    for publisher in (fresh_delivery, sealed_delivery, observation_delivery):
        publisher.add_argument("--publication-profile", type=Path, required=True)
        publisher.add_argument("--publication-profile-sha256", required=True)
    fresh_delivery.add_argument("--metrics-backend", type=Path, required=True)
    fresh_delivery.add_argument("--report-output", type=Path, required=True)
    sealed_delivery.add_argument("--signed-file", type=Path, required=True)
    observation_delivery.add_argument("--signed-file", type=Path, required=True)
    observation_delivery.add_argument("--signed-sha256", required=True)
    for slo_parser in (slo, signed_slo):
        for phase in ("source", "target"):
            slo_parser.add_argument("--" + phase + "-report", type=Path, required=True)
            slo_parser.add_argument("--" + phase + "-report-sha256", required=True)
    for field in ("probe", "ca-file", "output"):
        capture.add_argument("--" + field, type=Path, required=True)
    capture.add_argument("--bearer-token-file", type=Path)
    capture.add_argument("--side", choices=("source", "target"), required=True)
    capture.add_argument("--requests", type=int, required=True)
    args = parser.parse_args(argv)
    journal = None
    try:
        if args.command in ("snapshot-intake-journals", "capture-fenced-intake", "sign-client-completion"):
            from sova.qualification.client_completion_runtime import IntakeEvidenceRefusal

            try:
                result = intake_evidence_command(args)
            except IntakeEvidenceRefusal as exc:
                print(f"Qualification measurement input is invalid or unavailable [{exc.reason}]", file=sys.stderr)
                return 2
            print(json.dumps(result, sort_keys=True, allow_nan=False))
            return 0 if result.get("verification_result", "pass") == "pass" else 3
        if args.command == "post-change-slo":
            _, artifact = read_service_level(args, now=datetime.now(UTC))
            summary = {"artifact": artifact, "signed": False, "authorizes_execution": False}
            print(json.dumps(summary, ensure_ascii=False, sort_keys=True, allow_nan=False))
            return 0
        if args.command in ("measure-azure-blob-parity", "sign-azure-blob-parity"):
            from sova.domain import azure_blob_parity
            from sova.qualification.azure_blob_parity import capture as measure_blob, read as read_blob

            now = datetime.now(UTC)
            reference, contract, program = enrolled_program(args, now=now)
            if args.command == "measure-azure-blob-parity":
                summary = measure_blob(args, reference, contract, program)
            else:
                artifact, expiry = read_blob(args, reference, contract, program, now=now)
                summary = sign_program_artifact(args, program, artifact, channel=azure_blob_parity,
                    observed_at=artifact["observation"]["observed_at"], expires=expiry, now=now)
            print(json.dumps(summary, ensure_ascii=False, sort_keys=True, allow_nan=False))
            return 0
        if args.command in ("measure-azure-vault-parity", "sign-azure-vault-parity"):
            from sova.domain import azure_vault_parity
            from sova.qualification import azure_vault_parity as vault_report

            now = datetime.now(UTC)
            reference, contract, program = enrolled_program(args, now=now)
            if args.command == "measure-azure-vault-parity":
                summary = vault_report.capture(args, reference, contract, program)
            else:
                artifact, expiry = vault_report.read(args, reference, contract, program, now=now)
                summary = sign_program_artifact(args, program, artifact, channel=azure_vault_parity,
                    observed_at=artifact["observation"]["observed_at"], expires=expiry, now=now)
            print(json.dumps(summary, ensure_ascii=False, sort_keys=True, allow_nan=False))
            return 0
        if args.command in ("ai-dispatch-request-ids", "sign-ai-dispatch-receipts"):
            from sova.domain import ai_dispatch_evidence
            from sova.qualification.ai_dispatch_receipts import policy_for, read as read_ai_receipts

            now = datetime.now(UTC)
            reference, contract, program = enrolled_program(args, now=now)
            if args.command == "ai-dispatch-request-ids":
                policy = policy_for(contract, program)
                summary = {"run_id": reference.run_id, "environment_id": program.target_scope.environment_id,
                           "endpoint_id": policy["endpoint_id"], "request_ids": ai_dispatch_evidence.request_ids(program, policy),
                           "authorizes_execution": False}
            else:
                artifact, expiry = read_ai_receipts(args, reference, contract, program, now=now)
                summary = sign_program_artifact(args, program, artifact, channel=ai_dispatch_evidence,
                    observed_at=artifact["observation"]["last_validated_at"], expires=expiry, now=now)
            print(json.dumps(summary, ensure_ascii=False, sort_keys=True, allow_nan=False))
            return 0
        if args.command == "sign-ai-quality-evidence":
            from sova.domain import ai_quality_evidence
            from sova.domain.contracts import ContractError
            from sova.domain.evidence import VerificationResult
            from sova.qualification.ai_dispatch_receipts import read_quality

            now = datetime.now(UTC)
            reference, contract, program = enrolled_program(args, now=now)
            artifact, observed, expires, result = read_quality(args, reference, contract, program, now=now)
            if result == VerificationResult.FAIL and not args.record_failure:
                raise ContractError("The enrolled model quality failed its bounds. Use --record-failure to sign the failed assessment")
            summary = sign_program_artifact(args, program, artifact, channel=ai_quality_evidence,
                observed_at=observed.isoformat(), expires=expires, now=now, result=result)
            print(json.dumps(summary | {"verification_result": result.value}, ensure_ascii=False, sort_keys=True, allow_nan=False))
            return 0
        if args.command in ("sign-harbor-runtime-observation", "sign-harbor-kubernetes-runtime"):
            from sova.domain import harbor_runtime_evidence
            from sova.qualification.harbor_runtime_report import read, read_kubernetes_snapshot

            now = datetime.now(UTC)
            reference, contract, program = enrolled_program(args, now=now)
            read_report = read_kubernetes_snapshot if args.command == "sign-harbor-kubernetes-runtime" else read
            artifact, observed, expires = read_report(args, reference, contract, program, now=now)
            summary = sign_program_artifact(args, program, artifact, channel=harbor_runtime_evidence,
                observed_at=observed.isoformat(), expires=expires, now=now)
            print(json.dumps(summary, ensure_ascii=False, sort_keys=True, allow_nan=False))
            return 0
        if args.command == "sign-priced-comparison":
            from sova.domain import priced_comparison
            from sova.qualification.priced_comparison import read as read_priced_comparison

            now = datetime.now(UTC)
            reference, contract, program = enrolled_program(args, now=now)
            artifact, expires = read_priced_comparison(args, reference, contract, program, now=now)
            summary = sign_program_artifact(args, program, artifact, channel=priced_comparison,
                observed_at=now.isoformat(), expires=expires, now=now)
            print(json.dumps(summary, ensure_ascii=False, sort_keys=True, allow_nan=False))
            return 0
        if args.command == "sign-audit-continuity":
            from sova.domain import audit_continuity
            from sova.qualification.audit_continuity import read as read_audit_continuity

            now = datetime.now(UTC)
            reference, contract, program = enrolled_program(args, now=now)
            artifact, observed, expires = read_audit_continuity(args, reference, contract, program, now=now)
            summary = sign_program_artifact(args, program, artifact, channel=audit_continuity,
                observed_at=observed.isoformat(), expires=expires, now=now)
            print(json.dumps(summary, ensure_ascii=False, sort_keys=True, allow_nan=False))
            return 0
        if args.command == "measure-slo-window":
            observed = capture_service_level_window(args, now=datetime.now(UTC))
            print(json.dumps(observed, ensure_ascii=False, sort_keys=True, allow_nan=False))
            return 0
        if args.command == "retained-restore-observation":
            _, artifact, expiry = read_retained_restore(args, now=datetime.now(UTC))
            summary = {"artifact": artifact, "valid_until": expiry.isoformat(), "signed": False, "authorizes_execution": False}
            print(json.dumps(summary, ensure_ascii=False, sort_keys=True, allow_nan=False))
            return 0
        if args.command == "sign-retained-restore-observation":
            signed = sign_retained_restore(args, now=datetime.now(UTC))
            print(json.dumps(signed, ensure_ascii=False, sort_keys=True, allow_nan=False))
            return 0
        if args.command == "sign-post-change-slo":
            signed = sign_service_level(args, now=datetime.now(UTC))
            print(json.dumps(signed, ensure_ascii=False, sort_keys=True, allow_nan=False))
            return 0
        if args.command == "measure-telemetry-window":
            result = capture_telemetry(args, now=datetime.now(UTC))
            print(json.dumps(result, sort_keys=True, allow_nan=False))
            return 0 if result["window"] is not None else 3
        if args.command == "sign-telemetry-window":
            signed = sign_telemetry(args, now=datetime.now(UTC))
            print(json.dumps(signed, sort_keys=True, allow_nan=False))
            return 0
        if args.command in ("measure-publish-telemetry-window", "publish-telemetry-window", "publish-observation"):
            receipt = deliver_observation(args, capture_window=args.command == "measure-publish-telemetry-window",
                                          telemetry_only=args.command != "publish-observation")
            print(json.dumps(receipt, sort_keys=True, allow_nan=False))
            return 0 if receipt["result"] == "pass" else 3
        with args.observation.open("rb") as f:
            raw = f.read(1_048_577)
        if len(raw) > 1_048_576:
            raise ValueError("Observation too large")
        observed = json.loads(raw, object_pairs_hook=_unique)
        journal = RequestJournal(args.journal)
        result = reconcile(journal.snapshot(), observed)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False))
        if result["data_integrity"] == "VIOLATION":
            return 2
        if (result["data_integrity"] != "SATISFIED" or not result["requests"]
                or any(r["resolution"] != "CONFIRMED" for r in result["requests"])):
            return 3
        return 0
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError):
        # Local file/SQL errors can contain private paths or injected values.
        print("Qualification measurement input is invalid or unavailable", file=sys.stderr)
        return 2
    finally:
        if journal is not None:
            journal.close()


if __name__ == "__main__":
    raise SystemExit(main())
