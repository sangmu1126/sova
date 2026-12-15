"""Capture bounded request outcomes for an independent post-change verifier."""

import asyncio
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from heapq import heappop, heappush
from time import monotonic_ns, sleep

from sova.domain.contracts import ContractError, ResourceScope, canonical_json, digest, utc
from sova.domain.json_documents import json_document
from sova.domain.migration_program import MigrationProgramReference
from sova.domain.post_change_slo import CONCURRENCY_FIELD, METHOD, check_policy


REPORT_MAX_BYTES = 2_000_000
MAX_REPORT_REQUESTS = 10_000
_MAX_LAUNCH_DELAY_NS = 100_000_000


def summarize_request_window(raw, report_sha256, reference, scope, policy):
    """Recompute the public counters from a pinned private request report."""
    check_policy(policy)
    if (not isinstance(reference, MigrationProgramReference) or not isinstance(scope, ResourceScope)
            or type(raw) is not bytes or len(raw) > REPORT_MAX_BYTES or sha256(raw).hexdigest() != digest(report_sha256)):
        raise ContractError("Pinned private request report required")
    try:
        source = json_document(raw.decode(), REPORT_MAX_BYTES)
    except UnicodeError as error:
        raise ContractError("Private request report encoding invalid") from error
    expected = _report_scope(reference, scope, policy)
    if (type(source) is not dict or set(source) != {*expected, "scheduled_requests", "started_at", "ended_at", "samples"}
            or any(type(source[key]) is not type(value) or source[key] != value for key, value in expected.items())):
        raise ContractError("Private request report differs from the registered probe or scope")
    if any(type(source[key]) is not str or len(source[key]) > 40 for key in ("started_at", "ended_at")):
        raise ContractError("Bounded request report timestamps required")
    try:
        start, end = (utc(datetime.fromisoformat(source[key])) for key in ("started_at", "ended_at"))
    except ValueError as error:
        raise ContractError("Private request report window is invalid") from error
    rows, requests = source["samples"], source["scheduled_requests"]
    if (type(rows) is not list or type(requests) is not int or len(rows) != requests
            or not policy["minimum_requests"] <= requests <= MAX_REPORT_REQUESTS
            or end - start != timedelta(seconds=policy["window_seconds"])):
        raise ContractError("Private request report is incomplete")
    duration = policy["window_seconds"] * 1_000_000_000
    tolerance = min(_MAX_LAUNCH_DELAY_NS, duration // requests)
    accepted = fast = 0
    peak = previous_offset = 0
    in_flight = []
    concurrency = policy.get(CONCURRENCY_FIELD, 1)
    for index, row in enumerate(rows):
        if type(row) is not dict or set(row) != {"offset_ns", "duration_ns", "success"}:
            raise ContractError("Invalid request measurement record")
        offset, elapsed, success = (row[key] for key in ("offset_ns", "duration_ns", "success"))
        due = (index * duration) // requests
        if (type(offset) is not int or type(elapsed) is not int or type(success) is not bool
                or not due <= offset <= due + tolerance or not previous_offset <= offset < duration
                or not 0 <= elapsed <= duration - offset):
            raise ContractError("Request did not complete inside its scheduled measurement window")
        while in_flight and in_flight[0] <= offset:
            heappop(in_flight)
        heappush(in_flight, offset + elapsed)
        peak = max(peak, len(in_flight))
        if peak > concurrency:
            raise ContractError("Request report exceeded its registered concurrency")
        previous_offset = offset
        accepted += success
        fast += success and elapsed <= policy["latency_ms"] * 1_000_000
    summary = {"environment_id": scope.environment_id, "started_at": start.isoformat(), "ended_at": end.isoformat(),
               "requests": requests, "errors": requests - accepted, "within_latency": fast, "report_sha256": report_sha256}
    if CONCURRENCY_FIELD in policy:
        summary["peak_in_flight"] = peak
    return summary


def _report_scope(reference, scope, policy):
    scope_record = {"schema_version": 1, "reference": reference.document, "tenant_id": scope.tenant_id,
                    "application_id": scope.application_id, "environment_id": scope.environment_id,
                    "resource_id": scope.resource_id, "probe_sha256": policy["probe_sha256"], "latency_ms": policy["latency_ms"]}
    if CONCURRENCY_FIELD in policy:
        scope_record[CONCURRENCY_FIELD] = policy[CONCURRENCY_FIELD]
    return scope_record


def _validate_measurement(reference, scope, policy, requests, probe):
    check_policy(policy)
    if (not isinstance(reference, MigrationProgramReference) or not isinstance(scope, ResourceScope)
            or type(requests) is not int or not policy["minimum_requests"] <= requests <= MAX_REPORT_REQUESTS or not callable(probe)):
        raise ContractError("A scoped, bounded verifier request schedule is required")


def _clock_remaining(end, ended_at):
    monotonic_remaining = (end - monotonic_ns()) / 1_000_000_000
    wall_remaining = (ended_at - datetime.now(UTC)).total_seconds()
    if (monotonic_remaining < -1 or wall_remaining < -1 or abs(monotonic_remaining - wall_remaining) > 1):
        raise ContractError("The measurement clock differs from the registered wall-clock window")
    return max(monotonic_remaining, wall_remaining)


def _report(reference, scope, policy, started_at, ended_at, rows):
    private = canonical_json(_report_scope(reference, scope, policy) | {
        "scheduled_requests": len(rows), "started_at": started_at.isoformat(),
        "ended_at": ended_at.isoformat(), "samples": rows,
    }, limit=REPORT_MAX_BYTES).encode()
    return summarize_request_window(private, sha256(private).hexdigest(), reference, scope, policy), private


def _check_launch(index, scheduled, sent, end, tolerance, *, awake=None):
    if scheduled <= sent <= scheduled + tolerance and sent < end:
        return
    timing = f"slot={index} delay_ns={sent - scheduled} budget_ns={tolerance}"
    if awake is not None:
        timing += f" scheduler_delay_ns={awake - scheduled} task_delay_ns={sent - awake}"
    raise ContractError(f"A request missed the independently registered measurement schedule ({timing})")


def measure_request_window(reference, scope, policy, *, requests, probe):
    """Call a registered client probe on a fixed schedule using a monotonic clock.

    The probe returns whether the application response is a verified success.
    It owns TLS, authentication, and request timeouts. Only timing and success
    are retained. The caller keeps the private report and publishes separately.
    """
    _validate_measurement(reference, scope, policy, requests, probe)
    duration = policy["window_seconds"] * 1_000_000_000
    started_at, started = datetime.now(UTC), monotonic_ns()
    end = started + duration
    maximum_delay = min(_MAX_LAUNCH_DELAY_NS, duration // requests)
    rows = []
    for index in range(requests):
        scheduled = started + (index * duration) // requests
        remaining = scheduled - monotonic_ns()
        if remaining > 0:
            sleep(remaining / 1_000_000_000)
        sent = monotonic_ns()
        _check_launch(index, scheduled, sent, end, maximum_delay)
        success = probe()
        completed = monotonic_ns()
        if type(success) is not bool or not sent <= completed <= end:
            raise ContractError("A request did not complete within the measured window")
        rows.append({"offset_ns": sent - started, "duration_ns": completed - sent, "success": success})
    ended_at = started_at + timedelta(seconds=policy["window_seconds"])
    while (remaining := _clock_remaining(end, ended_at)) > 0:
        sleep(min(remaining, 1.0))
    return _report(reference, scope, policy, started_at, ended_at, rows)


async def measure_parallel_window(reference, scope, policy, *, requests, probe):
    """Keep the configured arrival schedule even while another HTTPS read runs."""
    _validate_measurement(reference, scope, policy, requests, probe)
    concurrency = policy[CONCURRENCY_FIELD]
    duration = policy["window_seconds"] * 1_000_000_000
    started_at, started = datetime.now(UTC), monotonic_ns()
    end = started + duration
    ended_at = started_at + timedelta(seconds=policy["window_seconds"])
    tolerance = min(_MAX_LAUNCH_DELAY_NS, duration // requests)
    rows = [None] * requests
    running = set()

    async def sample(index, due, awake):
        sent = monotonic_ns()
        _check_launch(index, due, sent, end, tolerance, awake=awake)
        success = await probe()
        finished = monotonic_ns()
        if type(success) is not bool or not sent <= finished <= end:
            raise ContractError("A request did not complete within the measured window")
        rows[index] = {"offset_ns": sent - started, "duration_ns": finished - sent, "success": success}

    try:
        for index in range(requests):
            due = started + (index * duration) // requests
            while (remaining := due - monotonic_ns()) > 0:
                await asyncio.sleep(remaining / 1_000_000_000)
            awake = monotonic_ns()
            completed = {task for task in running if task.done()}
            for task in completed:
                task.result()
            running.difference_update(completed)
            if len(running) >= concurrency:
                raise ContractError("An arrival could not be offered within the registered concurrency")
            running.add(asyncio.create_task(sample(index, due, awake)))
        await asyncio.gather(*running)
    finally:
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
    while (remaining := _clock_remaining(end, ended_at)) > 0:
        await asyncio.sleep(min(remaining, 1.0))
    return _report(reference, scope, policy, started_at, ended_at, rows)


def service_level_observation(policy, before, after):
    observation = {"method": METHOD, "probe_sha256": policy["probe_sha256"], "latency_ms": policy["latency_ms"],
                   "before": before, "after": after}
    if CONCURRENCY_FIELD in policy:
        observation[CONCURRENCY_FIELD] = policy[CONCURRENCY_FIELD]
    return observation
