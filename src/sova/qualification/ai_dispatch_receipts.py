"""Build a program observation from a private set of AI auditor receipts."""

from datetime import datetime
from hashlib import sha256

from sova.adapters.kubernetes.https import private_text
from sova.domain import ai_dispatch_evidence, ai_quality_evidence
from sova.domain.contracts import ContractError, digest, utc
from sova.domain.json_documents import json_document
from sova.domain.migration_program import bind_program_observation, require_program_policy_channels


def policy_for(contract, program):
    spec = contract.document["spec"]
    policy = spec["operations"].get(ai_dispatch_evidence.POLICY_FIELD)
    if policy is None:
        raise ContractError("Registered AI dispatch evidence policy required")
    require_program_policy_channels(program, spec)
    return policy


def read_receipts(args, reference):
    raw = private_text(args.ai_receipts, limit=65536)
    if sha256(raw.encode()).hexdigest() != digest(args.ai_receipts_sha256):
        raise ContractError("AI auditor receipts differ from their pinned digest")
    report = json_document(raw, 65536)
    if (type(report) is not dict or set(report) != {"version", "reference", "receipts"}
            or type(report["version"]) is not int or report["version"] != 1 or report["reference"] != reference.document):
        raise ContractError("AI auditor receipts do not belong to the enrolled migration run")
    return report["receipts"]


def read(args, reference, contract, program, *, now):
    policy = policy_for(contract, program)
    summary = ai_dispatch_evidence.summarize_receipts(read_receipts(args, reference), program, policy)
    expiry = ai_dispatch_evidence.expiry(summary, program, policy)
    observed = utc(datetime.fromisoformat(summary["last_validated_at"]))
    if not observed <= now < expiry:
        raise ContractError("AI dispatch evidence is outside its publication window")
    return bind_program_observation(program, contract.fingerprint, ai_dispatch_evidence.OBLIGATION, summary,
                                    run=reference.run), expiry


def read_quality(args, reference, contract, program, *, now):
    dispatch = policy_for(contract, program)
    policy = contract.document["spec"]["operations"].get(ai_quality_evidence.POLICY_FIELD)
    if policy is None:
        raise ContractError("Registered AI quality evidence policy required")
    raw = private_text(args.quality_report, limit=65536)
    if sha256(raw.encode()).hexdigest() != digest(args.quality_report_sha256):
        raise ContractError("AI quality results differ from their pinned digest")
    report = json_document(raw, 65536)
    if (type(report) is not dict or set(report) != {"version", "reference", "outcomes"}
            or type(report["version"]) is not int or report["version"] != 1 or report["reference"] != reference.document):
        raise ContractError("AI quality outcomes do not belong to the enrolled migration run")
    manifest = json_document(private_text(args.quality_suite, limit=65536), 65536)
    assessment = ai_quality_evidence.summarize(program, policy, dispatch, manifest, read_receipts(args, reference), report["outcomes"])
    observed = utc(datetime.fromisoformat(assessment["dispatch"]["last_validated_at"]))
    expiry = ai_dispatch_evidence.expiry(assessment["dispatch"], program, dispatch)
    if not observed <= now < expiry:
        raise ContractError("AI quality evidence is outside its publication window")
    result = ai_quality_evidence.verdict(assessment, policy, dispatch, program, observed_at=observed, valid_until=expiry)
    return bind_program_observation(program, contract.fingerprint, ai_quality_evidence.OBLIGATION, assessment,
                                    run=reference.run), observed, expiry, result
