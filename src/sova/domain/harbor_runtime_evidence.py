"""Bind the independently observed runtime image to a reviewed Harbor candidate."""

from sova.domain.contracts import ContractError, digest, utc
from sova.domain.evidence import VerificationResult


POLICY_FIELD = "harbor_runtime_evidence"
OBLIGATION = "sandbox:same-artifact"
VERIFIER = "sandbox-artifact-readback-v1"
METHOD = "run_bound_harbor_runtime_v1"


def check_policy(policy):
    if type(policy) is not dict or set(policy) != {"rehearsal_sha256", "registration_sha256", "image_sha256"}:
        raise ContractError("Exact Harbor rehearsal, candidate registration and runtime image required")
    for value in policy.values():
        digest(value)


def applies(record, operations):
    return (POLICY_FIELD in operations and record.obligation_id == OBLIGATION
            and record.verifier_version == VERIFIER and record.result == VerificationResult.PASS)


def check_observation(observation, policy, program, *, observed_at, captured_after=None):
    check_policy(policy)
    if (type(observation) is not dict or set(observation) != {"method", "registration_sha256", "image_sha256", "report_sha256"}
            or observation["method"] != METHOD or program.run_digest is None
            or any(observation[key] != policy[key] for key in ("registration_sha256", "image_sha256"))):
        raise ContractError("Observed running image differs from the registered Harbor candidate for this run")
    digest(observation["report_sha256"])
    if captured_after is not None and utc(observed_at) <= utc(captured_after):
        raise ContractError("Harbor runtime observation must follow the latest security hold release")
