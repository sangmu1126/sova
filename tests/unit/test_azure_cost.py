"""Azure cost protocol fixtures never call an account or create resources."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json

import httpx
import pytest

from sova.adapters.azure_arm_inventory import ARM_SCOPE
from sova.domain.contracts import ContractError, canonical_json
from sova.interfaces.azure_cost import collect_registered_azure_cost
from sova.service.direct_cloud_reads import read_cross_cloud


SUBSCRIPTION = "12345678-1234-4234-8234-123456789abc"
GROUP = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-cost"
RESOURCE = GROUP + "/providers/Microsoft.Compute/virtualMachines/order-test"
PROVIDER_RESULT = GROUP + "/providers/Microsoft.CostManagement/query/abcdef12-1234-4234-8234-123456789abc"


@pytest.fixture
def pinned_cost(tmp_path):
    clock = datetime(2026, 12, 15, tzinfo=UTC)
    spec = {
        "version": 1, "run_id": "cost-run", "start": "2026-12-09", "end_exclusive": "2026-12-11", "currency": "JPY",
        "tag_keys": {"tenant": "tenant-id", "application": "service-id", "environment": "environment", "run": "cost-run-id"},
        "arm": {"version": 1, "subscription": SUBSCRIPTION, "resource_group": "rg-cost",
                "kind": "Microsoft.Compute/virtualMachines", "name": "order-test", "region": "japaneast",
                "scope": {"tenant_id": "org", "application_id": "orders", "environment_id": "azure-dev",
                          "resource_id": RESOURCE},
                "valid_until": (clock + timedelta(minutes=2)).isoformat()},
    }

    def owned(name, value):
        path = tmp_path / name
        path.write_text(canonical_json(value, limit=16384))
        path.chmod(0o600)
        return path

    registration = owned("registration.json", spec)
    token = owned("credential", {"scope": ARM_SCOPE, "token": "x" * 64, "expires_on": int(clock.timestamp()) + 60})
    return registration, sha256(registration.read_bytes()).hexdigest(), token, clock


def payload(rows=()):
    return {
        "id": PROVIDER_RESULT, "type": "microsoft.costmanagement/Query",
        "properties": {"nextLink": None, "columns": [
            {"name": name, "type": kind}
            for name, kind in (("ResourceId", "String"), ("Currency", "String"),
                               ("PreTaxCost", "Number"), ("UsageDate", "Number"))
        ], "rows": list(rows)},
    }


def read_cost(pinned_cost, handler):
    registration, pin, token, now = pinned_cost
    return collect_registered_azure_cost(registration, pin, token, clock=lambda: now,
                                        transport=httpx.MockTransport(handler))


def test_pinned_daily_query_projects_only_the_attributable_amount(pinned_cost):
    def handler(request):
        assert request.method == "POST" and request.url.host == "management.azure.com"
        assert request.url.path == PROVIDER_RESULT.rsplit("/", 1)[0]
        assert request.url.params["api-version"] == "2025-03-01"
        assert request.headers["authorization"] == "Bearer " + "x" * 64
        query = json.loads(request.content)
        assert query["timePeriod"] == {"from": "2026-12-09T00:00:00+00:00", "to": "2026-12-10T23:59:59+00:00"}
        assert query["dataset"]["filter"]["and"] == [
            {"dimensions": {"name": "ResourceId", "operator": "In", "values": [RESOURCE]}},
            *({"tags": {"name": key, "operator": "In", "values": [value]}}
              for key, value in (("tenant-id", "org"), ("service-id", "orders"), ("environment", "azure-dev"),
                                 ("cost-run-id", "cost-run"))),
        ]
        response = payload([[RESOURCE.lower(), "JPY", "exact", 20261209],
                            [RESOURCE, "JPY", "-fraction", 20261210]])
        encoded = json.dumps(response).replace('"exact"', "1.123456789012345678").replace('"-fraction"', "-0.000000000000000001")
        return httpx.Response(200, stream=httpx.ByteStream(encoded.encode()))

    raw = read_cost(pinned_cost, handler)
    assert raw["providers"]["azure"] == {
        "source": "azure_cost_management", "status": "provisional", "currency": "JPY",
        "amount": "1.123456789012345677", "reason": None,
    }
    assert RESOURCE not in json.dumps(raw)
    spec = {"monitoring_file": None, "pricing_file": None, "billing_file": "/owned-billing", "run_id": "cost-run"}
    frames = read_cross_cloud(spec, ("org", "orders"), pinned_cost[3], lambda _: (raw, "a" * 64))
    assert frames["billing"]["providers"] == raw["providers"]
    assert frames["billing"]["complete_tco"] is False
    assert read_cross_cloud(spec, ("org", "someone-else"), pinned_cost[3],
                            lambda _: (raw, "a" * 64))["billing"]["state"] == "unavailable"


@pytest.mark.parametrize("mutation", ("wrong-resource", "wrong-scope", "mixed-currency", "duplicate", "next-page", "later"))
def test_azure_cost_rejects_incomplete_or_differently_scoped_responses(pinned_cost, mutation):
    response = payload([[RESOURCE, "JPY", 2, 20261209], [RESOURCE, "JPY", 1, 20261210]])
    properties = response["properties"]
    if mutation == "wrong-resource":
        properties["rows"][1][0] += "-other"
    elif mutation == "wrong-scope":
        response["id"] = PROVIDER_RESULT.replace("rg-cost", "other")
    elif mutation == "mixed-currency":
        properties["rows"][1][1] = "USD"
    elif mutation == "duplicate":
        properties["rows"][1][3] = 20261209
    elif mutation == "next-page":
        properties["nextLink"] = "https://management.azure.com/next"
    else:
        properties["rows"][1][3] = 20261211
    with pytest.raises(ContractError):
        read_cost(pinned_cost, lambda _: httpx.Response(200, stream=httpx.ByteStream(json.dumps(response).encode())))


def test_azure_undefined_cost_and_changed_registration_stay_unavailable(pinned_cost):
    original = read_cost(pinned_cost, lambda _: httpx.Response(204))
    row = original["providers"]["azure"]
    assert row["status"] == "unavailable" and row["amount"] is None and row["currency"] is None

    def changed(_):
        pinned_cost[0].write_text("{}")
        return httpx.Response(204)

    with pytest.raises(ContractError):
        read_cost(pinned_cost, changed)
