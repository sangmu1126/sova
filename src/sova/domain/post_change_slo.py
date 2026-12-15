"""Check independently measured traffic, errors and latency around a cutover."""

from datetime import datetime, timedelta

from sova.domain.contracts import ContractError, digest, identifier, utc
from sova.domain.evidence import VerificationResult


VERIFIER = "post-change-slo-v1"
OBLIGATION = "cost_observability:post-change-slo"
METHOD = "request_slo_windows_v2"
PPM = 1_000_000
MAX_REQUESTS = 1_000_000_000
CONCURRENCY_FIELD = "maximum_concurrency"


def check_policy(policy):
    bounds = {
        "window_seconds": (10, 86400),
        "minimum_requests": (1, MAX_REQUESTS),
        "latency_ms": (1, 300_000),
        "maximum_error_ppm": (0, PPM),
        "minimum_within_latency_ppm": (1, PPM),
        "maximum_traffic_drop_ppm": (0, PPM - 1),
    }
    if type(policy) is not dict or set(policy) - {CONCURRENCY_FIELD} != {"probe_sha256", *bounds}:
        raise ContractError("Exact post-change SLO policy required")
    if CONCURRENCY_FIELD in policy and (type(policy[CONCURRENCY_FIELD]) is not int or not 1 <= policy[CONCURRENCY_FIELD] <= 16):
        raise ContractError("Post-change SLO concurrency must be between one and sixteen")
    digest(policy["probe_sha256"])
    for key, (lower, upper) in bounds.items():
        if type(policy[key]) is not int or not lower <= policy[key] <= upper:
            raise ContractError(f"Post-change SLO policy field is outside its allowed range: {key}")


def _window(row, policy, environment):
    parallel = {"peak_in_flight"} if CONCURRENCY_FIELD in policy else set()
    if type(row) is not dict or set(row) != {
        "environment_id", "started_at", "ended_at", "requests", "errors", "within_latency", "report_sha256", *parallel,
    } or identifier(row["environment_id"]) != environment:
        raise ContractError("Post-change SLO measurement window has the wrong environment or fields")
    if (type(row["started_at"]) is not str or type(row["ended_at"]) is not str
            or len(row["started_at"]) > 40 or len(row["ended_at"]) > 40):
        raise ContractError("Bounded timezone-aware SLO timestamps required")
    try:
        start, end = (utc(datetime.fromisoformat(row[key])) for key in ("started_at", "ended_at"))
    except ValueError as error:
        raise ContractError("Invalid SLO measurement window timestamps") from error
    count, errors, fast = (row[key] for key in ("requests", "errors", "within_latency"))
    if (any(type(value) is not int for value in (count, errors, fast))
            or not 0 <= errors <= count <= MAX_REQUESTS or not 0 <= fast <= count - errors
            or count < policy["minimum_requests"] or end - start != timedelta(seconds=policy["window_seconds"])):
        raise ContractError("Post-change SLO window count or duration is outside its policy")
    if parallel and (type(row["peak_in_flight"]) is not int or not 1 <= row["peak_in_flight"] <= min(count, policy[CONCURRENCY_FIELD])):
        raise ContractError("SLO window exceeded its registered concurrency")
    digest(row["report_sha256"])
    return start, end


def check_observation(observation, policy, *, source_environment, target_environment, program_issued_at, observed_at):
    """Validate a PASS result with exact integer ratios and two separate raw reports."""
    check_policy(policy)
    concurrency = {CONCURRENCY_FIELD} if CONCURRENCY_FIELD in policy else set()
    if (type(observation) is not dict or set(observation) != {"method", "probe_sha256", "latency_ms", "before", "after", *concurrency}
            or observation["method"] != METHOD or observation["probe_sha256"] != policy["probe_sha256"]
            or type(observation["latency_ms"]) is not int or observation["latency_ms"] != policy["latency_ms"]):
        raise ContractError("Post-change SLO observation differs from the registered probe")
    if concurrency and (type(observation[CONCURRENCY_FIELD]) is not int or observation[CONCURRENCY_FIELD] != policy[CONCURRENCY_FIELD]):
        raise ContractError("Post-change SLO observation differs from the registered concurrency")
    before, after = observation["before"], observation["after"]
    before_start, before_end = _window(before, policy, source_environment)
    after_start, after_end = _window(after, policy, target_environment)
    if (not utc(program_issued_at) <= before_start < before_end <= after_start < after_end <= utc(observed_at)
            or before["report_sha256"] == after["report_sha256"]):
        raise ContractError("Independent SLO windows must be ordered and complete")
    if (after["errors"] * PPM > after["requests"] * policy["maximum_error_ppm"]
            or after["within_latency"] * PPM < after["requests"] * policy["minimum_within_latency_ppm"]
            or after["requests"] * PPM < before["requests"] * (PPM - policy["maximum_traffic_drop_ppm"])):
        raise ContractError("Target traffic, errors or latency do not meet the registered SLO")


def applies(record, availability):
    return (availability is not None and "post_change_slo" in availability and record.obligation_id == OBLIGATION
            and record.verifier_version == VERIFIER and record.result == VerificationResult.PASS)


def require_bound_observation(record, program, availability, observation):
    if program.run_digest is None:
        raise ContractError("Post-change SLO evidence must belong to an exact migration run")
    check_observation(observation, availability["post_change_slo"],
                      source_environment=program.source_scope.environment_id,
                      target_environment=program.target_scope.environment_id,
                      program_issued_at=program.issued_at, observed_at=record.observed_at)


def brackets_cutover(observation, cutover_at, *, pause_at=None):
    baseline_cutoff = cutover_at if pause_at is None else pause_at
    return (utc(datetime.fromisoformat(observation["before"]["ended_at"])) <= baseline_cutoff <= cutover_at
            <= utc(datetime.fromisoformat(observation["after"]["started_at"])))


def captured_after_release(observation, released_at):
    return released_at is None or utc(datetime.fromisoformat(observation["after"]["started_at"])) > released_at
