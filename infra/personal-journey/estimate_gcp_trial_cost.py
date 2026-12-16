"""Estimate the observed Compute Engine footprint from dated public rates."""

from argparse import ArgumentParser
from datetime import UTC, datetime, timedelta
from decimal import Decimal, ROUND_CEILING, localcontext
from hashlib import sha256
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import re

from direct_cloud_pricing import gcp_price
from gcp_trial_source import GCE_IMAGE, NATIVE_TRIAL_SCOPE as SCOPE
from gcp_trial_source import LABEL, PROJECT, REGION, ZONE
from sova.adapters.kubernetes.https import private_text
from sova.domain.contracts import ContractError, digest, utc
from sova.domain.json_documents import json_document


SEOUL = "Seoul (asia-northeast3)"
COMPUTE_API = "https://www.googleapis.com/compute/v1/projects/"
DISK_TABLE = "https://cloud.google.com/compute/disks-image-pricing"
IPV4_TABLE = "https://cloud.google.com/vpc/network-pricing"
IPV4_LABEL = "Static and ephemeral IP addresses in use on standard VM instances"
MAX_RUN_SECONDS = 7200
MAX_PRICE_AGE = timedelta(hours=24)
PER_ITEM_PRECISION = Decimal("0.00000001")


def timestamp(value):
    if type(value) is not str:
        raise ContractError("An ISO 8601 time with UTC offset is required")
    return utc(datetime.fromisoformat(value))


def pinned_input(path, fingerprint):
    if not path.is_absolute():
        raise ContractError("Use absolute private paths for trial evidence")
    raw = private_text(path, limit=262144)
    if sha256(raw.encode()).hexdigest() != digest(fingerprint):
        raise ContractError("Input differs from its registered SHA-256")
    return json_document(raw, 262144)


def verified_footprint(run, sample, *, project, start, end):
    run_id = run["run_id"]
    if run.get("scope") == "direct-private-order-canary":
        completed = (run.get("passed") is True and run.get("cleanup_verified") is True
                     and run.get("cleanup", {}).get("gcp", {}).get("verified_absent") is True
                     and run.get("local_access_keys", {}).get("gcp", {}).get("verified_absent") is True)
        expected_instance = run.get("peer_instances", {}).get("gcp")
    else:
        completed = (run.get("scope") == SCOPE and run.get("gcp_source_ready") is True
                     and run.get("gcp_cleanup_verified") is True)
        expected_instance = run.get("instance")
    if (not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project)
            or not re.fullmatch(r"[0-9a-f]{12}", run_id)
            or (run["gcp_project"], run["gcp_zone"]) != (project, ZONE)
            or run.get("provisioning_started") is not True or not completed
            or type(expected_instance) is not str or not re.fullmatch(r"[0-9]{1,24}", expected_instance)):
        raise ContractError("An exact, cleaned personal Compute Engine trial is required")
    observed = timestamp(sample["observed_at"])
    if (sample["format"] != "gcp_owned_compute_footprint_observation_v1"
            or sample["source_run_id"] != run_id or not start <= observed <= end
            or set(sample["provider_records"]) != {"instances", "disks"}):
        raise ContractError("The provider sample does not belong to the trial window")

    vm, disk = (sample["provider_records"][kind] for kind in ("instances", "disks"))
    name = "sova-aws-gcp-" + run_id
    zonal = COMPUTE_API + project + "/zones/" + ZONE
    vm_link, disk_link = zonal + "/instances/" + name, zonal + "/disks/" + name
    for resource, link in ((vm, vm_link), (disk, disk_link)):
        if (resource["name"] != name or resource["selfLink"] != link
                or resource["zone"] != zonal or resource["labels"].get(LABEL) != run_id
                or not start <= timestamp(resource["creationTimestamp"]) <= observed):
            raise ContractError("Provider resource scope differs")
    image = COMPUTE_API + "debian-cloud/global/images/" + GCE_IMAGE
    license = COMPUTE_API + "debian-cloud/global/licenses/debian-13-trixie"
    if (vm["id"] != expected_instance or vm["status"] != "RUNNING"
            or vm["machineType"] != zonal + "/machineTypes/e2-small"
            or vm["scheduling"]["provisioningModel"] != "STANDARD"
            or vm["scheduling"]["preemptible"] is not False
            or disk["type"] != zonal + "/diskTypes/pd-balanced" or disk["sizeGb"] != "12"
            or disk["sourceImage"] != image or disk["licenses"] != [license] or disk["users"] != [vm_link]):
        raise ContractError("Only the registered standard VM and balanced Debian boot disk are supported")

    attached, = vm["disks"]
    interface, = vm["networkInterfaces"]
    address, = interface["accessConfigs"]
    if (attached["source"] != disk_link or attached["boot"] is not True or attached["autoDelete"] is not True
            or interface["stackType"] != "IPV4_ONLY" or interface.get("ipv6AccessConfigs")
            or address["type"] != "ONE_TO_ONE_NAT" or type(address["natIP"]) is not str
            or not IPv4Address(address["natIP"]).is_global):
        raise ContractError("The registered boot disk and one external IPv4 address are required")
    return observed


def selected_rate(kind, data, *, now):
    observed = timestamp(data["retrieved_at"])
    if not observed <= now:
        raise ContractError("The price capture cannot be in the future")
    if kind == "compute":
        raw, _ = gcp_price(data, now)
    else:
        if kind == "disk":
            expected = (DISK_TABLE, SEOUL, ["Type", "Price (USD)"], "Balanced provisioned space")
            pattern = r"\$(\d+(?:\.\d+)?) / 1 gibibyte hour"
        else:
            expected = (IPV4_TABLE, "standard_vm", ["Item", "Price(USD)"], IPV4_LABEL)
            pattern = r"\$(\d+(?:\.\d+)?) / 1 hour, per 1 month / account"
        label, cell = data["values"]
        if (data["url"], data["region"], data["heading"], label) != expected:
            raise ContractError("The price row is outside the registered Google Cloud profile")
        match = re.fullmatch(pattern, cell)
        if match is None:
            raise ContractError("Exact flat USD hourly or disk capacity rate required")
        raw = match[1]
    if not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,18})?", raw) or not 0 < Decimal(raw) < 1000:
        raise ContractError("A bounded positive public rate is required")
    return Decimal(raw), observed


def estimate(run, footprint, prices, *, project, now):
    start, end = (timestamp(run[key]) for key in ("started_at", "completed_at"))
    now = utc(now)
    if not start < end <= now or end - start > timedelta(seconds=MAX_RUN_SECONDS):
        raise ContractError("A completed short trial is required")
    observed = verified_footprint(run, footprint, project=project, start=start, end=end)
    if set(prices) != {"compute", "disk", "ipv4"}:
        raise ContractError("Compute, disk and IPv4 public rates are all required")

    elapsed = end - start
    seconds = elapsed.days * 86400 + elapsed.seconds + bool(elapsed.microseconds)
    with localcontext() as context:
        context.prec = 36
        hours = Decimal(max(seconds, 60)) / Decimal(3600)
        items = []
        for kind in ("compute", "disk", "ipv4"):
            rate, collected = selected_rate(kind, prices[kind], now=now)
            if not end - MAX_PRICE_AGE <= collected <= end + MAX_PRICE_AGE:
                raise ContractError("The documented price was captured too far from the trial")
            quantity = hours * 12 if kind == "disk" else hours
            estimate_usd = (rate * quantity).quantize(PER_ITEM_PRECISION, rounding=ROUND_CEILING)
            items.append({"meter": kind, "published_rate_usd": str(rate),
                          "unit": "gibibyte_hour" if kind == "disk" else "hour",
                          "collected_at": collected.isoformat(),
                          "window_estimate_usd": str(estimate_usd)})
        total = sum((Decimal(item["window_estimate_usd"]) for item in items), Decimal(0))
    return {
        "kind": "estimated_observed_footprint", "currency": "USD", "provider": "gcp", "region": REGION,
        "window_seconds": seconds, "window_start": start.isoformat(), "window_end": end.isoformat(),
        "footprint_observed_at": observed.isoformat(),
        "footprint": {"e2_small_linux_standard": 1, "pd_balanced_gib": 12, "external_ipv4_addresses": 1},
        "items": items, "estimate_usd": str(total), "historical_rate_effective_date_verified": False,
        "billed_cost_verified": False, "authorizes_execution": False,
        "unmeasured": ["network_transfer", "account_discounts", "tax", "credits", "any_other_services"],
    }


def main():
    parser = ArgumentParser(description=__doc__)
    fields = ("run", "footprint", "compute", "disk", "ipv4")
    for field in fields:
        parser.add_argument("--" + field, type=Path, required=True)
        parser.add_argument("--" + field + "-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        hashes = {field: getattr(args, field + "_sha256") for field in fields}
        data = {field: pinned_input(getattr(args, field), hashes[field]) for field in fields}
        report = estimate(data.pop("run"), data.pop("footprint"), data, project=PROJECT, now=datetime.now(UTC))
    except (ContractError, ValueError, TypeError, KeyError, OSError):
        parser.error("The private evidence, selected price rows or owned trial scope could not be verified")
    report["source_sha256"] = hashes
    os.umask(0o077)
    with args.output.open("x", encoding="utf-8") as output:
        output.write(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"state": report["kind"], "currency": "USD", "estimate_usd": report["estimate_usd"]}))


if __name__ == "__main__":
    main()
