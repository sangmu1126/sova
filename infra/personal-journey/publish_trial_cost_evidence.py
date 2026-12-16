"""Prepare a private console record for estimates of one completed AWS and GCP trial."""

from argparse import ArgumentParser
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path

from estimate_gcp_trial_cost import pinned_input
from sova.adapters.local_output import new_owned_output
from sova.domain.contracts import ContractError, digest, identifier, utc
from sova.service.direct_cloud_reads import TRIAL_COST_BASES, trial_cost_projection


def projection(receipt, monitoring, quotes, *, receipt_digest, monitoring_digest, now):
    if (receipt.get("scope") != "direct-private-order-canary" or receipt.get("passed") is not True
            or receipt.get("cleanup_verified") is not True or receipt.get("production_cutover") is not False
            or receipt.get("continuous_service_qualified") is not False or set(quotes) != set(TRIAL_COST_BASES)):
        raise ContractError("A completed and cleaned direct cloud trial is required")
    run_id = identifier(receipt["run_id"], "direct trial ID")
    bundle = digest(receipt["workload_bundle"].removeprefix("sha256:"))
    if (type(monitoring["unreconciled_attempts"]) is not int
            or (monitoring["run_id"], monitoring["workload_digest"], monitoring["unreconciled_attempts"]) != (run_id, bundle, 0)):
        raise ContractError("The HTTP observation belongs to another workload or trial")
    scope = (identifier(monitoring["tenant_id"]), identifier(monitoring["application_id"]))
    start, end = (utc(datetime.fromisoformat(receipt[field])) for field in ("started_at", "completed_at"))
    aws = quotes["aws"]
    providers = {}
    for provider, basis in TRIAL_COST_BASES.items():
        quote = quotes[provider]
        if (quote["kind"] != "estimated_" + basis or quote["currency"] != "USD"
                or quote["billed_cost_verified"] is not False or quote["authorizes_execution"] is not False
                or quote["source_sha256"]["run"] != receipt_digest
                or (quote["window_start"], quote["window_end"], quote["window_seconds"])
                != (start.isoformat(), end.isoformat(), aws["window_seconds"])):
            raise ContractError("Both estimates must refer to the same completed trial window")
        providers[provider] = {"basis": basis, "estimate_usd": quote["estimate_usd"]}
    raw = {"version": 1, "tenant_id": scope[0], "application_id": scope[1], "run_id": run_id,
           "observed_at": now.isoformat(), "monitoring_sha256": monitoring_digest, "trial_receipt_sha256": receipt_digest,
           "window_start": start.isoformat(), "window_end": end.isoformat(), "window_seconds": aws["window_seconds"],
           "currency": "USD", "providers": providers}
    trial_cost_projection(raw, scope, run_id, monitoring | {"record_sha256": monitoring_digest}, now)
    return raw


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("receipt", "monitoring", *TRIAL_COST_BASES):
        parser.add_argument("--" + name, type=Path, required=True)
        parser.add_argument("--" + name + "-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = {name: pinned_input(getattr(args, name), getattr(args, name + "_sha256"))
            for name in ("receipt", "monitoring", *TRIAL_COST_BASES)}
    record = projection(data.pop("receipt"), data.pop("monitoring"), data, receipt_digest=args.receipt_sha256,
                        monitoring_digest=args.monitoring_sha256, now=datetime.now(UTC))
    output = (json.dumps(record, sort_keys=True, indent=2) + "\n").encode()
    with new_owned_output(args.output, label="Direct trial cost record") as file:
        file.write(output)
    print(json.dumps({"record_sha256": sha256(output).hexdigest(), "window_seconds": record["window_seconds"],
                      "currency": "USD", "billed_cost_verified": False, "authorizes_execution": False}))


if __name__ == "__main__":
    main()
