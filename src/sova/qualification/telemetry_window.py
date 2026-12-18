"""Collect and reconcile two private Prometheus observations for a migration run."""

from datetime import datetime, timedelta
from hashlib import sha256
from itertools import pairwise
from time import sleep as wait_for_ingestion
from time import sleep

from sova.domain import telemetry_window
from sova.domain.contracts import ContractError, canonical_json, utc
from sova.service.prometheus_samples import ATTACHMENT_ALERT, HEALTH_ALERTS, read_prometheus_samples


def _settled_frame(backend, bindings, *, clock, history_since=None):
    # A scrape can become visible after its timestamp. Preserve the intended
    # observation time and give boundary samples a bounded settling period.
    evaluation_time = utc(clock())
    wait_for_ingestion(1)
    return read_prometheus_samples(backend, bindings, clock=clock, history_since=history_since,
                                   evaluation_time=evaluation_time)


def capture(program, policy, backend, *, clock):
    telemetry_window.check_policy(policy)
    bindings = {}
    for scope in (program.source_scope, program.target_scope):
        registered = policy["environments"].get(scope.environment_id)
        if registered is None:
            raise ContractError("Missing telemetry registration for a program environment")
        bindings[scope] = (registered["deployment_digest"], program.valid_until, registered["health_route"])
    first = _settled_frame(backend, bindings, clock=clock)
    if utc(clock()) >= program.valid_until:
        raise ContractError("The migration program expired while reading the telemetry baseline")
    sleep(policy["window_seconds"])
    baseline, _ = _frame_times(first)
    return first, _settled_frame(backend, bindings, clock=clock, history_since=baseline)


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


def _alerts_clear(row, *, final):
    alerts = row["alerts"]
    if (type(alerts) is not dict or set(alerts) != {"evaluation", "active"}
            or alerts["evaluation"] != "observed" or type(alerts["active"]) is not list
            or len(alerts["active"]) > len(HEALTH_ALERTS) + 1
            or (final and type(row["alerts_clear_during_window"]) is not bool)):
        raise ContractError("A current alert evaluation is required")
    seen = set()
    for alert in alerts["active"]:
        if (type(alert) is not dict or set(alert) != {"name", "state"}
                or alert["name"] not in (*HEALTH_ALERTS, ATTACHMENT_ALERT)
                or alert["state"] not in ("pending", "firing") or alert["name"] in seen):
            raise ContractError("Invalid or ambiguous registered alert")
        seen.add(alert["name"])
    return not seen and (not final or row["alerts_clear_during_window"])


def _counts(frame, bindings, *, final=False):
    if len(frame["workloads"]) != len(bindings):
        raise ContractError("Two registered workload observations required")
    counts = {}
    alerts_clear = True
    for row in frame["workloads"]:
        fields = {"counter_history", "alerts_clear_during_window"} if final else set()
        optional = {"query_route", "history_gaps_ms"} if final else {"query_route"}
        if (type(row) is not dict or set(row) - optional != fields | {
            "environment_id", "resource_id", "deployment_digest", "status", "counts", "alerts",
        } or row["status"] != "observed" or row.get("query_route") not in (None, "fallback")):
            raise ContractError("All scoped counters and alert evaluations must be current")
        alerts_clear &= _alerts_clear(row, final=final)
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
        counts[key] = (statuses, row.get("query_route"), row.get("counter_history"), row.get("history_gaps_ms"))
    return counts, alerts_clear


def _counter_changes(before, after, history):
    if type(history) is not list or not 1 <= len(history) <= 16:
        raise ContractError("Retained samples must cover the counter window")
    changes = {}
    for item in history:
        if type(item) is not dict or set(item) != {"http_status", "sampled_counts"}:
            raise ContractError("Exact counter history required")
        status, counts = item["http_status"], item["sampled_counts"]
        if (type(status) is not int or status not in before or status not in after or status in changes
                or type(counts) is not list or not 2 <= len(counts) <= 256
                or any(type(count) is not int or not 0 <= count < 10**12 for count in counts)
                or (counts[0], counts[-1]) != (before[status], after[status])
                or any(right < left for left, right in pairwise(counts))):
            raise ContractError("A changed series or a reset counter cannot qualify the telemetry window")
        changes[status] = counts[-1] - counts[0]
    if changes.keys() != before.keys() or changes.keys() != after.keys():
        raise ContractError("Every sampled status requires a continuous counter history")
    return changes


def reconcile(program, policy, first, last, *, clock):
    telemetry_window.check_policy(policy)
    scopes = (program.source_scope, program.target_scope)
    if any(scope.environment_id not in policy["environments"] for scope in scopes):
        raise ContractError("Missing telemetry registration for a program environment")
    bindings = {(scope.environment_id, scope.resource_id, policy["environments"][scope.environment_id]["deployment_digest"])
                for scope in scopes}
    start, end, expiry = current_frame_window(program, policy, first, last, clock=clock)
    initial, initial_alerts_clear = _counts(first, bindings)
    latest, latest_alerts_clear = _counts(last, bindings, final=True)
    if len({route for _, route, _, _ in (*initial.values(), *latest.values())}) != 1:
        raise ContractError("A telemetry window must use the same registered query route")
    rows = []
    for environment, resource, revision in sorted(bindings):
        key = environment, resource, revision
        before, _, _, _ = initial[key]
        after, _, history, gaps = latest[key]
        changes = _counter_changes(before, after, history)
        row = {"environment_id": environment, "resource_id": resource, "deployment_digest": revision,
               "successes": sum(count for status, count in changes.items() if 200 <= status < 300),
               "server_errors": sum(count for status, count in changes.items() if status >= 500)}
        if telemetry_window.SUCCESS_ONLY_FIELD in policy:
            row["non_successes"] = sum(count for status, count in changes.items() if not 200 <= status < 300)
        if telemetry_window.GAP_FIELD in policy:
            if type(gaps) is not dict or set(gaps) != {"counter", "alert"}:
                raise ContractError("The retained frame lacks counter and alert sample gap measurements")
            row.update(counter_gap_ms=gaps["counter"], alert_gap_ms=gaps["alert"])
        rows.append(row)
    measured = {"method": telemetry_window.METHOD, "backend_sha256": policy["backend_sha256"],
                "first_frame_sha256": sha256(canonical_json(first).encode()).hexdigest(),
                "last_frame_sha256": sha256(canonical_json(last).encode()).hexdigest(),
                "from_at": start.isoformat(), "to_at": end.isoformat(), "valid_until": expiry.isoformat(),
                "rows": rows}
    telemetry_window.check_observation(measured, policy, program, observed_at=end, valid_until=expiry)
    if not (initial_alerts_clear and latest_alerts_clear):
        raise ContractError("An active alert prevents a positive telemetry window")
    return measured, end, expiry
