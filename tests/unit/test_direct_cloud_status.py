from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json

import pytest

from sova.domain.contracts import ContractError
from sova.service.direct_cloud_status import next_status, project_status
from sova.service.operational_reads import OperationalReadModels

SCOPE = ("tenant", "orders")
RUN = "run-1"
PROFILE = "a" * 64
NOW = datetime(2026, 12, 4, tzinfo=UTC)


def sample(at, aws="ok", *, previous=None, profile=PROFILE, end=None):
    return next_status(previous, scope=SCOPE, run_id=RUN, profile_sha256=profile, interval=5,
                       now=NOW + timedelta(seconds=at), checks={"aws": (aws, 12.0), "gcp": ("ok", 14.0)},
                       profile_expires_at=end)


def test_transient_failure_stale_and_restart_do_not_generate_false_recovery():
    result = sample(0)
    result = sample(5, "http_error", previous=result)
    assert not result["events"]
    result = sample(10, "unreachable", previous=result)
    result = sample(30, "http_error", previous=result)
    assert result["providers"]["aws"]["failed"] == 1
    result = sample(35, "http_error", previous=result)
    result = sample(40, "identity_mismatch", previous=result)
    assert [e["kind"] for e in result["events"]] == ["opened"]
    stale = project_status(result, SCOPE, RUN, PROFILE, NOW + timedelta(seconds=55))
    assert stale["providers"]["aws"]["status"] == stale["providers"]["gcp"]["status"] == "unknown"
    assert stale["events"] == result["events"]
    result = sample(60, previous=result)
    assert result["providers"]["aws"]["incident_since"] is not None
    result = sample(65, previous=result)
    assert [e["kind"] for e in result["events"]] == ["opened", "recovered"]


def test_refuses_a_restart_with_changed_identity_or_time():
    frame = sample(10)
    with pytest.raises(ContractError, match="configuration or clock"):
        sample(15, previous=frame, profile="b" * 64)
    with pytest.raises(ContractError, match="configuration or clock"):
        sample(5, previous=frame)


def test_periodic_profile_deadline_overrides_sample_ttl_and_cannot_be_extended():
    end = NOW + timedelta(seconds=12)
    legacy = sample(0)
    scoped = sample(5, previous=legacy, end=end)
    assert scoped["version"] == 2
    current = project_status(scoped, SCOPE, RUN, PROFILE, end - timedelta(milliseconds=1))
    assert current["state"] == "fresh"
    assert current["valid_until"] == end.isoformat()
    expired = project_status(scoped, SCOPE, RUN, PROFILE, end)
    assert expired["state"] == "historical"
    assert all(row["status"] == "unknown" for row in expired["providers"].values())
    with pytest.raises(ContractError, match="configuration or clock"):
        sample(10, previous=scoped, end=end + timedelta(seconds=5))
    with pytest.raises(ContractError, match="configuration or clock"):
        sample(10, previous=scoped)
    with pytest.raises(ContractError, match="outside the periodic profile lifetime"):
        sample(12, previous=scoped, end=end)


def write(path, value):
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    return str(path)


def billing():
    return {"version": 1, "tenant_id": SCOPE[0], "application_id": SCOPE[1], "run_id": RUN,
            "observed_at": NOW.isoformat(), "start": "2026-12-04", "end_exclusive": "2026-12-05", "providers": {
                "aws": {"source": "aws_cost_explorer", "status": "unavailable", "amount": None,
                        "currency": None, "reason": "allocation_tag_not_active"},
                "gcp": {"source": "gcp_bigquery_export", "status": "unavailable", "amount": None,
                        "currency": None, "reason": "no_visible_export_dataset"},
            }}


def read(tmp_path, period, bill):
    return OperationalReadModels([{
        "tenant_id": SCOPE[0], "application_id": SCOPE[1], "health": None, "cost": None,
        "cross_cloud": {"run_id": RUN, "monitoring_file": None, "pricing_file": None,
                        "periodic": {"file": write(tmp_path / "health.json", period), "profile_sha256": PROFILE},
                        "billing_file": write(tmp_path / "cost.json", bill)},
    }], clock=lambda: NOW).read(*SCOPE)


def test_unavailable_billing_has_no_amount_and_preserves_valid_probes(tmp_path):
    frame = read(tmp_path, sample(0), billing())
    cross_cloud = frame["cross_cloud"]
    assert frame["authorizes_execution"] is False
    assert cross_cloud["periodic"]["providers"]["gcp"]["status"] == "normal"
    assert cross_cloud["billing"]["providers"]["aws"]["amount"] is None
    assert cross_cloud["billing"]["providers"]["gcp"]["reason"] == "no_visible_export_dataset"
    assert cross_cloud["periodic"]["record_sha256"] == sha256((tmp_path / "health.json").read_bytes()).hexdigest()


@pytest.mark.parametrize("mutation", ["scope", "price_zero", "currency"])
def test_billing_scope_and_amount_cannot_be_fabricated(tmp_path, mutation):
    bill = billing()
    if mutation == "scope":
        bill["run_id"] = "other"
    elif mutation == "price_zero":
        bill["providers"]["aws"].update(status="provisional", amount="0", currency="USD", reason=None)
    else:
        bill["providers"]["aws"].update(status="reported", amount="12.00", currency="JPY", reason=None)
    frame = read(tmp_path, sample(0), bill)["cross_cloud"]
    assert frame["billing"]["state"] == "unavailable"
    assert frame["periodic"]["state"] == "fresh"


def test_wrong_periodic_profile_never_marks_environment_healthy(tmp_path):
    frame = read(tmp_path, sample(0, profile="b" * 64), billing())["cross_cloud"]
    assert frame["periodic"]["state"] == "unavailable"
    assert frame["billing"]["state"] == "fresh"


def test_registered_billing_refuses_replaced_bytes_or_another_period(tmp_path):
    bill = billing()
    bill["providers"]["aws"].update(status="reported", amount="12.345678901", currency="USD", reason=None)
    bill_path = tmp_path / "billing.json"
    pinned = {"file": write(bill_path, bill), "record_sha256": sha256(bill_path.read_bytes()).hexdigest(),
              "start": bill["start"], "end_exclusive": bill["end_exclusive"]}
    cross_cloud = {"run_id": RUN, "monitoring_file": None, "pricing_file": None, "billing": pinned}

    def model(**registration):
        return OperationalReadModels([{"tenant_id": SCOPE[0], "application_id": SCOPE[1], "health": None, "cost": None,
            "cross_cloud": cross_cloud | registration}], clock=lambda: NOW)

    current = model()
    assert current.read(*SCOPE)["cross_cloud"]["billing"]["providers"]["aws"]["amount"] == "12.345678901"
    assert "cross_cloud" not in current.read("other-tenant", SCOPE[1])
    rejected = {"state": "unavailable", "reason": "collector_record_invalid_or_unreadable"}
    assert model(billing=pinned | {"start": "2026-12-03"}).read(*SCOPE)["cross_cloud"]["billing"] == rejected
    with pytest.raises(ContractError, match="Select one"):
        model(billing_file=str(bill_path))
    with pytest.raises(ContractError, match="bounded UTC billing interval"):
        model(billing=pinned | {"start": "20261204"})

    bill["providers"]["aws"]["amount"] = "99.99999"
    write(bill_path, bill)
    assert current.read(*SCOPE)["cross_cloud"]["billing"] == rejected
