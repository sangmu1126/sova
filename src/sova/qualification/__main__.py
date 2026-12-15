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


def service_level_artifact(args, *, now):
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
    return {"artifact": artifact, "signed": False, "authorizes_execution": False}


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


def sign_retained_restore(args, *, now):
    from uuid import uuid4

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from sova.adapters.ed25519_evidence import Ed25519EvidenceSigner
    from sova.adapters.kubernetes.https import private_text
    from sova.adapters.local_output import new_owned_output
    from sova.domain import retained_restore
    from sova.domain.contracts import ContractError, canonical_json, utc
    from sova.domain.evidence import EvidenceRecord, VerificationResult

    program, artifact, expiry = read_retained_restore(args, now=now)
    obligation = next((item.obligation for item in program.requirements
                       if item.obligation.obligation_id == retained_restore.OBLIGATION), None)
    if (obligation is None or obligation.verifier_version != retained_restore.VERIFIER
            or obligation.scope != program.target_scope
            or dict(program.verifier_issuers).get(obligation.verifier_version) != args.issuer
            or not 1 <= args.valid_minutes <= 60):
        raise ContractError("Independent issuer, target restore channel and bounded validity required")
    observed = utc(datetime.fromisoformat(artifact["observation"]["verified_at"]))
    valid_until = min(expiry, observed + timedelta(minutes=args.valid_minutes))
    if now >= valid_until:
        raise ContractError("Measured restore is outside the verifier's allowed lifetime")
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(private_text(args.key_file, limit=128).strip()))
    signer = Ed25519EvidenceSigner(key, issuer_id=args.issuer, key_id=args.key_id)
    fingerprint = sha256(canonical_json(artifact, limit=65536).encode()).hexdigest()
    record = EvidenceRecord("restore-" + uuid4().hex, obligation.obligation_id, obligation.scope, program.revisions,
                            obligation.verifier_version, observed, valid_until, VerificationResult.PASS,
                            retained_restore.METHOD, fingerprint)
    signed = {"envelope": signer.sign(record, issued_at=now).document, "artifact": artifact}
    with new_owned_output(args.output, label="Signed restore observation") as output:
        output.write((canonical_json(signed, limit=131072) + "\n").encode())
    return {"evidence_id": record.evidence_id, "artifact_sha256": fingerprint, "valid_until": valid_until.isoformat(),
            "signed": True, "authorizes_execution": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Order-result measurement, not a production qualification")
    sub = parser.add_subparsers(dest="command", required=True)
    report = sub.add_parser("reconcile")
    report.add_argument("--journal", type=Path, required=True)
    report.add_argument("--observation", type=Path, required=True)
    slo = sub.add_parser("post-change-slo", help="Prepare an unsigned observation from two pinned private request reports")
    capture = sub.add_parser("measure-slo-window", help="Record one registered HTTPS measurement window")
    restore = sub.add_parser("retained-restore-observation", help="Prepare an unsigned observation for a pinned restore report")
    signed_restore = sub.add_parser("sign-retained-restore-observation", help="Sign a pinned restore report offline")
    for field in ("program", "contract", "run-binding"):
        for input_parser in (slo, capture, restore, signed_restore):
            input_parser.add_argument("--" + field, type=Path, required=True)
    for restore_parser in (restore, signed_restore):
        restore_parser.add_argument("--restore-report", type=Path, required=True)
        restore_parser.add_argument("--restore-report-sha256", required=True)
    signed_restore.add_argument("--key-file", type=Path, required=True)
    signed_restore.add_argument("--issuer", required=True)
    signed_restore.add_argument("--key-id", required=True)
    signed_restore.add_argument("--valid-minutes", type=int, default=30)
    signed_restore.add_argument("--output", type=Path, required=True)
    for field in ("source-report", "target-report"):
        slo.add_argument("--" + field, type=Path, required=True)
    for phase in ("source", "target"):
        slo.add_argument("--" + phase + "-report-sha256", required=True)
    for field in ("probe", "ca-file", "output"):
        capture.add_argument("--" + field, type=Path, required=True)
    capture.add_argument("--bearer-token-file", type=Path)
    capture.add_argument("--side", choices=("source", "target"), required=True)
    capture.add_argument("--requests", type=int, required=True)
    args = parser.parse_args(argv)
    journal = None
    try:
        if args.command == "post-change-slo":
            artifact = service_level_artifact(args, now=datetime.now(UTC))
            print(json.dumps(artifact, ensure_ascii=False, sort_keys=True, allow_nan=False))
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
