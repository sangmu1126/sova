"""Validate a run-bound, independently observed restore from retained backup bytes."""

from datetime import datetime, timedelta
from math import ceil

from sova.domain.contracts import ContractError, digest, utc
from sova.domain.evidence import VerificationResult


OBLIGATION = "destination:restore"
VERIFIER = "destination-restore-v1"
METHOD = "retained_postgresql_point_in_time_restore_v1"
POLICY_FIELD = "retained_restore"

_POLICY = {"archive_profile_sha256", "maximum_recovery_ms", "maximum_recovery_point_gap_ms", "minimum_retention_seconds"}
_TIMESTAMPS = ("recovered_through", "source_required_through_at", "restore_started_at", "verified_at", "retain_until")
_CONTROLS = ("source_offline", "archive_version_confirmed", "altered_wal_refused", "unrelated_key_refused", "restored_read_only")
_REPORT = {"method", "environment_id", "archive_profile_sha256", "backup_version_sha256", "report_sha256",
           "recovered_rows", "excluded_later_rows", *_TIMESTAMPS, *_CONTROLS}


def _bounded_number(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ContractError("Retained restore policy or observation is outside its numeric bounds")
    return value


def check_policy(policy):
    if type(policy) is not dict or set(policy) != _POLICY:
        raise ContractError("Exact retained restore policy required")
    digest(policy["archive_profile_sha256"])
    _bounded_number(policy["maximum_recovery_ms"], 1, 365 * 86400 * 1000)
    _bounded_number(policy["maximum_recovery_point_gap_ms"], 0, 365 * 86400 * 1000)
    _bounded_number(policy["minimum_retention_seconds"], 3600, 25 * 365 * 86400)


def _time(observation, key):
    value = observation[key]
    if type(value) is not str or not 1 <= len(value) <= 40:
        raise ContractError("Exact retained restore timestamps required")
    try:
        return utc(datetime.fromisoformat(value))
    except ValueError:
        raise ContractError("Invalid retained restore timestamp") from None


def applies(record, operations):
    return (POLICY_FIELD in operations and record.obligation_id == OBLIGATION
            and record.verifier_version == VERIFIER and record.result == VerificationResult.PASS)


def check_observation(observation, policy, *, environment, program_issued_at, observed_at, valid_until, captured_after=None):
    check_policy(policy)
    if (type(observation) is not dict or set(observation) != _REPORT
            or observation["method"] != METHOD or observation["environment_id"] != environment
            or observation["archive_profile_sha256"] != policy["archive_profile_sha256"]
            or any(observation[control] is not True for control in _CONTROLS)):
        raise ContractError("A complete retained restore observation for the registered target and archive is required")
    for key in ("backup_version_sha256", "report_sha256"):
        digest(observation[key])
    for key in ("recovered_rows", "excluded_later_rows"):
        _bounded_number(observation[key], 1, 2**53 - 1)
    recovery_point, last_commit, start, verified, retained = (_time(observation, key) for key in _TIMESTAMPS)
    if (not recovery_point <= last_commit <= start < verified <= observed_at < valid_until <= retained
            or start < program_issued_at or (captured_after is not None and start <= captured_after)):
        raise ContractError("Restore timing must belong to this active migration run and current safety decision")
    if (verified - start > timedelta(milliseconds=policy["maximum_recovery_ms"])
            or last_commit - recovery_point > timedelta(milliseconds=policy["maximum_recovery_point_gap_ms"])
            or retained - verified < timedelta(seconds=policy["minimum_retention_seconds"])):
        raise ContractError("Retained restore timing or retention does not meet the service contract")


def require_bound_observation(record, program, operations, observation, *, captured_after=None):
    if program.run_digest is None:
        raise ContractError("Retained restore evidence requires an exact migration run")
    check_observation(observation, operations[POLICY_FIELD], environment=program.target_scope.environment_id,
        program_issued_at=program.issued_at, observed_at=record.observed_at, valid_until=record.valid_until,
        captured_after=captured_after)


def public_summary(observation, operations):
    policy = operations[POLICY_FIELD]
    recovery_point, last_commit, start, verified, retained = (_time(observation, key) for key in _TIMESTAMPS)
    millisecond = timedelta(milliseconds=1)
    return {"recovered_rows": observation["recovered_rows"], "excluded_later_rows": observation["excluded_later_rows"],
            "recovery_ms": ceil((verified - start) / millisecond), "maximum_recovery_ms": policy["maximum_recovery_ms"],
            "recovery_point_gap_ms": ceil((last_commit - recovery_point) / millisecond),
            "maximum_recovery_point_gap_ms": policy["maximum_recovery_point_gap_ms"], "retain_until": retained.isoformat()}
