"""Run the browser journey across owned private RDS and Cloud SQL, then remove both."""

from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
import fcntl
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import sleep
from uuid import uuid4

from aws_direct_trial import ACCOUNT
from aws_direct_trial import aws_trial_role_lock
from gcp_trial_source import PROJECT, save, stop
from managed_db_qualification import verify_database_tls
from qualify_cloud_sql_private import PrivateTrial, SqlAdmin, client_configuration, private_cloud_sql_session
from qualify_rds_private import PrivateRds, private_rds_session
from sova.adapters.kubernetes.https import private_text


def now():
    return datetime.now(UTC).isoformat()


def finalize_trial(trial, record, cleanup):
    try:
        if not record["provisioning_started"]:
            record["cleanup_verified"] = True
            return
        attempts = record.setdefault("cleanup_attempts", [])
        for retry in range(2):
            failure = False
            record["cleanup_verified"] = False
            try:
                cleanup(record)
            except Exception:
                record["cleanup_verified"] = False
                failure = True
            attempts.append({"at": now(), "verified": record["cleanup_verified"] is True,
                             "operation_error": failure})
            save(trial / "run.json", record)
            if record["cleanup_verified"] is True:
                break
            if retry == 0:
                sleep(2)
    finally:
        record["completed_at"] = now()
        save(trial / "run.json", record)


def cleanup_pair(aws_dir, aws_record, cleanup_aws, gcp_dir, gcp_record, cleanup_gcp):
    with ThreadPoolExecutor(max_workers=2) as pool:
        aws_task = pool.submit(finalize_trial, aws_dir, aws_record, cleanup_aws)
        gcp_task = pool.submit(finalize_trial, gcp_dir, gcp_record, cleanup_gcp)
        aws_task.result()
        gcp_task.result()


def read_cleanup_receipts(output):
    directories = (output, output / "aws", output / "gcp")
    for directory in directories:
        if (directory.resolve(strict=True) != directory or not directory.is_dir()
                or directory.stat().st_uid != os.geteuid() or directory.stat().st_mode & 0o077):
            raise ValueError("An owned private managed trial directory is required")
    run, aws, gcp = (private_text(directory / "run.json", limit=65536) for directory in directories)
    original, aws_record, gcp_record = map(json.loads, (run, aws, gcp))
    if (type(original) is not dict or original.get("direction") not in ("aws-to-gcp", "gcp-to-aws")
            or original.get("operational_qualification") is not False):
        raise ValueError("A recorded managed trial is required")
    if type(original.get("passed")) is not bool or type(original.get("completed_at")) is not str:
        raise ValueError("Only a completed managed trial can start combined cleanup reconciliation")
    if datetime.fromisoformat(original["completed_at"]).utcoffset() is None:
        raise ValueError("The managed trial must have a verifiable completion time")
    for record, scope, authority, expected in (
        (aws_record, "personal-private-rds-postgres", "account", ACCOUNT),
        (gcp_record, "personal-private-cloud-sql-psc", "project", PROJECT),
    ):
        if (type(record) is not dict or record.get("scope") != scope or record.get(authority) != expected
                or type(record.get("provisioning_started")) is not bool
                or type(record.get("run_id")) is not str or not re.fullmatch(r"[0-9a-f]{12}", record["run_id"])):
            raise ValueError("Exact run-owned cloud receipts required")
    return sha256(run.encode()).hexdigest(), aws_record, gcp_record


@contextmanager
def cleanup_lock(output):
    descriptor = os.open(output / ".cleanup.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(descriptor)


def reconcile_cleanup(output):
    read_cleanup_receipts(output)
    with cleanup_lock(output):
        return _reconcile_cleanup(output, *read_cleanup_receipts(output))


def _reconcile_cleanup(output, source, aws_record, gcp_record):
    aws_dir, gcp_dir = output / "aws", output / "gcp"
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, signal.SIG_IGN)
    with ExitStack() as stack:
        cleanup_aws = cleanup_gcp = None
        if aws_record["provisioning_started"]:
            stack.enter_context(aws_trial_role_lock())
            cleanup_aws = PrivateRds(aws_dir, aws_record["run_id"]).cleanup
        if gcp_record["provisioning_started"]:
            sql = SqlAdmin(stack.enter_context(client_configuration()))
            trial = PrivateTrial(gcp_dir, gcp_record["run_id"])

            def cleanup_gcp(record):
                trial.cleanup(sql, record)

        cleanup_pair(aws_dir, aws_record, cleanup_aws, gcp_dir, gcp_record, cleanup_gcp)
    result = {"version": 1, "original_run_sha256": source, "checked_at": now(),
              "aws_cleanup_verified": aws_record["cleanup_verified"], "gcp_cleanup_verified": gcp_record["cleanup_verified"],
              "provisioned_resources": False}
    save(output / "cleanup-reconciliation.json", result)
    return 0 if result["aws_cleanup_verified"] and result["gcp_cleanup_verified"] else 1


def qualification_command(args, output, private_binding):
    return [sys.executable, str(Path(__file__).resolve().parents[2] / "tests/qualification_native_postgres.py"),
            "--suite", "journey", "--journey-case", "failback", "--journey-private-managed-peers", str(private_binding),
            "--postgres-bin", str(args.postgres_bin), "--postgres-sha256", args.postgres_sha256,
            "--initdb-sha256", args.initdb_sha256, "--security-source", str(args.security_source),
            "--pool-source", str(args.pool_source), "--browser-tools", str(args.browser_tools),
            "--browser-executable", str(args.browser_executable), "--browser-node", str(args.browser_node),
            "--journey-haproxy", str(args.haproxy), "--journey-haproxy-sha256", args.haproxy_sha256,
            "--artifacts", str(output / "browser")]


def exercise(args, output, sessions, report):
    for private_session in sessions.values():
        verify_database_tls(private_session)
    report["private_tls_and_negative_controls_verified"] = True
    save(output / "run.json", report)
    source, target = args.direction.split("-to-")
    with TemporaryDirectory(dir="/tmp", prefix="sova-managed-tls-") as directory:
        binding = Path(directory) / "private-managed-peers.json"
        with binding.open("x") as stream:
            json.dump({"version": 1, "source": source, "target": target, "sessions": sessions}, stream)
        with (output / "journey.log").open("xb") as log:
            completed = subprocess.run(qualification_command(args, output, binding), stdout=log,
                                       stderr=subprocess.STDOUT, timeout=780, check=False)
        report["browser_exit_code"] = completed.returncode
    report["temporary_connection_binding_removed"] = not Path(directory).exists()
    path = output / "browser/run.json"
    if path.is_file():
        raw = json.loads(path.read_bytes())
        with path.open("rb") as receipt:
            report["browser_report_sha256"] = file_digest(receipt, "sha256").hexdigest()
        report["private_managed_browser_verified"] = (completed.returncode == 0 and raw.get("passed") is True
            and raw.get("private_managed_browser_verified") is True and raw.get("source_commit") == report["source_commit"])
    save(output / "run.json", report)


def main():
    os.umask(0o077)
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--direction", choices=("aws-to-gcp", "gcp-to-aws"), default="aws-to-gcp")
    parser.add_argument("--cleanup-only", action="store_true", help="Reconcile an existing owned run without provisioning")
    parser.add_argument("--artifacts", type=Path, required=True)
    runtime_paths = ("postgres-bin", "security-source", "pool-source", "browser-tools", "browser-executable",
                     "browser-node", "haproxy")
    runtime_pins = ("postgres-sha256", "initdb-sha256", "haproxy-sha256")
    for option in runtime_paths:
        parser.add_argument("--" + option, type=Path)
    for option in runtime_pins:
        parser.add_argument("--" + option)
    args = parser.parse_args()
    if args.cleanup_only:
        return reconcile_cleanup(args.artifacts.absolute())
    if any(getattr(args, key.replace("-", "_")) is None for key in (*runtime_paths, *runtime_pins)):
        parser.error("A qualification run requires the registered browser and PostgreSQL toolchain and hashes")
    if os.environ.get("DOCKER_CONTEXT") != "desktop-linux":
        parser.error("The owned Keycloak browser fixture requires local Docker Desktop")
    for executable, expected in ((args.postgres_bin / "postgres", args.postgres_sha256),
                                 (args.postgres_bin / "initdb", args.initdb_sha256),
                                 (args.haproxy, args.haproxy_sha256)):
        with executable.open("rb") as binary:
            if file_digest(binary, "sha256").hexdigest() != expected:
                parser.error("Qualification executable differs from its registered SHA-256")
    output = args.artifacts.absolute()
    output.mkdir(mode=0o700)
    aws_dir, gcp_dir = output / "aws", output / "gcp"
    for directory in (aws_dir, gcp_dir):
        directory.mkdir(mode=0o700)
    source_commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    report = {"source_commit": source_commit, "direction": args.direction, "started_at": now(),
              "private_managed_browser_verified": False, "operational_qualification": False}
    aws_record = {"scope": "personal-private-rds-postgres", "account": ACCOUNT, "run_id": uuid4().hex[:12],
                  "started_at": now(), "provisioning_started": False, "handoff_passed": False, "cleanup_verified": False}
    gcp_record = {"scope": "personal-private-cloud-sql-psc", "project": PROJECT, "run_id": uuid4().hex[:12],
                  "started_at": now(), "provisioning_started": False, "handoff_passed": False, "cleanup_verified": False}
    for location, record in ((output, report), (aws_dir, aws_record), (gcp_dir, gcp_record)):
        save(location / "run.json", record)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)

    try:
        with aws_trial_role_lock(), client_configuration() as client:
            sql = SqlAdmin(client)
            aws, gcp = PrivateRds(aws_dir, aws_record["run_id"]), PrivateTrial(gcp_dir, gcp_record["run_id"])
            try:
                parameters = aws.preflight()
                aws_record.update(preflight_passed=True, engine_version=parameters[1])
                gcp.preflight(sql)
                gcp_record["preflight_passed"] = True
                with ExitStack() as aws_tunnel, ExitStack() as gcp_tunnel:
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        pending = {
                            "aws": pool.submit(aws_tunnel.enter_context, private_rds_session(aws, *parameters, aws_record)),
                            "gcp": pool.submit(gcp_tunnel.enter_context, private_cloud_sql_session(gcp, sql, gcp_record)),
                        }
                        sessions = {provider: future.result() for provider, future in pending.items()}
                    exercise(args, output, sessions, report)
                    for record in (aws_record, gcp_record):
                        record["handoff_passed"] = report["private_managed_browser_verified"]
            finally:
                for sig in (signal.SIGINT, signal.SIGTERM):
                    signal.signal(sig, signal.SIG_IGN)
                report["cleanup_started_at"] = now()
                save(output / "run.json", report)
                cleanup_pair(aws_dir, aws_record, aws.cleanup, gcp_dir, gcp_record, lambda record: gcp.cleanup(sql, record))
    finally:
        report.update(aws_cleanup_verified=aws_record["cleanup_verified"], gcp_cleanup_verified=gcp_record["cleanup_verified"],
                      cloud_resources_created=aws_record["provisioning_started"] or gcp_record["provisioning_started"],
                      completed_at=now())
        report["passed"] = all(report.get(key) is True for key in (
            "private_tls_and_negative_controls_verified", "private_managed_browser_verified",
            "temporary_connection_binding_removed", "aws_cleanup_verified", "gcp_cleanup_verified",
        ))
        save(output / "run.json", report)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
