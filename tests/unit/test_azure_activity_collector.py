from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from types import SimpleNamespace

import httpx
import pytest

from sova.adapters.azure_activity_collector import VERSION, AzureActivityCollector
from sova.adapters.azure_arm_inventory import ARM_SCOPE
from sova.domain.change_impact import ChangeKind
from sova.domain.contracts import ContractError
from sova.interfaces.cloud_audit import registration


ACCOUNT = "12345678-1234-4234-8234-123456789abc"
RESOURCE = f"/subscriptions/{ACCOUNT}/resourceGroups/my-group/providers/Microsoft.Compute/virtualMachines/peer"
URL = f"https://management.azure.com/subscriptions/{ACCOUNT}/providers/Microsoft.Insights/eventtypes/management/values"
NOW = datetime(2026, 12, 15, tzinfo=UTC)


def event(number=1, *, operation="Microsoft.Compute/virtualMachines/write", status="Succeeded"):
    return {"eventDataId": f"12345678-1234-4234-8234-{number:012d}", "eventTimestamp": "2026-12-14T23:59:31.1234567Z",
            "resourceId": RESOURCE, "subscriptionId": ACCOUNT, "operationName": {"value": operation},
            "status": {"value": status}, "claims": {"fixture": "never retained"}}


def response(rows, *, next_link=None):
    return httpx.Response(200, stream=httpx.ByteStream(json.dumps({"value": rows, "nextLink": next_link}).encode()))


def collector(handler, *, feed, authorize=lambda: True):
    def credential(scope):
        assert scope == ARM_SCOPE
        return SimpleNamespace(token="x" * 64, expires_on=int(NOW.timestamp()) + 60)

    return AzureActivityCollector(
        feed, subscription_id=ACCOUNT, credential=SimpleNamespace(get_token=credential), authorize=authorize,
        clock=lambda: NOW, tenant_id="organization", application_id="testing-app", collector_id="audit-azure",
        resources={RESOURCE: ["azure", "registered-vm"]}, lookback=timedelta(minutes=5),
        transport=httpx.MockTransport(handler),
    )


def test_registered_scope_records_normalized_events_from_all_pages_and_deduplicates():
    written = {}

    def record(observation, *, collector_id):
        assert collector_id == "audit-azure"
        if observation.event_id in written:
            assert written[observation.event_id] == observation
            return False
        written[observation.event_id] = observation
        return True

    def handler(request):
        assert request.method == "GET" and str(request.url.copy_with(query=None)) == URL
        assert request.headers["authorization"] == "Bearer " + "x" * 64
        assert request.url.params["api-version"] == VERSION
        assert request.url.params["$filter"].endswith(f"resourceUri eq '{RESOURCE}'")
        assert "claims" not in request.url.params["$select"]
        if "$skiptoken" not in request.url.params:
            return response([event(), event(2, status="Failed")], next_link=URL + "?$skiptoken=two")
        assert request.url.params["$skiptoken"] == "two"
        return response([event(), event(3, operation="Microsoft.Authorization/roleAssignments/write")])

    source = collector(handler, feed=SimpleNamespace(record=record))
    appended = source.poll()
    assert set(e.kind for e in appended) == {ChangeKind.RESOURCE, ChangeKind.POLICY}
    assert len(appended) == 2 and source.poll() == ()
    assert all(e.environment_id == "azure" and e.subject == "registered-vm"
               and e.event_id.startswith("audit-azure:azure-activity-v1:")
               and RESOURCE not in repr(e) and "never retained" not in repr(e) for e in appended)


@pytest.mark.parametrize("bad_page", (
    "foreign-host", "foreign-scope", "wrong-version", "wrong-filter", "repeated", "foreign-entity", "collision",
    "fraction-collision", "late", "fraction-late", "invalid-time",
))
def test_incomplete_or_out_of_scope_windows_append_no_records(bad_page):
    calls, writes = [], []
    link = URL + "?api-version=" + VERSION + "&$skiptoken=two"

    def handler(request):
        calls.append(request.url.host)
        if len(calls) == 1:
            cursor = link
            if bad_page == "foreign-host":
                cursor = cursor.replace("management.azure.com", "other.example")
            if bad_page == "foreign-scope":
                cursor = cursor.replace(ACCOUNT, "12345678-1234-4234-8234-abcdef123456")
            if bad_page == "wrong-version":
                cursor = cursor.replace(VERSION, "2025-04-01")
            if bad_page == "wrong-filter":
                cursor += "&$filter=other"
            return response([event()], next_link=cursor)
        item = event()
        if bad_page == "repeated":
            return response([item], next_link=link)
        if bad_page == "foreign-entity":
            item["resourceId"] += "-other"
        elif bad_page == "collision":
            item["operationName"] = {"value": "Microsoft.Compute/virtualMachines/delete"}
        elif bad_page == "fraction-collision":
            item["eventTimestamp"] = "2026-12-14T23:59:31.1234568Z"
        elif bad_page == "fraction-late":
            item["eventTimestamp"] = "2026-12-15T00:00:00.0000001Z"
        elif bad_page == "invalid-time":
            item["eventTimestamp"] = "2026-12-15T00:61:00Z"
        else:
            item["eventTimestamp"] = "2026-12-15T00:01:15Z"
        return response([item])

    with pytest.raises(ContractError):
        collector(handler, feed=SimpleNamespace(record=lambda e, **_: writes.append(e))).poll()
    rejected_on_first_page = bad_page in {"foreign-host", "foreign-scope", "wrong-version", "wrong-filter"}
    assert not writes and calls == ["management.azure.com"] * (1 if rejected_on_first_page else 2)


def test_azure_registration_rejects_resource_aliases_and_other_subscriptions(tmp_path):
    original = {"provider": "azure", "subscription_id": ACCOUNT, "tenant_id": "tenant", "application_id": "orders",
                "collector_id": "audit", "lookback_minutes": 5, "resources": {RESOURCE: ["azure", "peer"]}}
    path = tmp_path / "registration"

    def read(document):
        raw = json.dumps(document)
        path.write_text(raw)
        path.chmod(0o600)
        return registration(path, sha256(raw.encode()).hexdigest())

    assert read(original) == original
    for extra in (RESOURCE.lower(), RESOURCE.replace(ACCOUNT, "12345678-1234-4234-8234-abcdef123456")):
        with pytest.raises(ContractError):
            read(original | {"resources": original["resources"] | {extra: ["another", "peer"]}})
