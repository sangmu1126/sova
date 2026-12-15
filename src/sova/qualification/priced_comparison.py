"""Prepare a signed-program input from the exact reviewed estimate document."""

from datetime import datetime
from hashlib import sha256

from sova.adapters.kubernetes.https import private_text
from sova.domain import priced_comparison
from sova.domain.contracts import ContractError, utc
from sova.domain.json_documents import json_document
from sova.domain.migration_program import bind_program_observation, require_program_policy_channels
from sova.service.cost_comparison import read_cost_comparison


def read(args, reference, contract, program, *, now):
    spec = contract.document["spec"]
    require_program_policy_channels(program, spec)
    policy = spec["operations"].get(priced_comparison.POLICY_FIELD)
    if policy is None:
        raise ContractError("This service contract has no enrolled priced comparison")
    available = spec["availability"]
    scope = program.target_scope
    registration = {
        "file": args.cost_quotes,
        "record_sha256": policy["record_sha256"],
        "horizon_hours": policy["horizon_hours"],
        "workload_sha256": available["client_workload_profile"]["sha256"],
        "slo_sha256": priced_comparison.slo_fingerprint(available),
        "source_environment_id": program.source_scope.environment_id,
        "target_environment_id": scope.environment_id,
    }

    def load(path):
        raw = private_text(path, limit=65536)
        return json_document(raw, 65536), sha256(raw.encode()).hexdigest()

    quote = read_cost_comparison(registration, (scope.tenant_id, scope.application_id), now, load)
    if quote["state"] != "fresh":
        raise ContractError("The registered three-part cost estimate is unavailable or expired")
    checked = {
        "method": priced_comparison.METHOD,
        **{key: quote[key] for key in ("record_sha256", "currency", "period_hours", "horizon_hours",
                                      "source_resource_id", "target_resource_id")},
        **{key: registration[key] for key in ("workload_sha256", "slo_sha256")},
        "estimate_valid_until": quote["valid_until"],
    }
    expiry = min(program.valid_until, utc(datetime.fromisoformat(quote["valid_until"])))
    priced_comparison.check_observation(checked, policy, program, available, observed_at=now, valid_until=expiry)
    artifact = bind_program_observation(program, contract.fingerprint, priced_comparison.OBLIGATION, checked, run=reference.run)
    return artifact, expiry
