"""Capture a private Azure Key Vault comparison for the current migration run."""

from datetime import UTC, datetime
from hashlib import sha256

from sova.adapters.kubernetes.https import private_text
from sova.adapters.local_output import new_owned_output
from sova.domain import azure_vault_parity as parity
from sova.domain.contracts import ContractError, canonical_json, digest, utc
from sova.domain.json_documents import json_document
from sova.domain.migration_program import bind_program_observation, require_program_policy_channels
from sova.interfaces.azure_vault_verification import observe_registered_vault_secret


def _policy(contract, program):
    spec = contract.document["spec"]
    policy = spec["operations"].get(parity.POLICY_FIELD)
    if policy is None:
        raise ContractError("Registered Azure Key Vault parity policy required")
    require_program_policy_channels(program, spec)
    return policy


def _binding(reference, contract, program):
    return {"version": 1, "program_sha256": program.fingerprint, "contract_sha256": contract.fingerprint, "run": reference.run}


def _validate(measurement, fingerprint, policy, program, now):
    if type(measurement) is not dict or "report_sha256" in measurement or not {"observed_at", "valid_until"} <= measurement.keys():
        raise ContractError("Exact private Key Vault comparison required")
    observed = parity.observation_time(measurement["observed_at"])
    expires = min(parity.observation_time(measurement["valid_until"]), program.valid_until)
    if not observed <= now < expires:
        raise ContractError("Key Vault comparison is outside its current publication window")
    result = measurement | {"report_sha256": fingerprint}
    parity.check_observation(result, policy, program, observed_at=observed, valid_until=expires)
    return result, expires


def capture(args, reference, contract, program, *, clock=lambda: datetime.now(UTC)):
    policy = _policy(contract, program)
    target = program.target_scope
    scope = target.tenant_id, target.application_id, target.environment_id
    start = utc(clock())
    with new_owned_output(args.output, label="Azure Key Vault parity observation") as output:
        checked = observe_registered_vault_secret(args.registration, policy["registration_sha256"], args.arm_token_file,
            args.vault_token_file, args.ca_file, args.comparison_key_file, expected_scope=scope,
            expected_version=policy["version_identity_sha256"])
        if (checked["source"] != "azure_key_vault" or checked["assurance"] != "registered_secret_version_match"
                or checked["authorizes_execution"] is not False
                or tuple(checked["scope"][key] for key in ("tenant_id", "application_id", "environment_id")) != scope):
            raise ContractError("Azure Key Vault did not confirm its registered private comparison")
        measurement = {key: checked[key] for key in ("version_identity_sha256", "arm_observation_sha256", "observed_at", "valid_until")}
        measurement.update(method=parity.METHOD, registration_sha256=policy["registration_sha256"],
                           target_environment_id=target.environment_id, started_at=start.isoformat())
        raw = canonical_json(_binding(reference, contract, program) | {"measurement": measurement}, limit=65536).encode()
        fingerprint = sha256(raw).hexdigest()
        _validate(measurement, fingerprint, policy, program, utc(clock()))
        output.write(raw)
    return {"report_sha256": fingerprint, "verified_secret_versions": 1, "authorizes_execution": False, "signed": False}


def read(args, reference, contract, program, *, now):
    policy = _policy(contract, program)
    raw = private_text(args.vault_report, limit=65536)
    fingerprint = sha256(raw.encode()).hexdigest()
    if fingerprint != digest(args.vault_report_sha256):
        raise ContractError("Key Vault report differs from its pinned digest")
    report = json_document(raw, 65536)
    binding = _binding(reference, contract, program)
    if (type(report) is not dict or set(report) != set(binding) | {"measurement"} or type(report["version"]) is not int
            or any(report[field] != value for field, value in binding.items())):
        raise ContractError("Key Vault report differs from the enrolled migration run")
    result, expiry = _validate(report["measurement"], fingerprint, policy, program, now)
    return bind_program_observation(program, contract.fingerprint, parity.OBLIGATION, result, run=reference.run), expiry
