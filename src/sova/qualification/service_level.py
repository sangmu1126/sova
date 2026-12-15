"""Capture bounded request outcomes for an independent post-change verifier."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from time import monotonic_ns, sleep

from sova.domain.contracts import ContractError, ResourceScope, canonical_json
from sova.domain.migration_program import MigrationProgramReference
from sova.domain.post_change_slo import METHOD, check_policy


def measure_request_window(reference, scope, policy, *, requests, probe):
    """Call a registered client probe on a fixed schedule using a monotonic clock.

    The probe returns whether the application response is a verified success.
    It owns TLS, authentication, and request timeouts. Only timing and success
    are retained. The caller keeps the private report and publishes separately.
    """
    check_policy(policy)
    if (not isinstance(reference, MigrationProgramReference) or not isinstance(scope, ResourceScope)
            or type(requests) is not int or not policy["minimum_requests"] <= requests <= 10_000 or not callable(probe)):
        raise ContractError("A scoped, bounded verifier request schedule is required")
    duration = policy["window_seconds"] * 1_000_000_000
    started_at, started = datetime.now(UTC), monotonic_ns()
    end = started + duration
    maximum_delay = min(100_000_000, duration // requests)
    rows = []
    for index in range(requests):
        scheduled = started + (index * duration) // requests
        remaining = scheduled - monotonic_ns()
        if remaining > 0:
            sleep(remaining / 1_000_000_000)
        sent = monotonic_ns()
        if not scheduled <= sent <= scheduled + maximum_delay or sent >= end:
            raise ContractError("A request missed the independently registered measurement schedule")
        success = probe()
        completed = monotonic_ns()
        if type(success) is not bool or not sent <= completed <= end:
            raise ContractError("A request did not complete within the measured window")
        rows.append({"offset_ns": sent - started, "duration_ns": completed - sent, "success": success})
    while (remaining := end - monotonic_ns()) > 0:
        sleep(min(remaining / 1_000_000_000, 1.0))
    ended_at = started_at + timedelta(seconds=policy["window_seconds"])
    if not timedelta(0) <= datetime.now(UTC) - ended_at <= timedelta(seconds=1):
        raise ContractError("The measurement clock differs from the registered wall-clock window")
    private = canonical_json({"schema_version": 1, "reference": reference.document, "tenant_id": scope.tenant_id,
        "application_id": scope.application_id, "environment_id": scope.environment_id, "resource_id": scope.resource_id,
        "probe_sha256": policy["probe_sha256"], "latency_ms": policy["latency_ms"], "scheduled_requests": requests,
        "started_at": started_at.isoformat(), "ended_at": ended_at.isoformat(), "samples": rows}, limit=2_000_000).encode()
    accepted = sum(row["success"] for row in rows)
    fast = sum(row["success"] and row["duration_ns"] <= policy["latency_ms"] * 1_000_000 for row in rows)
    return {"environment_id": scope.environment_id, "started_at": started_at.isoformat(), "ended_at": ended_at.isoformat(),
            "requests": requests, "errors": requests - accepted, "within_latency": fast,
            "report_sha256": sha256(private).hexdigest()}, private


def service_level_observation(policy, before, after):
    return {"method": METHOD, "probe_sha256": policy["probe_sha256"], "latency_ms": policy["latency_ms"],
            "before": before, "after": after}
