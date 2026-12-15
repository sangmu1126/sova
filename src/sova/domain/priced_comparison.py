"""Scope a comparable cost estimate to one independently verified migration."""

from datetime import datetime
from decimal import Decimal
from hashlib import sha256
import re

from sova.domain.contracts import ContractError, canonical_json, digest, utc
from sova.domain.evidence import VerificationResult


POLICY_FIELD = "priced_comparison"
REQUIREMENT = "priced-comparison"
OBLIGATION = "cost_observability:" + REQUIREMENT
VERIFIER = "priced-comparison-v1"
METHOD = "run_bound_priced_comparison_v1"
POLICY_FIELDS = frozenset({"record_sha256", "currency", "horizon_hours"})
OBSERVATION_FIELDS = POLICY_FIELDS | {
    "method", "workload_sha256", "slo_sha256", "source_resource_id", "target_resource_id",
    "period_hours", "estimate_valid_until",
}


def _hours(value):
    if (type(value) is not str or not re.fullmatch(r"(?:0|[1-9][0-9]{0,3})(?:\.[0-9]{1,8})?", value)
            or not 0 < Decimal(value) <= 8784):
        raise ContractError("A bounded positive estimate period or horizon is required")


def slo_fingerprint(availability):
    return sha256(canonical_json(availability, limit=65536).encode()).hexdigest()


def check_policy(policy, availability):
    if (type(policy) is not dict or policy.keys() != POLICY_FIELDS
            or type(policy["currency"]) is not str or not re.fullmatch(r"[A-Z]{3}", policy["currency"])):
        raise ContractError("Exact priced estimate digest, currency and horizon required")
    digest(policy["record_sha256"])
    _hours(policy["horizon_hours"])
    if "client_workload_profile" not in availability:
        raise ContractError("Priced comparison requires the registered client workload profile")


def applies(record, operations):
    return (POLICY_FIELD in operations and record.obligation_id == OBLIGATION
            and record.verifier_version == VERIFIER and record.result == VerificationResult.PASS)


def check_observation(observation, policy, program, availability, *, observed_at, valid_until, captured_after=None):
    check_policy(policy, availability)
    if (type(observation) is not dict or observation.keys() != OBSERVATION_FIELDS
            or observation["method"] != METHOD or program.run_digest is None
            or any(observation[key] != policy[key] for key in POLICY_FIELDS)
            or observation["workload_sha256"] != availability["client_workload_profile"]["sha256"]
            or observation["slo_sha256"] != slo_fingerprint(availability)
            or (observation["source_resource_id"], observation["target_resource_id"])
            != (program.source_scope.resource_id, program.target_scope.resource_id)):
        raise ContractError("Cost evidence differs from the enrolled quote, workload or migration scope")
    _hours(observation["period_hours"])
    deadline = observation["estimate_valid_until"]
    if type(deadline) is not str or not 1 <= len(deadline) <= 40:
        raise ContractError("A bounded estimate validity timestamp is required")
    try:
        expiry = utc(datetime.fromisoformat(deadline))
    except ValueError as error:
        raise ContractError("A bounded estimate validity timestamp is required") from error
    if not program.issued_at <= utc(observed_at) < utc(valid_until) <= min(program.valid_until, expiry):
        raise ContractError("Cost evidence may not outlive its program or underlying estimates")
    if captured_after is not None and utc(observed_at) <= utc(captured_after):
        raise ContractError("Priced comparison must be rechecked after the latest security hold release")
