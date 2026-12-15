"""Capture only the owned GCE instance and disk fields used in trial cost estimates."""

from argparse import ArgumentParser
from datetime import UTC, datetime
import json
import os
from pathlib import Path

from gcp_trial_source import Source
from qualify_aws_gcp import cleanup_receipt


def observe(source, expected_instance, *, clock=lambda: datetime.now(UTC)):
    instance_resource, disk_resource = source.resources[:2]
    instance, disk = (source.describe(resource) for resource in (instance_resource, disk_resource))
    if instance is None or disk is None:
        raise RuntimeError("The two owned GCP resources are not available for measurement")
    source.owned(instance_resource, instance)
    source.owned(disk_resource, disk)
    if instance["id"] != expected_instance or instance["status"] != "RUNNING":
        raise RuntimeError("The running GCP instance differs from the trial receipt")
    vm_fields = ("name", "id", "selfLink", "zone", "labels", "creationTimestamp", "status", "machineType", "scheduling")
    disk_fields = ("name", "selfLink", "zone", "labels", "creationTimestamp", "type", "sizeGb", "sourceImage", "licenses", "users")
    vm = {key: instance[key] for key in vm_fields}
    vm["disks"] = [{key: item[key] for key in ("source", "boot", "autoDelete")} for item in instance["disks"]]
    vm["networkInterfaces"] = [{
        "stackType": item["stackType"], "ipv6AccessConfigs": bool(item.get("ipv6AccessConfigs")),
        "accessConfigs": [{key: config[key] for key in ("type", "natIP")} for config in item.get("accessConfigs", ())],
    } for item in instance["networkInterfaces"]]
    return {"format": "gcp_owned_compute_footprint_observation_v1", "source_run_id": source.run_id,
            "observed_at": clock().isoformat(), "provider_records": {"instances": vm, "disks": {key: disk[key] for key in disk_fields}}}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", required=True, type=Path)
    parser.add_argument("--direction", required=True, choices=("aws-to-gcp", "gcp-to-aws"))
    args = parser.parse_args()
    os.umask(0o077)
    directory = args.artifacts.absolute()
    trial = cleanup_receipt(directory, args.direction)
    expected = trial.get("peer_instances", {}).get("gcp")
    if type(expected) is not str or not expected.isascii() or not expected.isdecimal() or trial.get("cleanup_verified") is True:
        parser.error("Readback requires the current owned GCP peer in a running direct-cloud trial")
    captured = observe(Source(directory, trial["run_id"], direct=True), expected)
    with (directory / "gcp-footprint.json").open("x") as file:
        json.dump(captured, file, indent=2)
        file.write("\n")


if __name__ == "__main__":
    main()
