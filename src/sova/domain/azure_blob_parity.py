"""Run-bound evidence for comparison of a registered private Blob prefix."""

from datetime import datetime, timedelta

from sova.domain.contracts import ContractError, digest, utc
from sova.domain.evidence import VerificationResult


POLICY_FIELD = "azure_blob_parity"
OBLIGATION = "destination:azure-blob-parity"
VERIFIER = "destination-azure-blob-parity-v1"
METHOD = "azure_private_blob_prefix_parity_v1"

_POLICY = {"registration_sha256", "source_manifest_sha256", "expected_objects", "expected_bytes"}
_OBSERVATION = {"method", "registration_sha256", "source_manifest_sha256", "destination_versions_sha256",
    "arm_observation_sha256", "source_environment_id", "target_environment_id", "objects_verified", "bytes_verified",
    "started_at", "observed_at", "valid_until", "report_sha256"}


def check_policy(policy):
    if type(policy) is not dict or set(policy) != _POLICY:
        raise ContractError("Exact Azure Blob parity policy required")
    digest(policy["registration_sha256"])
    digest(policy["source_manifest_sha256"])
    count, size = policy["expected_objects"], policy["expected_bytes"]
    if (type(count) is not int or not 0 <= count <= 32 or type(size) is not int or not 0 <= size <= 32 * 1024**2
            or (count == 0 and size != 0)):
        raise ContractError("The Azure prefix exceeds the configured object or byte bound")


def _time(value):
    if type(value) is not str or len(value) > 40:
        raise ContractError("Exact Azure Blob comparison timestamps required")
    try:
        return utc(datetime.fromisoformat(value))
    except ValueError as error:
        raise ContractError("Invalid Azure Blob comparison timestamp") from error


def check_observation(observation, policy, program, *, observed_at, valid_until, captured_after=None):
    check_policy(policy)
    if (type(observation) is not dict or set(observation) != _OBSERVATION
            or observation["method"] != METHOD or program.run_digest is None
            or observation["registration_sha256"] != policy["registration_sha256"]
            or observation["source_manifest_sha256"] != policy["source_manifest_sha256"]
            or (observation["source_environment_id"], observation["target_environment_id"])
            != (program.source_scope.environment_id, program.target_scope.environment_id)
            or type(observation["objects_verified"]) is not int or observation["objects_verified"] != policy["expected_objects"]
            or type(observation["bytes_verified"]) is not int or observation["bytes_verified"] != policy["expected_bytes"]):
        raise ContractError("Azure Blob comparison differs from the registered run, prefix or byte totals")
    for field in ("destination_versions_sha256", "arm_observation_sha256", "report_sha256"):
        digest(observation[field])
    start, stamp, expires = (_time(observation[key]) for key in ("started_at", "observed_at", "valid_until"))
    if (not program.issued_at <= start <= stamp == utc(observed_at) < utc(valid_until) <= min(expires, program.valid_until)
            or stamp - start > timedelta(minutes=1) or expires > stamp + timedelta(minutes=10)
            or (captured_after is not None and start <= captured_after)):
        raise ContractError("Azure Blob comparison does not reflect the current signed observation window")


def applies(record, operations):
    return (POLICY_FIELD in operations and record.obligation_id == OBLIGATION
            and record.verifier_version == VERIFIER and record.result == VerificationResult.PASS)
