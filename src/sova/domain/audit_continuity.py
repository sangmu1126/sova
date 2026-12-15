"""Keep the migration's audit comparison within its registered application and run."""

from datetime import datetime, timedelta

from sova.domain.contracts import ContractError, digest, identifier, utc
from sova.domain.evidence import VerificationResult


POLICY_FIELD = "audit_continuity"
OBLIGATION = "destination:audit-continuity"
VERIFIER = "destination-audit-continuity-v1"
METHOD = "run_bound_lifecycle_audit_comparison_v1"
POLICY_FIELDS = {"baseline_sha256", "stream_id", "minimum_records", "maximum_age_seconds"}
REPORT_FIELDS = {
    "method", "baseline_sha256", "candidate_sha256", "report_sha256", "stream_id",
    "environment_id", "resource_id", "baseline_observed_at", "candidate_observed_at",
    "matched_records", "new_records", "missing_records", "changed_records", "provider_coverage",
}


def check_policy(policy):
    if type(policy) is not dict or policy.keys() != POLICY_FIELDS:
        raise ContractError("Exact lifecycle audit baseline, stream, record minimum and lifetime required")
    digest(policy["baseline_sha256"])
    identifier(policy["stream_id"], "audit stream")
    for key, minimum, maximum in (("minimum_records", 1, 4096), ("maximum_age_seconds", 15, 3600)):
        if type(policy[key]) is not int or not minimum <= policy[key] <= maximum:
            raise ContractError("Lifecycle audit record or lifetime limit is outside its supported bounds")


def applies(record, operations):
    return (POLICY_FIELD in operations and record.obligation_id == OBLIGATION
            and record.verifier_version == VERIFIER and record.result == VerificationResult.PASS)


def _time(value):
    if type(value) is not str or not 1 <= len(value) <= 40:
        raise ContractError("Exact lifecycle audit observation timestamp required")
    try:
        return utc(datetime.fromisoformat(value))
    except ValueError as error:
        raise ContractError("Exact lifecycle audit observation timestamp required") from error


def check_observation(observation, policy, program, *, observed_at, valid_until, captured_after=None):
    check_policy(policy)
    target = program.target_scope
    if (type(observation) is not dict or observation.keys() != REPORT_FIELDS
            or observation["method"] != METHOD or program.run_digest is None
            or observation["provider_coverage"] != "UNKNOWN"
            or (observation["environment_id"], observation["resource_id"]) != (target.environment_id, target.resource_id)
            or any(observation[key] != policy[key] for key in ("baseline_sha256", "stream_id"))):
        raise ContractError("Lifecycle audit comparison differs from the enrolled target, stream or baseline")
    for field in ("candidate_sha256", "report_sha256"):
        digest(observation[field])
    for field, minimum, maximum in (("matched_records", policy["minimum_records"], 4096), ("new_records", 0, 4096),
                                    ("missing_records", 0, 0), ("changed_records", 0, 0)):
        if type(observation[field]) is not int or not minimum <= observation[field] <= maximum:
            raise ContractError("Every required baseline audit record must be unchanged in the later snapshot")
    baseline, candidate = (_time(observation[field]) for field in ("baseline_observed_at", "candidate_observed_at"))
    expires = candidate + timedelta(seconds=policy["maximum_age_seconds"])
    if (observation["baseline_sha256"] == observation["candidate_sha256"]
            or not baseline <= program.issued_at < candidate <= observed_at < valid_until
            <= min(program.valid_until, expires)
            or observation["matched_records"] + observation["new_records"] > 4096):
        raise ContractError("Lifecycle audit evidence requires distinct snapshots and a current destination observation")
    if captured_after is not None and candidate <= utc(captured_after):
        raise ContractError("Destination audit observation must follow the latest security hold release")
