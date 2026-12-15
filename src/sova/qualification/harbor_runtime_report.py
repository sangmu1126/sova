"""Prepare a private, independently captured runtime image report for signing."""

from datetime import datetime
from hashlib import sha256

from sova.adapters.kubernetes.https import private_text
from sova.domain import harbor_runtime_evidence as evidence
from sova.domain.contracts import ContractError, digest, utc
from sova.domain.json_documents import json_document
from sova.domain.migration_program import bind_program_observation, require_program_policy_channels


def read(args, reference, contract, program, *, now):
    spec = contract.document["spec"]
    require_program_policy_channels(program, spec)
    policy = spec["operations"].get(evidence.POLICY_FIELD)
    if policy is None:
        raise ContractError("This service contract has no enrolled Harbor runtime policy")
    raw = private_text(args.runtime_report, limit=8192)
    report_sha256 = sha256(raw.encode()).hexdigest()
    if report_sha256 != digest(args.runtime_report_sha256):
        raise ContractError("The retained runtime report differs from its pinned digest")
    report = json_document(raw, 8192)
    if (type(report) is not dict or set(report) != {"version", "program_sha256", "contract_sha256", "run",
            "environment_id", "resource_id", "registration_sha256", "image_sha256", "observed_at", "valid_until"}
            or type(report["version"]) is not int or report["version"] != 1
            or (report["program_sha256"], report["contract_sha256"], report["run"], report["environment_id"], report["resource_id"])
            != (program.fingerprint, contract.fingerprint, reference.run, program.target_scope.environment_id,
                program.target_scope.resource_id)):
        raise ContractError("Runtime report differs from the enrolled application, generation or run")
    times = (report["observed_at"], report["valid_until"])
    if any(type(value) is not str or not 1 <= len(value) <= 40 for value in times):
        raise ContractError("Exact runtime observation times required")
    observed, expires = (utc(datetime.fromisoformat(value)) for value in times)
    if not program.issued_at <= observed <= utc(now) < expires <= program.valid_until:
        raise ContractError("The runtime image was not observed within the enrolled run window")
    fact = {"method": evidence.METHOD, "report_sha256": report_sha256,
            **{key: report[key] for key in ("registration_sha256", "image_sha256")}}
    evidence.check_observation(fact, policy, program, observed_at=observed)
    return bind_program_observation(program, contract.fingerprint, evidence.OBLIGATION, fact, run=reference.run), observed, expires
