"""Collect and reconcile two private Prometheus observations for a migration run."""

from datetime import datetime, timedelta
from hashlib import sha256
from time import sleep

from sova.domain import telemetry_window
from sova.domain.contracts import ContractError, canonical_json, utc
from sova.service.prometheus_samples import read_prometheus_samples


def capture(program, policy, backend, *, clock):
    telemetry_window.check_policy(policy)
    bindings = {}
    for scope in (program.source_scope, program.target_scope):
        registered = policy["environments"].get(scope.environment_id)
        if registered is None:
            raise ContractError("Missing telemetry registration for a program environment")
        bindings[scope] = (registered["deployment_digest"], program.valid_until, registered["health_route"])
    first = read_prometheus_samples(backend, bindings, clock=clock)
    if utc(clock()) >= program.valid_until:
        raise ContractError("The migration program expired while reading the telemetry baseline")
    sleep(policy["window_seconds"])
    return first, read_prometheus_samples(backend, bindings, clock=clock)


def _frame_times(frame):
    if (type(frame) is not dict or set(frame) != {
        "source", "authorizes_execution", "observed_at", "valid_until", "workloads",
    } or frame["source"] != "prometheus_sampled_http" or frame["authorizes_execution"] is not False
            or type(frame["workloads"]) is not list):
        raise ContractError("Typed telemetry frame required")
    observed = utc(datetime.fromisoformat(frame["observed_at"]))
    expires = utc(datetime.fromisoformat(frame["valid_until"]))
    if not observed < expires <= observed + timedelta(seconds=20):
        raise ContractError("Telemetry observation lost freshness")
    return observed, expires


def current_frame_window(program, policy, first, last, *, clock):
    start, _ = _frame_times(first)
    end, expiry = _frame_times(last)
    expiry = min(expiry, program.valid_until)
    if (not program.issued_at <= start < end <= utc(clock()) < expiry
            or not timedelta(seconds=policy["window_seconds"]) <= end - start <= timedelta(seconds=30)):
        raise ContractError("The retained telemetry window is no longer current for the enrolled run")
    return start, end, expiry


def _counts(frame, bindings):
    if len(frame["workloads"]) != len(bindings):
        raise ContractError("Two registered workload observations required")
    counts = {}
    for row in frame["workloads"]:
        if (type(row) is not dict or set(row) - {"query_route"} != {
            "environment_id", "resource_id", "deployment_digest", "status", "counts", "alerts",
        } or row["status"] != "observed" or row.get("query_route") not in (None, "fallback")
                or row["alerts"] != {"evaluation": "observed", "active": []}):
            raise ContractError("All scoped counters and alert evaluations must be current")
        key = (row["environment_id"], row["resource_id"], row["deployment_digest"])
        if key not in bindings or key in counts or type(row["counts"]) is not list or not 1 <= len(row["counts"]) <= 16:
            raise ContractError("Telemetry sample scope, deployment or count differs")
        statuses = {}
        for sample in row["counts"]:
            if type(sample) is not dict or set(sample) != {"http_status", "sampled_count"}:
                raise ContractError("Exact counter recording required")
            status, count = sample["http_status"], sample["sampled_count"]
            if (type(status) is not int or not 100 <= status <= 599 or status in statuses
                    or type(count) is not int or not 0 <= count < 10**12):
                raise ContractError("Invalid or ambiguous HTTP counter")
            statuses[status] = count
        counts[key] = (statuses, row.get("query_route"))
    return counts


def reconcile(program, policy, first, last, *, clock):
    telemetry_window.check_policy(policy)
    scopes = (program.source_scope, program.target_scope)
    if any(scope.environment_id not in policy["environments"] for scope in scopes):
        raise ContractError("Missing telemetry registration for a program environment")
    bindings = {(scope.environment_id, scope.resource_id, policy["environments"][scope.environment_id]["deployment_digest"])
                for scope in scopes}
    start, end, expiry = current_frame_window(program, policy, first, last, clock=clock)
    initial, latest = _counts(first, bindings), _counts(last, bindings)
    if len({route for _, route in (*initial.values(), *latest.values())}) != 1:
        raise ContractError("A telemetry window must use the same registered query route")
    rows = []
    for environment, resource, revision in sorted(bindings):
        key = environment, resource, revision
        before, _ = initial[key]
        after, _ = latest[key]
        if not before.keys() <= after.keys():
            raise ContractError("The sampled counter series changed during the telemetry window")
        changes = {status: count - before.get(status, 0) for status, count in after.items()}
        if any(change < 0 for change in changes.values()):
            raise ContractError("A reset sampled counter cannot qualify the telemetry window")
        rows.append({"environment_id": environment, "resource_id": resource, "deployment_digest": revision,
                     "successes": sum(count for status, count in changes.items() if 200 <= status < 300),
                     "server_errors": sum(count for status, count in changes.items() if status >= 500)})
    measured = {"method": telemetry_window.METHOD, "backend_sha256": policy["backend_sha256"],
                "first_frame_sha256": sha256(canonical_json(first).encode()).hexdigest(),
                "last_frame_sha256": sha256(canonical_json(last).encode()).hexdigest(),
                "from_at": start.isoformat(), "to_at": end.isoformat(), "valid_until": expiry.isoformat(),
                "rows": rows}
    telemetry_window.check_observation(measured, policy, program, observed_at=end, valid_until=expiry)
    return measured, end, expiry
