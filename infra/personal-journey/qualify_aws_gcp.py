"""Run and dispose a fresh personal EC2 and GCE pair for one migration direction."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re
import signal
import stat
from subprocess import TimeoutExpired
from uuid import uuid4

from botocore.exceptions import ClientError

from aws_direct_trial import ACCOUNT, REGION as AWS_REGION, AWSPeer, aws_trial_role_lock
from capture_cloud_trial_footprint import capture
from gcp_rke2_canary import TENANT, TrialConfig, gce, reserve
from gcp_trial_source import PROJECT, ZONE, Source, cloud, save
from qualify_gcp_rke2 import confirm_private_peer, interrupted, perform
from sova.adapters.kubernetes.https import private_text
from sova.domain.json_documents import json_document
from workspace_source_orders import retire_workspace_access_key

DIRECTIONS = {"aws-to-gcp": ("aws", "gcp"), "gcp-to-aws": ("gcp", "aws")}
GCE_IMAGE = "debian-13-trixie-v20261202"


def reconcile(make_aws, gcp, report):
    # An error in one provider must leave the other provider's cleanup active.
    def cleanup_aws():
        aws = make_aws()
        remaining = aws.cleanup()
        if not any(remaining.values()) and report.get("aws_access_mode") == "temporary-eice-role":
            aws.remove_temporary_role(report.get("aws_temporary_role_id"))
        return remaining

    def checked(cleanup):
        try:
            remaining = cleanup()
            return {"verified_absent": not any(remaining.values())}
        except Exception as error:
            failure = {"verified_absent": False, "error_type": type(error).__name__}
            if isinstance(error, ClientError):
                failure["operation"] = error.operation_name
                failure["error_code"] = error.response["Error"]["Code"]
            return failure

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = {"aws": pool.submit(checked, cleanup_aws), "gcp": pool.submit(checked, gcp.cleanup)}
        report["cleanup"] = {provider: task.result() for provider, task in pending.items()}
    return all(item["verified_absent"] for item in report["cleanup"].values())


def retire_access_keys(directory):
    result = {}
    for provider, name in (("aws", "aws-ssh"), ("gcp", "source-ssh")):
        try:
            result[provider] = {"verified_absent": retire_workspace_access_key(directory / name)}
        except (OSError, RuntimeError) as error:
            result[provider] = {"verified_absent": False, "error_type": type(error).__name__}
    return result


def cleanup_receipt(directory, direction):
    info = directory.stat()
    if (directory.resolve(strict=True) != directory or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise ValueError("Cleanup requires the run owner's private directory")
    report = json_document(private_text(directory / "result.json", limit=65536), 65536)
    if (type(report) is not dict or type(report.get("schema_version")) is not int
            or report["schema_version"] != 1 or report.get("direction") != direction
            or report.get("provisioning_started") is not True or report.get("scope") != "direct-private-order-canary"
            or (report.get("aws_account"), report.get("aws_region")) != (ACCOUNT, AWS_REGION)
            or (report.get("gcp_project"), report.get("gcp_zone")) != (PROJECT, ZONE)
            or type(report.get("run_id")) is not str or not re.fullmatch(r"[0-9a-f]{12}", report["run_id"])):
        raise ValueError("Cleanup requires the exact private execution receipt")
    return report


def measure_gcp_footprint(directory, source, expected_instance):
    try:
        capture(source, expected_instance, directory / "gcp-footprint.json")
    except InterruptedError:
        raise
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, TimeoutExpired) as error:
        return {"state": "UNKNOWN", "error_type": type(error).__name__}
    return {"state": "OBSERVED", "artifact": "gcp-footprint.json"}


def run(directory, direction, profile, cleanup_only=False, preflight_only=False,
        allow_temporary_eice_role=False, measure=False, periodic=False, online_cdc=False, intake_postgres=None,
        observe_gcp_footprint=False):
    os.umask(0o077)
    directory = Path(os.path.abspath(directory))
    path = directory / "result.json"
    if cleanup_only:
        report = cleanup_receipt(directory, direction)
    else:
        directory.mkdir(mode=0o700, exist_ok=False)
        report = {
            "schema_version": 1, "run_id": uuid4().hex[:12], "direction": direction,
            "aws_account": ACCOUNT, "aws_region": AWS_REGION, "gcp_project": PROJECT, "gcp_zone": ZONE,
            "scope": "direct-private-order-canary", "provisioning_started": False, "preflight_passed": False,
            "started_at": datetime.now(UTC).isoformat(), "passed": False, "cleanup": {},
            "checks": {}, "http_checks": {}, "http_refusals": {}, "steps": [],
            "strategy": "snapshot-cdc" if online_cdc else "offline-copy",
            "durable_intake_requested": intake_postgres is not None,
            "production_cutover": False, "continuous_service_qualified": False,
        }
        save(path, report)

    gcp = Source(directory, report["run_id"], direct=True)

    def make_aws():
        return AWSPeer(directory, report["run_id"], profile)

    def phase(name):
        report["phase"] = name
        report["phase_at"] = datetime.now(UTC).isoformat()
        save(path, report)

    try:
        if not cleanup_only:
            if measure:
                from direct_cloud_monitor import DirectCloudMonitor
            if periodic:
                from qualify_periodic_cloud_probes import periodic_trial

            aws = make_aws()
            image = aws.preflight()
            role = aws.get_eice_role()
            if role is None and not allow_temporary_eice_role and not preflight_only:
                raise RuntimeError("EC2 Instance Connect role is absent, explicit temporary role mode is required")
            report["aws_access_mode"] = (
                "existing-eice-role" if role is not None
                else "temporary-eice-role" if allow_temporary_eice_role
                else "eice-role-absent"
            )
            gcp.preflight()
            gce_image = cloud("compute", "images", "describe", GCE_IMAGE, project="debian-cloud")
            if (gce_image.get("name") != GCE_IMAGE or gce_image.get("status") != "READY"
                    or gce_image.get("architecture") != "X86_64"):
                raise RuntimeError("Pinned GCE Debian x86_64 image differs")
            if any(aws.inventory().values()):
                raise RuntimeError("AWS scope must be empty before creation")
            report.update({"preflight_passed": True, "provisioning_ready": role is not None or allow_temporary_eice_role,
                           "aws_image": image["ImageId"], "gcp_image": GCE_IMAGE})
            if not preflight_only:
                report["provisioning_started"] = True
                phase("aws_provisioning")
                if role is None:
                    report["aws_temporary_role_id"] = aws.prepare_temporary_role()
                    save(path, report)
                instance, endpoint = aws.provision(image)
                report["peer_instances"] = {"aws": instance}
                config = TrialConfig(directory, report["run_id"], scope="aws-gcp")
                if online_cdc:
                    config.enable_direct_replication()
                report["workload_bundle"] = config.source_digest
                phase("aws_workload_preparing")
                aws_port, = reserve(1)
                if aws_port in {config.iap_port, *config.ports.values()}:
                    raise RuntimeError("Loopback tunnel ports overlap")
                providers = DIRECTIONS[direction]
                monitor = None
                if measure:
                    monitor = DirectCloudMonitor(tenant=TENANT, application=config.application, run_id=config.run_id,
                                                 providers=providers, bundle=config.source_digest)
                with ExitStack() as stack:
                    continuity = None
                    if intake_postgres is not None:
                        from direct_cloud_intake import owned_cloud_intake

                        continuity = stack.enter_context(owned_cloud_intake(config, intake_postgres, report))
                    aws_side = "source" if providers[0] == "aws" else "target"
                    gcp_side = "target" if aws_side == "source" else "source"
                    stack.enter_context(aws.workload(config, aws_side, instance, endpoint, aws_port))
                    confirm_private_peer(config, aws_side, config.source_digest)
                    phase("gcp_provisioning")
                    gcp.provision(GCE_IMAGE)
                    gcp_status = json.loads((directory / "status.json").read_text())
                    if (gcp_status["phase"], gcp_status["project"], gcp_status["zone"], gcp_status["run_id"]) != (
                        "INSTANCE_READY", PROJECT, ZONE, report["run_id"]
                    ):
                        raise RuntimeError("Unexpected personal GCE instance receipt")
                    report["peer_instances"]["gcp"] = gcp_status["instance_id"]
                    if observe_gcp_footprint:
                        report["gcp_footprint"] = measure_gcp_footprint(directory, gcp, gcp_status["instance_id"])
                    phase("gcp_workload_preparing")
                    stack.enter_context(gce(config, gcp_status, side=gcp_side, source=gcp))
                    phase("business_verification")
                    if periodic:
                        stack.enter_context(periodic_trial(config, providers, report))
                    try:
                        perform(config, config.source_digest, report, providers=providers, strict_http=True,
                                monitor=monitor, checkpoint=lambda: save(path, report), continuity=continuity)
                    finally:
                        if monitor is not None:
                            save(directory / "monitoring.json", monitor.snapshot(report.get("observed_write_gate_window_ms", {})))
                if continuity is not None and not all(report["durable_intake_local_control"].values()):
                    raise RuntimeError("The separate intake database or its access fixture did not retire cleanly")
                report["passed"] = True
    except Exception as error:
        report["error_type"] = type(error).__name__
        (directory / "private-failure.txt").write_text(str(error) + "\n")
        raise
    finally:
        try:
            save(path, report)
        finally:
            if report["provisioning_started"]:
                signals = (signal.SIGINT, signal.SIGTERM)
                previous = {sig: signal.signal(sig, signal.SIG_IGN) for sig in signals}
                try:
                    report["outcome_phase"] = report.get("outcome_phase", report.get("phase"))
                    try:
                        phase("cleanup")
                    finally:
                        report["local_access_keys"] = retire_access_keys(directory)
                        cloud_absent = reconcile(make_aws, gcp, report)
                        report["cleanup_verified"] = cloud_absent and all(
                            state["verified_absent"] for state in report["local_access_keys"].values())
                finally:
                    for sig, handler in previous.items():
                        signal.signal(sig, handler)
            report["completed_at"] = datetime.now(UTC).isoformat()
            phase("finished")
    if report["provisioning_started"] and not report.get("cleanup_verified"):
        raise RuntimeError("Cloud inventory reconciliation is incomplete")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--direction", required=True, choices=DIRECTIONS)
    parser.add_argument("--aws-profile", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--allow-temporary-eice-role", action="store_true")
    parser.add_argument("--measure", action="store_true", help="Capture private OTel client measurements")
    parser.add_argument("--observe-periodic", action="store_true", help="Qualify the recurring observer over the live peers")
    parser.add_argument("--observe-gcp-footprint", action="store_true", help="Save a private GCE footprint for cost estimation")
    parser.add_argument("--online-cdc", action="store_true", help="Copy registered tables before fencing using TLS replication")
    parser.add_argument("--intake-postgres-bin", type=Path, help="Pinned local PostgreSQL for live fenced order admission")
    parser.add_argument("--intake-postgres-sha256")
    parser.add_argument("--intake-initdb-sha256")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--preflight-only", action="store_true")
    actions.add_argument("--cleanup-only", action="store_true")
    args = parser.parse_args()
    if args.observe_gcp_footprint and (args.preflight_only or args.cleanup_only):
        parser.error("The GCE footprint requires a live owned trial")
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", PROJECT):
        parser.error("Set SOVA_GCP_TRIAL_PROJECT to the approved personal project ID")
    intake_postgres = None
    if any((args.intake_postgres_bin, args.intake_postgres_sha256, args.intake_initdb_sha256)):
        if not all((args.intake_postgres_bin, args.intake_postgres_sha256, args.intake_initdb_sha256)) or (
                not args.online_cdc or args.preflight_only or args.cleanup_only):
            parser.error("Durable intake requires the full pinned PostgreSQL bundle and a live online CDC trial")
        from direct_cloud_intake import pinned_postgres

        try:
            intake_postgres = pinned_postgres(args.intake_postgres_bin, args.intake_postgres_sha256, args.intake_initdb_sha256)
        except (OSError, ValueError) as error:
            parser.error(str(error))
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    with nullcontext() if args.preflight_only else aws_trial_role_lock():
        report = run(args.artifacts, args.direction, args.aws_profile, args.cleanup_only, args.preflight_only,
                     args.allow_temporary_eice_role, args.measure, args.observe_periodic, args.online_cdc, intake_postgres,
                     observe_gcp_footprint=args.observe_gcp_footprint)
    print(json.dumps({key: report.get(key) for key in ("direction", "preflight_passed", "passed", "cleanup_verified")}),
          flush=True)


if __name__ == "__main__":
    main()
