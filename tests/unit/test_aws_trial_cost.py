"""Bind trial cost estimates to the EC2 instance type actually measured."""

from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path

import pytest

from sova.domain.contracts import ContractError


@pytest.fixture
def sources(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "infra/personal-journey"))
    aws = import_module("estimate_aws_trial_cost")
    now = datetime(2026, 12, 16, 1, tzinfo=UTC)
    run = {
        "scope": "aws-native-linux-vm", "purpose": "isolated-native-order-arrivals",
        "aws_account": aws.ACCOUNT, "aws_region": aws.REGION,
        "requested_instance_type": "c7i.large", "observed_instance_type": "c7i.large",
        "started_at": "2026-12-16T00:00:00Z", "completed_at": "2026-12-16T00:15:00Z",
        "provisioning_started": True, "aws_cleanup_verified": True, "local_access_key_absent": True,
        "remote_exit_code": 0,
    }
    prices = {}
    rates = {"ec2": "0.1008", "gp3": "0.096", "ipv4": "0.005"}
    for name, (service, usage, unit, family, attributes) in aws.METERS.items():
        if name == "ec2":
            usage = "APN2-BoxUsage:c7i.large"
            attributes = attributes | {"instanceType": "c7i.large"}
        price = {
            "serviceCode": service, "version": "20261215000000", "publicationDate": "2026-12-15T00:00:00Z",
            "product": {"sku": "SKU", "productFamily": family, "attributes": attributes | {"usagetype": usage}},
            "terms": {"OnDemand": {"SKU.TERM": {
                "sku": "SKU", "offerTermCode": "TERM", "termAttributes": {}, "effectiveDate": "2026-12-15T00:00:00Z",
                "priceDimensions": {"SKU.TERM.RATE": {
                    "rateCode": "SKU.TERM.RATE", "unit": unit, "beginRange": "0", "endRange": "Inf",
                    "appliesTo": [], "pricePerUnit": {"USD": rates[name]},
                }},
            }}},
        }
        prices[name] = [price]
    return aws, run, prices, now


def test_time_bound_estimate_uses_confirmed_non_burst_profile(sources):
    aws, run, prices, now = sources
    estimate = aws.estimate(run, prices, observed=now, now=now)
    assert estimate["window_seconds"] == 900
    assert estimate["configured_footprint"] == {"c7i_large_linux_shared": 1, "gp3_gib": 12, "public_ipv4_addresses": 1}
    assert estimate["estimate_usd"] == "0.02685000"
    assert estimate["billed_cost_verified"] is estimate["authorizes_execution"] is False


def test_trial_refuses_a_different_instance_or_price(sources):
    aws, run, prices, now = sources
    for candidate in (
        run | {"requested_instance_type": "t3.small"},
        run | {"observed_instance_type": "unregistered"},
        run | {"local_access_key_absent": False},
        run | {"remote_exit_code": 1},
        run | {"purpose": "workspace-journey", "aws_source_ready": True},
    ):
        with pytest.raises(ContractError):
            aws.estimate(candidate, prices, observed=now, now=now)
    attributes = prices["ec2"][0]["product"]["attributes"]
    attributes.update(instanceType="t3.small", usagetype="APN2-BoxUsage:t3.small")
    with pytest.raises(ContractError, match="exact AWS public usage rate"):
        aws.estimate(run, prices, observed=now, now=now)
    legacy = run | {"purpose": "workspace-journey", "aws_source_ready": True}
    del legacy["requested_instance_type"], legacy["observed_instance_type"]
    estimate = aws.estimate(legacy, prices, observed=now, now=now)
    assert estimate["configured_footprint"]["t3_small_linux_shared"] == 1
