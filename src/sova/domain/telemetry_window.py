"""Validate a short, same-run window of sampled workload telemetry."""

from datetime import datetime, timedelta

from sova.domain.contracts import ContractError, digest, identifier, utc
from sova.domain.evidence import VerificationResult
from sova.domain.telemetry import registered_health_route

POLICY_FIELD = "telemetry_window"
OBLIGATION = "cost_observability:current-window"
VERIFIER = "telemetry-window-freshness-v1"
METHOD = "registered_prometheus_http_window_v3"
MAX_COUNTER = 16 * 10**12
GAP_FIELD = "maximum_sample_gap_ms"
SUCCESS_ONLY_FIELD = "require_success_only"


class ObservedHTTPFailure(ContractError):
    """A validated interval contains HTTP results that violate the policy."""


def check_policy(value):
    if type(value) is not dict or set(value) - {GAP_FIELD, SUCCESS_ONLY_FIELD} != {
        "backend_sha256", "environments", "window_seconds", "minimum_successes",
    }:
        raise ContractError("Exact telemetry window policy required")
    digest(value["backend_sha256"])
    if (type(value["window_seconds"]) is not int or not 2 <= value["window_seconds"] <= 20
            or type(value["minimum_successes"]) is not int or not 1 <= value["minimum_successes"] <= MAX_COUNTER):
        raise ContractError("Invalid telemetry window duration or sample minimum")
    if GAP_FIELD in value and (type(value[GAP_FIELD]) is not int
            or not 100 <= value[GAP_FIELD] <= value["window_seconds"] * 1000):
        raise ContractError("Maximum sample gap must fit inside the registered telemetry window")
    if SUCCESS_ONLY_FIELD in value and value[SUCCESS_ONLY_FIELD] is not True:
        raise ContractError("The registered HTTP success-only condition must be enabled explicitly")
    environments = value["environments"]
    if type(environments) is not dict or not 2 <= len(environments) <= 16:
        raise ContractError("Bounded registered telemetry environments required")
    for name, entry in environments.items():
        identifier(name)
        if type(entry) is not dict or set(entry) != {"deployment_digest", "health_route"}:
            raise ContractError("Exact registered telemetry environment required")
        digest(entry["deployment_digest"])
        registered_health_route(entry["health_route"])


def _time(value):
    if type(value) is not str or len(value) > 40:
        raise ContractError("Bounded telemetry timestamp required")
    try:
        return utc(datetime.fromisoformat(value))
    except ValueError as error:
        raise ContractError("Invalid telemetry timestamp") from error


def check_observation(observation, policy, program, *, observed_at, valid_until):
    check_policy(policy)
    if (type(observation) is not dict or set(observation) != {
        "method", "backend_sha256", "first_frame_sha256", "last_frame_sha256", "from_at", "to_at", "valid_until", "rows",
    } or observation["method"] != METHOD or observation["backend_sha256"] != policy["backend_sha256"]):
        raise ContractError("Telemetry window differs from the registered backend")
    first = digest(observation["first_frame_sha256"])
    last = digest(observation["last_frame_sha256"])
    start, end, expiry = (_time(observation[field]) for field in ("from_at", "to_at", "valid_until"))
    duration = end - start
    if (first == last or not program.issued_at <= start < end <= utc(observed_at) < utc(valid_until) <= expiry
            or not timedelta(seconds=policy["window_seconds"]) <= duration <= timedelta(seconds=30)
            or expiry > min(end + timedelta(seconds=20), program.valid_until)):
        raise ContractError("Telemetry frames or their current verification window are invalid")
    scopes = {scope.environment_id: scope.resource_id for scope in (program.source_scope, program.target_scope)}
    if not scopes.keys() <= policy["environments"].keys():
        raise ContractError("Both program environments must be listed in the telemetry policy")
    rows = observation["rows"]
    if type(rows) is not list or len(rows) != len(scopes):
        raise ContractError("Both program environments require fresh telemetry")
    seen = set()
    gap_limit = policy.get(GAP_FIELD)
    gap_fields = {"counter_gap_ms", "alert_gap_ms"} if gap_limit is not None else set()
    status_fields = {"non_successes"} if SUCCESS_ONLY_FIELD in policy else set()
    http_failure = insufficient_traffic = False
    for row in rows:
        if type(row) is not dict or set(row) != {
            "environment_id", "resource_id", "deployment_digest", "successes", "server_errors", *gap_fields, *status_fields,
        }:
            raise ContractError("Invalid telemetry window row")
        environment = identifier(row["environment_id"])
        if (environment in seen or environment not in scopes or row["resource_id"] != scopes[environment]
                or row["deployment_digest"] != policy["environments"][environment]["deployment_digest"]
                or type(row["successes"]) is not int or not 0 <= row["successes"] <= MAX_COUNTER
                or type(row["server_errors"]) is not int or not 0 <= row["server_errors"] <= MAX_COUNTER):
            raise ContractError("Invalid telemetry scope or HTTP counter")
        if gap_limit is not None and any(
            type(row[field]) is not int or not 1 <= row[field] <= gap_limit for field in gap_fields
        ):
            raise ContractError("Observed metric or alert sample gap exceeds the registered bound")
        if status_fields and (type(row["non_successes"]) is not int
                or not row["server_errors"] <= row["non_successes"] <= MAX_COUNTER):
            raise ContractError("Invalid telemetry HTTP failure counter")
        http_failure |= row["server_errors"] > 0 or row.get("non_successes", 0) > 0
        insufficient_traffic |= row["successes"] < policy["minimum_successes"]
        seen.add(environment)
    if http_failure:
        raise ObservedHTTPFailure("Observed health requests outside HTTP 2xx block this window")
    if insufficient_traffic:
        raise ContractError("Fresh telemetry for the registered deployment did not meet its allowance")


def applies(record, availability):
    return (POLICY_FIELD in availability and record.obligation_id == OBLIGATION
            and record.verifier_version == VERIFIER and record.result == VerificationResult.PASS)


def require_bound_observation(record, program, availability, observation, *, captured_after):
    if program.run_digest is None:
        raise ContractError("Current telemetry must be captured for this migration run")
    check_observation(observation, availability[POLICY_FIELD], program,
                      observed_at=record.observed_at, valid_until=record.valid_until)
    if captured_after is not None and _time(observation["from_at"]) <= captured_after:
        raise ContractError("Current telemetry must be measured again after a hold")


def public_summary(observation, policy):
    summary = {"started_at": observation["from_at"], "ended_at": observation["to_at"],
               "minimum_successes": policy["minimum_successes"], "environments": [
                   {"environment_id": row["environment_id"], "sampled_successes": row["successes"]}
                   for row in observation["rows"]
               ]}
    if GAP_FIELD in policy:
        summary[GAP_FIELD] = policy[GAP_FIELD]
        for environment, row in zip(summary["environments"], observation["rows"], strict=True):
            environment.update(counter_gap_ms=row["counter_gap_ms"], alert_gap_ms=row["alert_gap_ms"])
    if SUCCESS_ONLY_FIELD in policy:
        summary[SUCCESS_ONLY_FIELD] = True
    return summary
