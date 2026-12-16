"""Capture only the owned GCE instance and disk fields used in trial cost estimates."""

from argparse import ArgumentParser
from datetime import UTC, datetime
import json
import os
from pathlib import Path

from gcp_trial_source import LABEL, Source


def observe(source, expected_instance, *, clock=lambda: datetime.now(UTC)):
    instance_resource, disk_resource = source.resources[:2]
    instance, disk = (source.describe(resource) for resource in (instance_resource, disk_resource))
    if instance is None or disk is None:
        raise RuntimeError("The two owned GCP resources are not available for measurement")
    source.owned(instance_resource, instance)
    source.owned(disk_resource, disk)
    if instance["id"] != expected_instance or instance["status"] != "RUNNING":
        raise RuntimeError("The running GCP instance differs from the trial receipt")
    vm_fields = ("name", "id", "selfLink", "zone", "creationTimestamp", "status", "machineType")
    disk_fields = ("name", "selfLink", "zone", "creationTimestamp", "type", "sizeGb", "sourceImage", "licenses", "users")
    vm = {key: instance[key] for key in vm_fields}
    vm["scheduling"] = {key: instance["scheduling"][key] for key in ("provisioningModel", "preemptible")}
    vm["labels"] = {LABEL: instance["labels"][LABEL]}
    volume = {key: disk[key] for key in disk_fields}
    volume["labels"] = {LABEL: disk["labels"][LABEL]}
    vm["disks"] = [{key: item[key] for key in ("source", "boot", "autoDelete")} for item in instance["disks"]]
    vm["networkInterfaces"] = [{
        "stackType": item["stackType"], "ipv6AccessConfigs": bool(item.get("ipv6AccessConfigs")),
        "accessConfigs": [{key: config[key] for key in ("type", "natIP")} for config in item.get("accessConfigs", ())],
    } for item in instance["networkInterfaces"]]
    return {"format": "gcp_owned_compute_footprint_observation_v1", "source_run_id": source.run_id,
            "observed_at": clock().isoformat(), "provider_records": {"instances": vm, "disks": volume}}


def capture(source, expected_instance, output):
    if type(expected_instance) is not str or not expected_instance.isascii() or not expected_instance.isdecimal():
        raise ValueError("Expected the owned GCP peer instance ID")
    captured = observe(source, expected_instance)
    with output.open("x", encoding="utf-8") as file:
        json.dump(captured, file, indent=2)
        file.write("\n")


def main():
    from qualify_aws_gcp import cleanup_receipt

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", required=True, type=Path)
    parser.add_argument("--direction", required=True, choices=("aws-to-gcp", "gcp-to-aws"))
    args = parser.parse_args()
    os.umask(0o077)
    directory = args.artifacts.absolute()
    trial = cleanup_receipt(directory, args.direction)
    expected = trial.get("peer_instances", {}).get("gcp")
    if trial.get("cleanup_verified") is True:
        parser.error("Readback requires the current owned GCP peer in a running direct-cloud trial")
    capture(Source(directory, trial["run_id"], direct=True), expected, directory / "gcp-footprint.json")


if __name__ == "__main__":
    main()
