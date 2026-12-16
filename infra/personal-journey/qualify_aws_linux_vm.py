"""Qualify an owned EC2 and independent local Linux VM through private peer relays."""

import argparse
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
from tempfile import mkdtemp
from uuid import uuid4

from aws_direct_trial import ACCOUNT, REGION, AWSPeer, aws_trial_role_lock
from gcp_rke2_canary import TENANT, TrialConfig, reserve, vm_ssh, vm_workload
from gcp_trial_source import save
from qualify_gcp_rke2 import confirm_private_peer, interrupted, perform
from sova.adapters.kubernetes.https import private_text
from sova.domain.json_documents import json_document
from workspace_source_orders import retire_workspace_access_key


TEMPLATE = Path(__file__).resolve().parents[1] / "lima/qualification-debian-arm64.yaml"
SCOPE = "owned-aws-lima-order-canary"
BOOTSTRAP = b"""set -Eeuo pipefail
test "$(uname -m)" = aarch64
. /etc/os-release
test "$ID" = debian && test "$VERSION_ID" = 13
test -z "$(findmnt -n -t virtiofs,9p,fuse.sshfs)"
systemd-run --quiet --on-active=90min --unit=sova-trial-stop /usr/bin/systemctl poweroff
export DEBIAN_FRONTEND=noninteractive
export NEEDRESTART_MODE=a
apt-get -qq -o Acquire::Retries=2 -o DPkg::Lock::Timeout=60 update
apt-get -qq -o Acquire::Retries=2 -o DPkg::Lock::Timeout=60 install -y --no-install-recommends \\
  postgresql-17 python3-fastapi python3-uvicorn python3-psycopg
install -d -m 0755 /var/lib/sova-gcp-qualification
printf '%s\\n' "$1" >/var/lib/sova-gcp-qualification/identity
"""


@contextmanager
def lima_workload(config, report):
    executable = "/opt/homebrew/bin/limactl"
    if (platform.system(), platform.machine()) != ("Darwin", "arm64") or not Path(executable).is_file():
        raise RuntimeError("The registered local destination requires native Apple Silicon Lima")
    directory = Path(mkdtemp(prefix="sova-lima-", dir="/private/tmp"))
    identity = "q-" + config.run_id
    notice = config.directory / "lima-owner.json"
    env = os.environ | {"LIMA_HOME": str(directory)}
    # Use a fresh Lima home and a fresh SSH identity. No existing Lima instance
    # or home directory participates in this qualification.
    (directory / ".sova-trial").write_text(identity)
    save(notice, {"run_id": config.run_id, "lima_home": str(directory), "instance": identity})
    report["lima_template_sha256"] = sha256(TEMPLATE.read_bytes()).hexdigest()

    def command(*args, timeout=40, data=None, check=True):
        result = subprocess.run([executable, *args], input=data, capture_output=True, env=env, timeout=timeout)
        if result.returncode and check:
            (config.directory / "lima-command-private.log").write_bytes(result.stderr[-16_384:])
            raise RuntimeError(f"Owned Lima {args[0]} did not complete")
        return result

    try:
        command("create", "--yes", "--name=" + identity, str(TEMPLATE), timeout=300)
        command("start", "--yes", "--timeout=240s", identity, timeout=270)
        status = json.loads(command("list", "--json", identity).stdout)
        if (status["name"], status["status"], status["arch"], status["vmType"]) != (identity, "Running", "aarch64", "vz"):
            raise RuntimeError("Lima reported a different destination than the run owns")
        key = command("shell", "--workdir=/", identity, "--", "cat", "/etc/ssh/ssh_host_ed25519_key.pub").stdout.decode().split()
        username = command("shell", "--workdir=/", identity, "--", "id", "-un").stdout.decode().strip()
        if (len(key) < 2 or key[0] != "ssh-ed25519" or not re.fullmatch(r"[A-Za-z0-9+/=]+", key[1])
                or not re.fullmatch(r"[a-z_][a-z0-9_-]*", username) or type(status["sshLocalPort"]) is not int
                or not 1024 <= status["sshLocalPort"] <= 65535):
            raise RuntimeError("Invalid SSH identity for the newly booted local destination")
        base, target = vm_ssh(config, "lima", status["sshLocalPort"], username,
                              directory / "_config/user", " ".join(key[:2]))
        bootstrap = subprocess.run([*base, target, f"sudo -n bash -s -- {config.run_id}"], input=BOOTSTRAP,
                                   capture_output=True, timeout=300)
        (config.directory / "lima-bootstrap-private.log").write_bytes(bootstrap.stderr[-16_384:])
        if bootstrap.returncode:
            raise RuntimeError("Independent Debian ARM64 target packages did not become ready")
        report["local_target"] = {"os": "Debian 13", "architecture": "arm64", "isolated_lima_home": True,
                                  "host_mounts": False, "ssh_agent_forwarded": False,
                                  "host_identity_sha256": sha256(key[1].encode()).hexdigest()}
        with vm_workload(config, "target", "lima", base, target):
            confirm_private_peer(config, "target", config.source_digest)
            report["local_ready_before_aws"] = True
            yield
    finally:
        if (directory / ".sova-trial").read_text() != identity:
            raise RuntimeError("Lima ownership marker changed before cleanup")
        if (directory / identity).is_dir():
            stopped = command("stop", identity, timeout=90, check=False)
            if stopped.returncode:
                command("stop", "--force", identity, timeout=60, check=False)
            command("delete", "--force", identity, timeout=60)
        if (directory / identity).exists() or command("list", "--json").stdout.strip():
            raise RuntimeError("Owned Lima trial remains; preserve its private recovery location")
        shutil.rmtree(directory)
        notice.unlink()
        report["local_target_removed"] = True


def aws_cleanup(directory, profile, report):
    aws = AWSPeer(directory, report["run_id"], profile)
    remaining = aws.cleanup()
    if any(remaining.values()):
        return False
    if report.get("temporary_role_requested"):
        aws.remove_temporary_role(report.get("aws_temporary_role_id"))
    return True


def reconcile_aws(directory, profile, report):
    try:
        report["aws_cleanup_verified"] = aws_cleanup(directory, profile, report)
    finally:
        report["aws_key_absent"] = retire_workspace_access_key(directory / "aws-ssh")


def run(directory, profile, *, preflight_only, allow_temporary_role, intake_postgres=None, measure=False):
    directory.mkdir(mode=0o700)
    report = {"scope": SCOPE, "schema_version": 1, "run_id": uuid4().hex[:12], "aws_account": ACCOUNT,
              "aws_region": REGION, "started_at": datetime.now(UTC).isoformat(), "strategy": "snapshot-cdc",
              "steps": [], "checks": {}, "http_checks": {}, "http_refusals": {}, "passed": False,
              "durable_intake_requested": intake_postgres is not None,
              "aws_provisioning_started": False, "production_cutover": False, "continuous_service_qualified": False}
    receipt = directory / "result.json"

    def checkpoint():
        save(receipt, report)

    checkpoint()
    try:
        config = TrialConfig(directory, report["run_id"], scope="aws-linux")
        config.enable_direct_replication()
        report["workload_bundle"] = config.source_digest
        with ExitStack() as local:
            local.enter_context(lima_workload(config, report))
            continuity = None
            if intake_postgres is not None:
                from direct_cloud_intake import owned_cloud_intake

                continuity = local.enter_context(owned_cloud_intake(config, intake_postgres, report))
                report["durable_intake_ready_before_aws"] = True
            checkpoint()
            if not preflight_only:
                aws_port, = reserve(1)
                if aws_port in config.ports.values():
                    raise RuntimeError("Loopback tunnel ports overlap")
                with aws_trial_role_lock():
                    aws = AWSPeer(directory, config.run_id, profile)
                    image = aws.preflight()
                    role = aws.get_eice_role()
                    if role is None and not allow_temporary_role:
                        raise RuntimeError("The owned SSH endpoint requires an existing or approved temporary AWS role")
                    if any(aws.inventory().values()):
                        raise RuntimeError("Personal AWS scope must be empty before creation")
                    report["aws_provisioning_started"] = True
                    report["temporary_role_requested"] = role is None
                    checkpoint()
                    try:
                        if role is None:
                            report["aws_temporary_role_id"] = aws.prepare_temporary_role()
                            checkpoint()
                        instance, endpoint = aws.provision(image)
                        report["aws_instance"] = instance
                        with aws.workload(config, "source", instance, endpoint, aws_port):
                            confirm_private_peer(config, "source", config.source_digest)
                            providers = ("aws", "onprem-linux")
                            monitor = None
                            if measure:
                                from direct_cloud_monitor import DirectCloudMonitor

                                monitor = DirectCloudMonitor(tenant=TENANT, application=config.application,
                                    run_id=config.run_id, providers=providers, bundle=config.source_digest)
                            try:
                                perform(config, config.source_digest, report, providers=providers, strict_http=True,
                                        monitor=monitor, checkpoint=checkpoint, continuity=continuity)
                            finally:
                                if monitor is not None:
                                    save(directory / "monitoring.json", monitor.snapshot(
                                        report.get("observed_write_gate_window_ms", {})))
                        report["business_verified"] = True
                    finally:
                        reconcile_aws(directory, profile, report)
                        checkpoint()
        if continuity is not None and not all(report["durable_intake_local_control"].values()):
            raise RuntimeError("The separate intake database or its access fixture did not retire cleanly")
        report["passed"] = report["local_target_removed"] and (preflight_only or (
            report["business_verified"] and report["aws_cleanup_verified"] and report["aws_key_absent"]))
    except Exception as error:
        report["error_type"] = type(error).__name__
        (directory / "failure-private.log").write_text(str(error) + "\n")
        raise
    finally:
        report["completed_at"] = datetime.now(UTC).isoformat()
        checkpoint()
    return report


def cleanup_again(directory, profile):
    receipt = directory / "result.json"
    report = json_document(private_text(receipt, limit=65536), 65536)
    if (directory.resolve(strict=True) != directory or (report["scope"], report["schema_version"]) != (SCOPE, 1)
            or (report["aws_account"], report["aws_region"]) != (ACCOUNT, REGION)
            or not re.fullmatch(r"[a-f0-9]{12}", report["run_id"]) or report["aws_provisioning_started"] is not True):
        raise ValueError("Only exact personal AWS trial receipts can be reconciled")
    with aws_trial_role_lock():
        reconcile_aws(directory, profile, report)
        save(receipt, report)
    return report["aws_cleanup_verified"] and report["aws_key_absent"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--aws-profile", default="default")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight-only", action="store_true")
    mode.add_argument("--execute-owned-trial", action="store_true")
    mode.add_argument("--cleanup-aws-only", action="store_true")
    parser.add_argument("--allow-temporary-eice-role", action="store_true")
    parser.add_argument("--measure", action="store_true", help="Capture private OTel client measurements")
    parser.add_argument("--intake-postgres-bin", type=Path, help="Pinned local PostgreSQL for live fenced order admission")
    parser.add_argument("--intake-postgres-sha256")
    parser.add_argument("--intake-initdb-sha256")
    args = parser.parse_args()
    intake = (args.intake_postgres_bin, args.intake_postgres_sha256, args.intake_initdb_sha256)
    intake_postgres = None
    if any(intake):
        if not all(intake) or args.cleanup_aws_only:
            parser.error("Durable intake requires the full pinned PostgreSQL bundle")
        from direct_cloud_intake import pinned_postgres

        try:
            intake_postgres = pinned_postgres(*intake)
        except (OSError, ValueError) as error:
            parser.error(str(error))
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    artifacts = Path(os.path.abspath(args.artifacts))
    if args.cleanup_aws_only:
        return 0 if cleanup_again(artifacts, args.aws_profile) else 1
    report = run(artifacts, args.aws_profile, preflight_only=args.preflight_only,
                 allow_temporary_role=args.allow_temporary_eice_role, intake_postgres=intake_postgres,
                 measure=args.measure)
    print(json.dumps({"passed": report["passed"], "preflight_only": args.preflight_only,
                      "local_target_removed": report["local_target_removed"], "steps": len(report["steps"])}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
