"""Prepare or reload privately captured Azure Blob evidence for one program."""

from datetime import UTC, datetime
from hashlib import sha256

from sova.adapters.kubernetes.https import private_text
from sova.adapters.local_output import new_owned_output
from sova.domain import azure_blob_parity as parity
from sova.domain.contracts import ContractError, canonical_json, digest, utc
from sova.domain.json_documents import json_document
from sova.domain.migration_program import bind_program_observation, require_program_policy_channels
from sova.interfaces.azure_blob_inventory import compare_registered_blob_prefix


def _policy(contract, program):
    spec = contract.document["spec"]
    policy = spec["operations"].get(parity.POLICY_FIELD)
    if policy is None:
        raise ContractError("Registered Azure Blob parity policy required")
    require_program_policy_channels(program, spec)
    return policy


def _binding(reference, contract, program):
    return {"version": 1, "program_sha256": program.fingerprint, "contract_sha256": contract.fingerprint,
            "run": reference.run}


def _validate(measurement, fingerprint, policy, program, *, now):
    if type(measurement) is not dict or "report_sha256" in measurement:
        raise ContractError("Exact private Azure Blob comparison required")
    try:
        observed = utc(datetime.fromisoformat(measurement["observed_at"]))
        expiry = min(utc(datetime.fromisoformat(measurement["valid_until"])), program.valid_until)
    except (KeyError, ValueError, TypeError) as error:
        raise ContractError("Azure Blob report has invalid timestamps") from error
    if not observed <= now < expiry:
        raise ContractError("Azure Blob evidence is outside its current publication window")
    result = measurement | {"report_sha256": fingerprint}
    parity.check_observation(result, policy, program, observed_at=observed, valid_until=expiry)
    return result, expiry


def capture(args, reference, contract, program, *, clock=lambda: datetime.now(UTC)):
    policy = _policy(contract, program)
    source, target = program.source_scope, program.target_scope
    scope = source.tenant_id, source.application_id, source.environment_id, target.environment_id
    started = utc(clock())
    with new_owned_output(args.output, label="Azure Blob parity observation") as output:
        checked = compare_registered_blob_prefix(args.registration, policy["registration_sha256"], args.arm_token_file,
            args.blob_token_file, args.ca_file, args.source_manifest, expected_scope=scope,
            expected_manifest=policy["source_manifest_sha256"])
        if checked["authorizes_execution"] is not False:
            raise ContractError("Azure Blob observation cannot authorize execution")
        measurement = {key: value for key, value in checked.items() if key != "authorizes_execution"} | {
            "method": parity.METHOD, "registration_sha256": policy["registration_sha256"], "started_at": started.isoformat(),
            "source_environment_id": source.environment_id, "target_environment_id": target.environment_id,
        }
        raw = canonical_json(_binding(reference, contract, program) | {"measurement": measurement}, limit=65536).encode()
        fingerprint = sha256(raw).hexdigest()
        _validate(measurement, fingerprint, policy, program, now=utc(clock()))
        output.write(raw)
    return {"report_sha256": fingerprint, "objects_verified": checked["objects_verified"],
            "bytes_verified": checked["bytes_verified"], "authorizes_execution": False, "signed": False}


def read(args, reference, contract, program, *, now):
    policy = _policy(contract, program)
    raw = private_text(args.blob_report, limit=65536)
    fingerprint = sha256(raw.encode()).hexdigest()
    if fingerprint != digest(args.blob_report_sha256):
        raise ContractError("Azure Blob report differs from its pinned digest")
    report = json_document(raw, 65536)
    binding = _binding(reference, contract, program)
    if (type(report) is not dict or set(report) != set(binding) | {"measurement"}
            or {field: report[field] for field in binding} != binding or type(report["version"]) is not int):
        raise ContractError("Azure Blob report differs from the enrolled migration run")
    result, expiry = _validate(report["measurement"], fingerprint, policy, program, now=now)
    return bind_program_observation(program, contract.fingerprint, parity.OBLIGATION, result, run=reference.run), expiry
