from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from sova.domain import telemetry_window
from sova.domain.contracts import ContractError, ResourceScope
from sova.domain.evidence import EvidenceRecord, RevisionSet, VerificationResult
from sova.domain.migration_program import six_area_program
from sova.qualification.telemetry_window import reconcile


@pytest.fixture
def frames():
    now = datetime(2026, 12, 15, tzinfo=UTC)
    program = six_area_program(
        ResourceScope("tenant", "orders", "source", "order-api"),
        ResourceScope("tenant", "orders", "target", "order-api"),
        RevisionSet(*("a" * 64,) * 4), issued_at=now - timedelta(seconds=60),
        valid_until=now + timedelta(seconds=60),
        run={"run_id": "trial", "cutover_operation_id": "cutover", "postcheck_operation_id": "check"},
    )
    policy = {"backend_sha256": "b" * 64, "window_seconds": 2, "minimum_successes": 2,
              "environments": {scope.environment_id: {"deployment_digest": revision * 64, "health_route": "/health"}
                               for scope, revision in ((program.source_scope, "c"), (program.target_scope, "d"))}}

    def frame(at, count):
        return {"source": "prometheus_sampled_http", "authorizes_execution": False,
                "observed_at": at.isoformat(), "valid_until": (at + timedelta(seconds=15)).isoformat(),
                "workloads": [{"environment_id": scope.environment_id, "resource_id": scope.resource_id,
                               "deployment_digest": policy["environments"][scope.environment_id]["deployment_digest"],
                               "status": "observed", "counts": [{"http_status": 200, "sampled_count": count}],
                               "alerts": {"evaluation": "observed", "active": []}}
                              for scope in (program.source_scope, program.target_scope)]}

    start, end = frame(now - timedelta(seconds=3), 5), frame(now - timedelta(seconds=1), 7)
    for row in end["workloads"]:
        row["counter_history"] = [{"http_status": 200, "sampled_counts": [5, 6, 7]}]
        row["alerts_clear_during_window"] = True
    return program, policy, start, end, now


def test_window_binds_both_measurements_and_has_a_short_lifetime(frames):
    program, policy, start, end, now = frames
    record, measured, deadline = reconcile(program, policy, start, end, clock=lambda: now)
    assert record["first_frame_sha256"] != record["last_frame_sha256"]
    assert [row["successes"] for row in record["rows"]] == [2, 2]
    assert deadline == measured + timedelta(seconds=15)
    evidence = EvidenceRecord("sample", telemetry_window.OBLIGATION, program.target_scope, program.revisions,
                              telemetry_window.VERIFIER, measured, deadline, VerificationResult.PASS,
                              "independent-sample", "e" * 64)
    availability = {telemetry_window.POLICY_FIELD: policy}
    assert telemetry_window.applies(evidence, availability)
    telemetry_window.require_bound_observation(evidence, program, availability, record, captured_after=None)
    with pytest.raises(ContractError, match="measured again after"):
        telemetry_window.require_bound_observation(evidence, program, availability, record,
                                                    captured_after=measured - timedelta(seconds=1))


def test_sample_gap_limit_requires_metric_and_alert_coverage(frames):
    program, policy, start, end, now = frames
    admitted = policy | {"maximum_sample_gap_ms": 1200}
    with pytest.raises(ContractError, match="sample gap measurements"):
        reconcile(program, admitted, start, end, clock=lambda: now)
    for row in end["workloads"]:
        row["history_gaps_ms"] = {"counter": 1100, "alert": 1200}
    measured, _, _ = reconcile(program, admitted, start, end, clock=lambda: now)
    summary = telemetry_window.public_summary(measured, admitted)
    assert summary["maximum_sample_gap_ms"] == 1200
    assert [row["alert_gap_ms"] for row in summary["environments"]] == [1200, 1200]
    end["workloads"][1]["history_gaps_ms"]["alert"] = 1201
    with pytest.raises(ContractError, match="sample gap exceeds"):
        reconcile(program, admitted, start, end, clock=lambda: now)


@pytest.mark.parametrize("status", [302, 401, 404, 429])
def test_success_only_requires_all_observed_health_requests_to_succeed(frames, status):
    program, policy, start, end, now = frames
    strict = policy | {"require_success_only": True}
    old, observed = reconcile(program, policy, start, end, clock=lambda: now)[:2]
    with pytest.raises(ContractError, match="Invalid telemetry window row"):
        telemetry_window.check_observation(old, strict, program, observed_at=observed,
                                           valid_until=observed + timedelta(seconds=1))
    clean, _, _ = reconcile(program, strict, start, end, clock=lambda: now)
    assert telemetry_window.public_summary(clean, strict)["require_success_only"] is True
    start["workloads"][1]["counts"].append({"http_status": status, "sampled_count": 0})
    end["workloads"][1]["counts"].append({"http_status": status, "sampled_count": 1})
    end["workloads"][1]["counter_history"].append({"http_status": status, "sampled_counts": [0, 0, 1]})
    reconcile(program, policy, start, end, clock=lambda: now)
    with pytest.raises(telemetry_window.ObservedHTTPFailure, match="outside HTTP 2xx"):
        reconcile(program, strict, start, end, clock=lambda: now)
    for row in end["workloads"]:
        row["history_gaps_ms"] = {"counter": 1100, "alert": 1200}
    end["workloads"][1]["history_gaps_ms"]["counter"] = 1201
    with pytest.raises(ContractError, match="sample gap exceeds"):
        reconcile(program, strict | {"maximum_sample_gap_ms": 1200}, start, end, clock=lambda: now)


@pytest.mark.parametrize("case", ["empty", "failed", "stale", "reset", "moved-route", "wrong-image",
                                  "no-traffic", "firing-alert", "no-alert-evaluation", "recovered-reset", "missing-history",
                                  "alert-between-frames"])
def test_unproven_or_unhealthy_telemetry_replaces_no_positive_measurement(frames, case):
    program, policy, start, end, now = frames
    latest = deepcopy(end)
    workload = latest["workloads"][0]
    if case == "empty":
        latest["workloads"] = []
    elif case == "failed":
        workload["counts"].append({"http_status": 503, "sampled_count": 1})
    elif case == "stale":
        now += timedelta(seconds=16)
    elif case in ("reset", "no-traffic"):
        workload["counts"][0]["sampled_count"] = 4 if case == "reset" else 5
        workload["counter_history"][0]["sampled_counts"] = [5, workload["counts"][0]["sampled_count"]]
    elif case == "recovered-reset":
        workload["counter_history"][0]["sampled_counts"] = [5, 1, 2, 7]
    elif case == "missing-history":
        del workload["counter_history"]
    elif case == "moved-route":
        workload["query_route"] = "fallback"
    elif case == "wrong-image":
        workload["deployment_digest"] = "f" * 64
    elif case == "firing-alert":
        workload["alerts"]["active"] = [{"name": "SovaSampledHealthErrors", "state": "firing"}]
    elif case == "alert-between-frames":
        workload["alerts_clear_during_window"] = False
    else:
        workload["alerts"]["evaluation"] = "unverified"
    with pytest.raises(ContractError):
        reconcile(program, policy, start, latest, clock=lambda: now)


@pytest.mark.parametrize("status", [401, 503])
def test_confirmed_http_failure_is_preserved_when_health_alarm_also_fires(frames, status):
    program, policy, start, end, now = frames
    policy["maximum_sample_gap_ms"] = 1200
    if status == 401:
        policy["require_success_only"] = True
    for row in end["workloads"]:
        row["history_gaps_ms"] = {"counter": 1100, "alert": 1200}
    initial, current = start["workloads"][1], end["workloads"][1]
    initial["counts"].append({"http_status": status, "sampled_count": 0})
    current["counts"].append({"http_status": status, "sampled_count": 1})
    current["counter_history"].append({"http_status": status, "sampled_counts": [0, 1, 1]})
    current["alerts"]["active"] = [{"name": "SovaSampledHealthErrors", "state": "firing"}]
    current["alerts_clear_during_window"] = False

    with pytest.raises(telemetry_window.ObservedHTTPFailure):
        reconcile(program, policy, start, end, clock=lambda: now)
    current["history_gaps_ms"]["alert"] += 1
    with pytest.raises(ContractError, match="sample gap exceeds"):
        reconcile(program, policy, start, end, clock=lambda: now)
