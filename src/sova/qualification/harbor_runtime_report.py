"""Prepare a private, independently captured runtime image report for signing."""

from datetime import datetime
from hashlib import sha256

from sova.adapters.kubernetes.https import private_text
from sova.adapters.kubernetes.image_patch_runtime import KubernetesRuntimeSnapshot
from sova.domain import harbor_runtime_evidence as evidence
from sova.domain.contracts import ContractError, ResourceScope, digest, utc
from sova.domain.json_documents import json_document
from sova.domain.migration_program import bind_program_observation, require_program_policy_channels


def _policy(contract, program):
    spec = contract.document["spec"]
    require_program_policy_channels(program, spec)
    policy = spec["operations"].get(evidence.POLICY_FIELD)
    if policy is None:
        raise ContractError("This service contract has no enrolled Harbor runtime policy")
    return policy


def _private_report(path, expected_sha256):
    raw = private_text(path, limit=8192)
    pinned = sha256(raw.encode()).hexdigest()
    if pinned != digest(expected_sha256):
        raise ContractError("The retained runtime report differs from its pinned digest")
    return json_document(raw, 8192), pinned


def read(args, reference, contract, program, *, now):
    policy = _policy(contract, program)
    report, report_sha256 = _private_report(args.runtime_report, args.runtime_report_sha256)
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


def read_kubernetes_snapshot(args, reference, contract, program, *, now):
    policy = _policy(contract, program)
    report, pinned = _private_report(args.runtime_snapshot, args.runtime_snapshot_sha256)
    if (type(report) is not dict or set(report) != {"version", "program_sha256", "contract_sha256", "run", "snapshot"}
            or type(report["version"]) is not int or report["version"] != 1
            or (report["program_sha256"], report["contract_sha256"], report["run"])
            != (program.fingerprint, contract.fingerprint, reference.run)):
        raise ContractError("Kubernetes rollout collection differs from the enrolled migration run")
    raw = report["snapshot"]
    fields = {"schema_version", "scope", "registration_digest", "command_digest", "image_digest", "resource_version",
              "rollout_ready", "reasons", "pod_set_digest", "observed_image_digests", "observed_at", "valid_until"}
    if (type(raw) is not dict or set(raw) != fields or type(raw["schema_version"]) is not int or raw["schema_version"] != 1
            or type(raw["scope"]) is not dict or any(type(raw[key]) is not list for key in ("reasons", "observed_image_digests"))
            or any(type(raw[key]) is not str or len(raw[key]) > 40 for key in ("observed_at", "valid_until"))):
        raise ContractError("Exact Kubernetes rollout collector document required")
    snapshot = KubernetesRuntimeSnapshot(scope=ResourceScope(**raw["scope"]), registration_digest=raw["registration_digest"],
        command_digest=raw["command_digest"], image_digest=raw["image_digest"], resource_version=raw["resource_version"],
        rollout_ready=raw["rollout_ready"], reasons=tuple(raw["reasons"]), pod_set_digest=raw["pod_set_digest"],
        observed_image_digests=tuple(raw["observed_image_digests"]), observed_at=datetime.fromisoformat(raw["observed_at"]),
        valid_until=datetime.fromisoformat(raw["valid_until"]))
    if (snapshot.scope != program.target_scope or not snapshot.rollout_ready or not snapshot.observed_image_digests
            or any(image != snapshot.image_digest for image in snapshot.observed_image_digests)
            or not program.issued_at <= snapshot.observed_at <= utc(now) < snapshot.valid_until):
        raise ContractError("Current, complete rollout readback required for the enrolled target resource")
    observation = {"method": evidence.METHOD, "report_sha256": pinned,
                   "registration_sha256": policy["registration_sha256"], "image_sha256": snapshot.image_digest}
    evidence.check_observation(observation, policy, program, observed_at=snapshot.observed_at)
    artifact = bind_program_observation(program, contract.fingerprint, evidence.OBLIGATION, observation, run=reference.run)
    return artifact, snapshot.observed_at, min(snapshot.valid_until, program.valid_until)
