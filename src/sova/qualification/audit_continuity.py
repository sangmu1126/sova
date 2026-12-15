"""Compare retained and destination audit snapshots without exposing audit rows."""

from dataclasses import asdict
from datetime import datetime, timedelta
from hashlib import sha256

from sova.adapters.kubernetes.https import private_text
from sova.domain import audit_continuity
from sova.domain.contracts import ContractError, canonical_json, digest, utc
from sova.domain.json_documents import json_document
from sova.domain.migration_program import bind_program_observation, require_program_policy_channels
from sova.interfaces.lifecycle_audit import MAX_SNAPSHOT_BYTES, compare_snapshots


def read(args, reference, contract, program, *, now):
    spec = contract.document["spec"]
    require_program_policy_channels(program, spec)
    policy = spec["operations"].get(audit_continuity.POLICY_FIELD)
    if policy is None:
        raise ContractError("This service contract has no enrolled audit continuity policy")
    baseline_raw = private_text(args.audit_baseline, limit=MAX_SNAPSHOT_BYTES)
    if sha256(baseline_raw.encode()).hexdigest() != policy["baseline_sha256"]:
        raise ContractError("Lifecycle audit baseline differs from its contract")
    baseline = json_document(baseline_raw, MAX_SNAPSHOT_BYTES)
    retained = private_text(args.audit_candidate, limit=MAX_SNAPSHOT_BYTES + 8192)
    report_pin = sha256(retained.encode()).hexdigest()
    if report_pin != digest(args.audit_candidate_sha256):
        raise ContractError("Destination audit capture differs from its pinned report")
    report = json_document(retained, MAX_SNAPSHOT_BYTES + 8192)
    scope = program.target_scope
    if (type(report) is not dict or set(report) != {"version", "program_sha256", "contract_sha256", "run", "target", "snapshot"}
            or type(report["version"]) is not int or report["version"] != 1
            or (report["program_sha256"], report["contract_sha256"], report["run"], report["target"])
            != (program.fingerprint, contract.fingerprint, reference.run, asdict(scope))):
        raise ContractError("Destination audit capture belongs to another program, target or run")
    candidate = report["snapshot"]
    comparison = compare_snapshots(baseline, candidate)
    selected = baseline["scope"]
    if ((selected["tenant_id"], selected["application_id"], selected["stream_id"])
            != (scope.tenant_id, scope.application_id, policy["stream_id"]) or comparison["state"] != "verified"):
        raise ContractError("Every registered baseline audit row must match the scoped destination snapshot")
    observed = utc(datetime.fromisoformat(candidate["observed_at"]))
    if observed > now:
        raise ContractError("Destination audit observation is ahead of the verifier clock")
    expiry = min(program.valid_until, observed + timedelta(seconds=policy["maximum_age_seconds"]))
    observation = {
        "method": audit_continuity.METHOD,
        "baseline_sha256": policy["baseline_sha256"],
        "candidate_sha256": sha256(canonical_json(candidate, limit=MAX_SNAPSHOT_BYTES).encode()).hexdigest(),
        "report_sha256": report_pin,
        "stream_id": selected["stream_id"],
        "environment_id": scope.environment_id,
        "resource_id": scope.resource_id,
        "baseline_observed_at": baseline["observed_at"],
        "candidate_observed_at": observed.isoformat(),
        **{key: comparison[key] for key in (
            "matched_records", "new_records", "missing_records", "changed_records", "provider_coverage",
        )},
    }
    audit_continuity.check_observation(observation, policy, program, observed_at=observed, valid_until=expiry)
    return bind_program_observation(program, contract.fingerprint, audit_continuity.OBLIGATION, observation,
                                    run=reference.run), observed, expiry
