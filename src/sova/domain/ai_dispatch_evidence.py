"""Verify redacted AI dispatch receipts for one registered migration run."""

from datetime import datetime, timedelta
from hashlib import sha256

from sova.domain.contracts import ContractError, canonical_json, digest, identifier, utc
from sova.domain.evidence import VerificationResult


POLICY_FIELD = "ai_dispatch_evidence"
OBLIGATION = "ai_residency:approved-dispatch"
VERIFIER = "ai-approved-dispatch-v1"
METHOD = "run_bound_ai_provider_attempts_v1"
MAX_SAMPLES = 64
_POLICY = {"endpoint_id", "policy_digest", "deployment_revision", "samples", "max_age_seconds"}
_RECEIPT = {"request_id", "environment_id", "endpoint_id", "reserved_at", "validated_at", "policy_digest",
            "deployment_revision", "reserved_output_tokens", "reserved_input_bytes", "provider_attempt_authorized_at",
            "state", "delivery_confirmed"}
_SUMMARY = {"method", "endpoint_id", "policy_digest", "deployment_revision", "verified_requests",
            "first_reserved_at", "last_validated_at", "receipt_set_sha256"}


def check_policy(policy):
    if type(policy) is not dict or set(policy) != _POLICY:
        raise ContractError("Exact AI dispatch evidence policy required")
    identifier(policy["endpoint_id"], "AI endpoint", limit=128)
    digest(policy["policy_digest"])
    digest(policy["deployment_revision"])
    if (type(policy["samples"]) is not int or not 1 <= policy["samples"] <= MAX_SAMPLES
            or type(policy["max_age_seconds"]) is not int or not 30 <= policy["max_age_seconds"] <= 1800):
        raise ContractError("AI dispatch sample size or evidence lifetime is outside its bound")


def request_ids(program, policy):
    check_policy(policy)
    if program.run_digest is None:
        raise ContractError("Independent AI receipts require an exact migration run")
    prefix = f"sova-check-{program.fingerprint}-"
    return tuple(f"{prefix}{slot:02d}" for slot in range(policy["samples"]))


def _time(value):
    if type(value) is not str or len(value) > 40:
        raise ContractError("AI dispatch receipt has no exact observation time")
    try:
        return utc(datetime.fromisoformat(value))
    except ValueError as error:
        raise ContractError("Invalid AI dispatch receipt timestamp") from error


def summarize_receipts(receipts, program, policy):
    ids = request_ids(program, policy)
    if type(receipts) not in (list, tuple) or len(receipts) != len(ids):
        raise ContractError("Every registered AI probe request needs one current receipt")
    ordered, starts, ends = {}, [], []
    for row in receipts:
        if (type(row) is not dict or set(row) != _RECEIPT or type(row["request_id"]) is not str
                or row["request_id"] not in ids or row["request_id"] in ordered
                or row["environment_id"] != program.target_scope.environment_id
                or any(row[key] != policy[key] for key in ("endpoint_id", "policy_digest", "deployment_revision"))
                or row["state"] != "validated" or row["delivery_confirmed"] is not False
                or type(row["reserved_output_tokens"]) is not int or not 1 <= row["reserved_output_tokens"] <= 512
                or type(row["reserved_input_bytes"]) is not int or not 1 <= row["reserved_input_bytes"] <= 262144):
            raise ContractError("AI receipt differs from the enrolled target deployment or validation scope")
        opened, attempted, validated = (_time(row[key]) for key in ("reserved_at", "provider_attempt_authorized_at", "validated_at"))
        if not program.issued_at <= opened <= attempted <= validated < program.valid_until:
            raise ContractError("AI reservation and provider attempt must precede validation within this run")
        ordered[row["request_id"]] = row
        starts.append(opened)
        ends.append(validated)
    receipt_set = {"version": 1, "receipts": [ordered[key] for key in ids]}
    return {"method": METHOD, "endpoint_id": policy["endpoint_id"], "policy_digest": policy["policy_digest"],
            "deployment_revision": policy["deployment_revision"], "verified_requests": len(ids),
            "first_reserved_at": min(starts).isoformat(), "last_validated_at": max(ends).isoformat(),
            "receipt_set_sha256": sha256(canonical_json(receipt_set, limit=65536).encode()).hexdigest()}


def expiry(summary, program, policy):
    return min(program.valid_until, _time(summary["first_reserved_at"]) + timedelta(seconds=policy["max_age_seconds"]))


def check_observation(observation, policy, program, *, observed_at, valid_until, captured_after=None):
    check_policy(policy)
    if (type(observation) is not dict or set(observation) != _SUMMARY or program.run_digest is None
            or observation["method"] != METHOD
            or any(observation[key] != policy[key] for key in ("endpoint_id", "policy_digest", "deployment_revision"))
            or type(observation["verified_requests"]) is not int or observation["verified_requests"] != policy["samples"]):
        raise ContractError("AI dispatch summary differs from the enrolled run and policy")
    digest(observation["receipt_set_sha256"])
    first, latest = (_time(observation[key]) for key in ("first_reserved_at", "last_validated_at"))
    if (not program.issued_at <= first <= latest == utc(observed_at) < utc(valid_until) <= expiry(observation, program, policy)
            or (captured_after is not None and first <= captured_after)):
        raise ContractError("AI dispatch evidence is outside its authenticated current window")


def applies(record, operations):
    return (POLICY_FIELD in operations and record.obligation_id == OBLIGATION
            and record.verifier_version == VERIFIER and record.result == VerificationResult.PASS)
