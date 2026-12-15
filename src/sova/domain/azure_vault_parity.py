"""Evidence for one registered, private Key Vault secret version."""

from datetime import datetime, timedelta

from sova.domain.contracts import ContractError, digest, utc
from sova.domain.evidence import VerificationResult


POLICY_FIELD = "azure_vault_parity"
OBLIGATION = "destination:azure-vault-parity"
VERIFIER = "destination-azure-vault-parity-v1"
METHOD = "azure_private_vault_secret_parity_v1"
POLICY_FIELDS = {"registration_sha256", "version_identity_sha256"}
COMPARISON_FIELDS = {"method", *POLICY_FIELDS, "arm_observation_sha256", "target_environment_id",
                     "started_at", "observed_at", "valid_until", "report_sha256"}


def check_policy(policy):
    if type(policy) is not dict or set(policy) != POLICY_FIELDS:
        raise ContractError("Exact Azure Key Vault comparison registration and version required")
    for field in POLICY_FIELDS:
        digest(policy[field])


def observation_time(value):
    if type(value) is not str or not 1 <= len(value) <= 40:
        raise ContractError("Bounded Key Vault observation timestamp required")
    try:
        return utc(datetime.fromisoformat(value))
    except ValueError as error:
        raise ContractError("Invalid Key Vault observation timestamp") from error


def check_observation(observation, policy, program, *, observed_at, valid_until, captured_after=None):
    check_policy(policy)
    if (type(observation) is not dict or set(observation) != COMPARISON_FIELDS or program.run_digest is None
            or observation["method"] != METHOD or any(observation[key] != policy[key] for key in POLICY_FIELDS)
            or observation["target_environment_id"] != program.target_scope.environment_id):
        raise ContractError("Key Vault comparison differs from the registered run, destination or secret version")
    digest(observation["arm_observation_sha256"])
    digest(observation["report_sha256"])
    start, observed, expires = (observation_time(observation[key]) for key in ("started_at", "observed_at", "valid_until"))
    if (not program.issued_at <= start <= observed == utc(observed_at) < utc(valid_until) <= min(expires, program.valid_until)
            or observed - start > timedelta(minutes=1) or expires > observed + timedelta(minutes=10)
            or (captured_after is not None and start <= captured_after)):
        raise ContractError("Key Vault comparison does not reflect the current observation window")


def applies(record, operations):
    return (POLICY_FIELD in operations and record.obligation_id == OBLIGATION
            and record.verifier_version == VERIFIER and record.result == VerificationResult.PASS)
