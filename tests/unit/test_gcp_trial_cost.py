"""Test configured meter matching and bounded public cost arithmetic."""

from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import pytest

from sova.domain.contracts import ContractError


@pytest.fixture
def inputs(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "infra/personal-journey"))
    estimator = import_module("estimate_gcp_trial_cost")
    project = "example-sova-fixture"
    run_id = "0123456789ab"
    name = "sova-aws-gcp-" + run_id
    zonal = estimator.COMPUTE_API + project + "/zones/" + estimator.ZONE
    vm_link, disk_link = zonal + "/instances/" + name, zonal + "/disks/" + name
    resource = dict(name=name, zone=zonal, labels={estimator.LABEL: run_id},
                    creationTimestamp="2026-12-15T00:00:02+00:00")
    vm = dict(resource, id="1234", selfLink=vm_link, status="RUNNING",
              machineType=zonal + "/machineTypes/e2-small",
              scheduling={"provisioningModel": "STANDARD", "preemptible": False},
              disks=[{"source": disk_link, "boot": True, "autoDelete": True}],
              networkInterfaces=[{"stackType": "IPV4_ONLY",
                                  "accessConfigs": [{"type": "ONE_TO_ONE_NAT", "natIP": "8.8.8.8"}]}])
    disk = dict(resource, selfLink=disk_link, type=zonal + "/diskTypes/pd-balanced", sizeGb="12",
                licenses=[estimator.COMPUTE_API + "debian-cloud/global/licenses/debian-13-trixie"],
                sourceImage=estimator.COMPUTE_API + "debian-cloud/global/images/" + estimator.GCE_IMAGE,
                users=[vm_link])
    run = {"scope": estimator.SCOPE, "gcp_project": project, "gcp_zone": estimator.ZONE,
           "run_id": run_id, "instance": "1234", "started_at": "2026-12-15T00:00:00+00:00",
           "completed_at": "2026-12-15T00:06:00+00:00", "provisioning_started": True,
           "gcp_source_ready": True, "gcp_cleanup_verified": True}
    footprint = {"format": "gcp_owned_compute_footprint_observation_v1", "source_run_id": run_id,
                 "observed_at": "2026-12-15T00:03:00+00:00", "provider_records": {"instances": vm, "disks": disk}}
    capture = "2026-12-15T00:05:00Z"
    prices = {
        "compute": {"retrieved_at": capture, "region": estimator.SEOUL,
                    "url": "https://cloud.google.com/products/compute/pricing/general-purpose",
                    "heading": ["Machine type", "vCPUs", "Memory", "Default (USD) 7754-699E-0EBF"],
                    "values": ["e2-small", "2", "2 GiB", "$0.02149143 / 1 hour"]},
        "disk": {"retrieved_at": capture, "region": estimator.SEOUL, "url": estimator.DISK_TABLE,
                 "heading": ["Type", "Price (USD)"],
                 "values": ["Balanced provisioned space", "$0.000178082 / 1 gibibyte hour"]},
        "ipv4": {"retrieved_at": capture, "region": "standard_vm", "url": estimator.IPV4_TABLE,
                 "heading": ["Item", "Price(USD)"],
                 "values": [estimator.IPV4_LABEL, "$0.005 / 1 hour, per 1 month / account"]},
    }
    return estimator, run, footprint, prices, project


def test_gcp_observed_footprint_estimates_only_the_three_verified_meters(inputs):
    estimator, run, footprint, prices, project = inputs
    report = estimator.estimate(run, footprint, prices, project=project, now=datetime(2026, 12, 15, 1, tzinfo=UTC))

    assert report["window_seconds"] == 360
    assert report["estimate_usd"] == "0.00286285"
    assert report["footprint"] == {"e2_small_linux_standard": 1, "pd_balanced_gib": 12, "external_ipv4_addresses": 1}
    assert report["billed_cost_verified"] is report["historical_rate_effective_date_verified"] is False
    assert report["authorizes_execution"] is False
    assert project not in str(report)
    assert "8.8.8.8" not in str(report)


def test_completed_cross_cloud_run_uses_only_its_own_observed_gcp_footprint(inputs):
    estimator, run, footprint, prices, project = inputs
    earlier = run["instance"]
    run.update(scope="direct-private-order-canary", peer_instances={"gcp": earlier}, passed=True, cleanup_verified=True,
               cleanup={"gcp": {"verified_absent": True}}, local_access_keys={"gcp": {"verified_absent": True}})
    now = datetime(2026, 12, 15, 1, tzinfo=UTC)
    assert estimator.estimate(run, footprint, prices, project=project, now=now)["billed_cost_verified"] is False
    for receipt in (run | {"peer_instances": {"gcp": "9999"}}, run | {"cleanup_verified": False}):
        with pytest.raises(ContractError):
            estimator.estimate(receipt, footprint, prices, project=project, now=now)


def test_combined_estimates_keep_both_provider_quotes_on_the_same_migration_window(inputs):
    from publish_trial_cost_evidence import projection

    _, native, _, _, _ = inputs
    receipt = native | {"scope": "direct-private-order-canary", "passed": True, "cleanup_verified": True,
        "production_cutover": False, "continuous_service_qualified": False, "workload_bundle": "sha256:" + "c" * 64}
    monitoring = {"run_id": receipt["run_id"], "workload_digest": "c" * 64, "unreconciled_attempts": 0,
                  "tenant_id": "test-tenant", "application_id": "orders", "observed_at": "2026-12-15T00:00:10+00:00"}
    window_start = receipt["started_at"]
    window_end = receipt["completed_at"]
    seconds = int((datetime.fromisoformat(window_end) - datetime.fromisoformat(window_start)).total_seconds())
    quote = {"currency": "USD", "billed_cost_verified": False, "authorizes_execution": False,
             "source_sha256": {"run": "a" * 64}, "window_start": window_start, "window_end": window_end,
             "window_seconds": seconds, "estimate_usd": "0.10000000"}
    quotes = {"aws": quote | {"kind": "estimated_configured_footprint"}, "gcp": quote | {"kind": "estimated_observed_footprint"}}
    options = {"receipt_digest": "a" * 64, "monitoring_digest": "b" * 64, "now": datetime(2026, 12, 15, 1, tzinfo=UTC)}
    result = projection(receipt, monitoring, quotes, **options)
    assert result["providers"]["gcp"] == {"basis": "observed_footprint", "estimate_usd": "0.10000000"}
    quotes["gcp"] |= {"source_sha256": {"run": "e" * 64}}
    with pytest.raises(ContractError, match="same completed trial window"):
        projection(receipt, monitoring, quotes, **options)


def test_footprint_capture_reads_ownership_and_omits_vm_metadata(inputs):
    _, run, footprint, _, _ = inputs
    from capture_cloud_trial_footprint import observe

    rows = footprint["provider_records"]
    rows["instances"]["metadata"] = {"items": [{"key": "startup-script", "value": "private-fixture-input"}]}
    rows["instances"]["labels"]["additional-label"] = "unrelated-vm-label"
    rows["disks"]["labels"]["additional-label"] = "unrelated-disk-label"
    calls = []
    source = SimpleNamespace(resources=("instances", "disks"), run_id=run["run_id"], describe=rows.get,
                             owned=lambda resource, row: calls.append((resource, row["name"])))
    stamp = datetime(2026, 12, 15, 0, 3, tzinfo=UTC)
    reported = observe(source, run["instance"], clock=lambda: stamp)
    assert calls == [(kind, rows[kind]["name"]) for kind in ("instances", "disks")]
    assert "private-fixture-input" not in str(reported)
    assert "additional-label" not in str(reported)
    with pytest.raises(RuntimeError, match="differs from the trial receipt"):
        observe(source, "9999", clock=lambda: stamp)


@pytest.mark.parametrize(("case", "message"), [
    ("scope", "exact, cleaned"),
    ("cleanup", "exact, cleaned"),
    ("sample-time", "trial window"),
    ("disk", "registered standard"),
    ("address", "external IPv4"),
    ("missing-meter", "rates are all required"),
    ("price-region", "registered Google Cloud profile"),
    ("disk-unit", "Exact flat USD"),
    ("old-price", "too far from the trial"),
])
def test_gcp_estimate_refuses_an_unverified_bound(inputs, case, message):
    estimator, run, footprint, prices, project = inputs
    instance = footprint["provider_records"]["instances"]
    disk = footprint["provider_records"]["disks"]
    if case == "scope":
        run["gcp_project"] = "another-sova-fixture"
    elif case == "cleanup":
        run["gcp_cleanup_verified"] = False
    elif case == "sample-time":
        footprint["observed_at"] = "2026-12-15T00:07:00+00:00"
    elif case == "disk":
        disk["sizeGb"] = "20"
    elif case == "address":
        instance["networkInterfaces"][0]["accessConfigs"][0]["natIP"] = "10.0.0.1"
    elif case == "missing-meter":
        del prices["ipv4"]
    elif case == "price-region":
        prices["disk"]["region"] = "Iowa (us-central1)"
    elif case == "disk-unit":
        prices["disk"]["values"][1] = "$0.13 / 1 gibibyte month"
    else:
        prices["ipv4"]["retrieved_at"] = "2026-12-01T00:00:00Z"
    with pytest.raises(ContractError, match=message):
        estimator.estimate(run, footprint, prices, project=project, now=datetime(2026, 12, 15, 1, tzinfo=UTC))
