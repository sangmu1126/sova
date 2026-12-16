"""Apply pinned AWS public rates to the configured footprint of a completed owned trial."""

from argparse import ArgumentParser
from datetime import UTC, datetime
from decimal import Decimal, ROUND_CEILING, localcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import re

from aws_direct_trial import ACCOUNT, DEFAULT_INSTANCE_TYPE, REGION, SUSTAINED_INSTANCE_TYPE
from sova.adapters.kubernetes.https import private_text
from sova.domain.contracts import ContractError, digest, identifier, utc
from sova.domain.costs import amount
from sova.domain.json_documents import json_document


HOURS_PER_STORAGE_MONTH = 720
MAX_SCOPE_SECONDS = 7200
_MINIMUM_INSTANCE_SECONDS = 60
_QUANTUM = Decimal("0.00000001")
METERS = {
    "ec2": ("AmazonEC2", "APN2-BoxUsage:", "Hrs", "Compute Instance", {
        "regionCode": REGION, "capacitystatus": "Used", "operatingSystem": "Linux",
        "operation": "RunInstances", "tenancy": "Shared", "licenseModel": "No License required",
        "preInstalledSw": "NA", "marketoption": "OnDemand",
    }),
    "gp3": ("AmazonEC2", "APN2-EBS:VolumeUsage.gp3", "GB-Mo", "Storage",
            {"regionCode": REGION, "volumeApiName": "gp3", "group": "EBS Storage"}),
    "ipv4": ("AmazonVPC", "APN2-PublicIPv4:InUseAddress", "Hrs", None,
             {"regionCode": REGION, "group": "VPCPublicIPv4Address"}),
}
FOOTPRINTS = {DEFAULT_INSTANCE_TYPE: "t3_small_linux_shared", SUSTAINED_INSTANCE_TYPE: "c7i_large_linux_shared"}


def read_pinned(path, expected):
    if not Path(path).is_absolute():
        raise ContractError("Use a private absolute path for dated trial evidence")
    raw = private_text(path, limit=262144)
    if sha256(raw.encode()).hexdigest() != digest(expected):
        raise ContractError("The trial or public pricing file differs from its registered SHA-256")
    return json_document(raw, 262144)


def _timestamp(value):
    if type(value) is not str:
        raise ContractError("Aware AWS timestamp required")
    return utc(datetime.fromisoformat(value))


def flat_rate(name, entries, *, began, observed, instance_type=DEFAULT_INSTANCE_TYPE):
    service, usage, unit, family, required = METERS[name]
    if name == "ec2":
        usage += instance_type
        required = required | {"instanceType": instance_type}
    if type(entries) is not list or not 1 <= len(entries) <= 20 or any(type(item) is not dict for item in entries):
        raise ContractError("A complete bounded AWS catalog extract is required")
    matches = [entry for entry in entries if entry["product"]["attributes"]["usagetype"] == usage]
    if len(matches) != 1:
        raise ContractError("A single exact AWS public usage rate is required")
    price, = matches
    product = price["product"]
    if (price["serviceCode"] != service or product.get("productFamily") != family
            or any(product["attributes"].get(key) != expected for key, expected in required.items())
            or _timestamp(price["publicationDate"]) > observed):
        raise ContractError("AWS pricing scope or publication date differs")
    sku = identifier(product["sku"], "public AWS SKU")
    version = identifier(price["version"], "AWS catalog version")
    terms = price["terms"]["OnDemand"]
    if type(terms) is not dict or len(terms) != 1:
        raise ContractError("A single On-Demand pricing term is required")
    (key, term), = terms.items()
    if (term["sku"] != sku or term["termAttributes"] != {}
            or key != sku + "." + identifier(term["offerTermCode"])
            or _timestamp(term["effectiveDate"]) > began):
        raise ContractError("The AWS rate is conditional or was not effective during the trial")
    dimensions = term["priceDimensions"]
    if type(dimensions) is not dict or len(dimensions) != 1:
        raise ContractError("A single flat AWS rate dimension is required")
    (code, rate), = dimensions.items()
    if (rate["rateCode"] != code or not code.startswith(key + ".")
            or (rate["unit"], rate["beginRange"], rate["endRange"], rate["appliesTo"]) != (unit, "0", "Inf", [])
            or type(rate["pricePerUnit"]) is not dict or set(rate["pricePerUnit"]) != {"USD"}):
        raise ContractError("A flat USD public rate with the registered unit is required")
    raw = rate["pricePerUnit"]["USD"]
    if type(raw) is not str or not re.fullmatch(r"(?:0|[1-9][0-9]{0,18})(?:\.[0-9]{1,18})?", raw):
        raise ContractError("A bounded decimal AWS unit price is required")
    value = amount(Decimal(raw), "public AWS unit price")
    if value == 0:
        raise ContractError("Missing or zero trial unit rate")
    return value, {"sku": sku, "rate_code": code, "catalog_version": version, "unit": unit}


def estimate(run, price_records, *, observed, now):
    if type(run) is not dict:
        raise ContractError("The cleaned personal AWS trial is required")
    has_instance_claim = "requested_instance_type" in run or "observed_instance_type" in run
    if has_instance_claim and run.get("purpose") != "isolated-native-order-arrivals":
        raise ContractError("An explicit instance type requires the measured native trial receipt")
    instance_type = DEFAULT_INSTANCE_TYPE
    if run.get("scope") == "direct-private-order-canary":
        expected_instance = run.get("peer_instances", {}).get("aws", "")
        completed = (run.get("passed") is True and run.get("cleanup_verified") is True
                     and run.get("cleanup", {}).get("aws", {}).get("verified_absent") is True
                     and run.get("local_access_keys", {}).get("aws", {}).get("verified_absent") is True
                     and type(expected_instance) is str and re.fullmatch(r"i-(?:[0-9a-f]{8}|[0-9a-f]{17})", expected_instance))
    elif run.get("purpose") == "isolated-native-order-arrivals":
        instance_type = run.get("observed_instance_type")
        completed = (run.get("scope") == "aws-native-linux-vm" and instance_type == run.get("requested_instance_type")
                     and type(instance_type) is str and instance_type in FOOTPRINTS
                     and run.get("aws_cleanup_verified") is True and run.get("local_access_key_absent") is True
                     and type(run.get("remote_exit_code")) is int and run["remote_exit_code"] == 0)
    else:
        completed = (run.get("scope") == "aws-native-linux-vm" and run.get("aws_source_ready") is True
                     and run.get("aws_cleanup_verified") is True)
    if (not completed
            or run.get("aws_account") != ACCOUNT or run.get("aws_region") != REGION
            or run.get("provisioning_started") is not True
            or type(price_records) is not dict or price_records.keys() != METERS.keys()):
        raise ContractError("The cleaned personal AWS trial and all configured footprint rates are required")
    start, end = (_timestamp(run[key]) for key in ("started_at", "completed_at"))
    observed, now = utc(observed), utc(now)
    duration = end - start
    if not start < end <= observed <= now:
        raise ContractError("A completed and observed AWS trial window is required")
    seconds = duration.days * 86400 + duration.seconds + bool(duration.microseconds)
    if seconds > MAX_SCOPE_SECONDS:
        raise ContractError("The run exceeds the supported short trial window")
    with localcontext() as context:
        context.prec = 64
        hours = Decimal(max(seconds, _MINIMUM_INSTANCE_SECONDS)) / Decimal(3600)
        rows = []
        for name in METERS:
            value, public = flat_rate(name, price_records[name], began=start, observed=observed, instance_type=instance_type)
            quantity = hours * Decimal(12) / Decimal(HOURS_PER_STORAGE_MONTH) if name == "gp3" else hours
            rows.append({"meter": name, **public, "published_usd": format(value, "f"),
                         "window_estimate_usd": format((quantity * value).quantize(_QUANTUM, rounding=ROUND_CEILING), "f")})
        total = sum((Decimal(row["window_estimate_usd"]) for row in rows), Decimal(0))
    return {
        "kind": "estimated_configured_footprint", "currency": "USD", "region": REGION,
        "additional_transfer_usage_known": False, "billed_cost_verified": False, "authorizes_execution": False,
        "window_seconds": seconds, "window_start": start.isoformat(), "window_end": end.isoformat(),
        "collected_at": observed.isoformat(),
        "configured_footprint": {FOOTPRINTS[instance_type]: 1, "gp3_gib": 12, "public_ipv4_addresses": 1},
        "storage_month_assumption_hours": HOURS_PER_STORAGE_MONTH,
        "items": rows, "estimate_usd": format(total, "f"),
        "unmeasured": ["data_transfer", "account_discounts", "tax", "credits", "any_other_services"],
    }


def main():
    parser = ArgumentParser(description=__doc__)
    for key in ("run", *METERS):
        parser.add_argument("--" + key, type=Path, required=True)
        parser.add_argument("--" + key + "-sha256", required=True)
    parser.add_argument("--observed-at", type=_timestamp, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    run = read_pinned(args.run, args.run_sha256)
    pins = {key: getattr(args, key + "_sha256") for key in METERS}
    sources = {}
    for key, pin in pins.items():
        catalog = read_pinned(getattr(args, key), pin)
        if (set(catalog) != {"format", "records", "next_token"} or catalog["format"] != "aws_v1"
                or catalog["next_token"] is not None):
            raise ContractError("Complete AWS Price List Query API data required")
        sources[key] = catalog["records"]
    report = estimate(run, sources, observed=args.observed_at, now=datetime.now(UTC))
    report["source_sha256"] = {"run": args.run_sha256, **pins}
    with args.output.open("x", encoding="utf-8") as result:
        result.write(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"state": report["kind"], "currency": "USD", "estimate_usd": report["estimate_usd"]}))


if __name__ == "__main__":
    main()
