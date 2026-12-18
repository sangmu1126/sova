"""Run selected Sova qualification suites against fixture-owned native TLS PostgreSQL."""

from argparse import ArgumentParser
from contextlib import ExitStack
from importlib.metadata import Distribution, version
from datetime import UTC, datetime
from hashlib import file_digest, sha256
import json
import os
import platform
import re
import shlex
from pathlib import Path
from secrets import token_urlsafe
import signal
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4
from xml.etree.ElementTree import ParseError, parse

import psycopg
from psycopg.conninfo import make_conninfo

from ai_quality_samples import MODEL_QUALITY_PROFILES
from qualification_postgres import ClockWatch, INTAKE_LOAD_PROFILES, certificates, remove_owned_workspace_identity
from qualification_source_integrity import changed_sources, record_sources

repo = Path(__file__).resolve().parents[1]
CORE_TESTS = (
    "tests/integration/test_postgres_adapter_conformance.py",
    "tests/integration/test_postgres_digest.py",
    "tests/integration/test_postgres_handoff_execution.py",
    "tests/integration/test_postgres_logical_replication.py",
    "tests/integration/test_postgres_real_handoff.py",
    "tests/integration/test_postgres_probe_views.py",
    "tests/integration/test_restore_snapshot_concurrency.py",
    "tests/integration/test_postgres_migration_programs.py",
    "tests/integration/test_service_control_plane.py",
    "tests/integration/test_external_change_observers.py",
    "tests/integration/test_postgres_change_feed.py",
    "tests/integration/test_migration_phase_runner.py",
    "tests/integration/test_postgres_security_patch.py",
    "tests/integration/test_workload_telemetry_postgres.py",
    "tests/integration/test_postgres_platform_sessions.py",
    "tests/integration/test_hosted_ai_text.py",
    "tests/unit/test_operational_reads.py",
    "tests/unit/test_prometheus_samples.py",
)


def pinned_prometheus(parser, runtime):
    binding = json.loads(runtime.read_text())
    image = binding.get("prometheus", "") if type(binding) is dict else ""
    if (os.environ.get("DOCKER_CONTEXT") != "desktop-linux"
            or type(image) is not str or not re.fullmatch(r"sha256:[a-f0-9]{64}", image)):
        parser.error("Qualification requires the pinned local Docker Desktop Prometheus image")
    return image


def same_run_observability(output, image, slo_reports, *, require_restore=False):
    from sova.adapters.postgres_evidence_observations import observation_text
    from sova.domain import audit_continuity, post_change_slo, retained_restore, telemetry_window

    raw = (output / "same-run-observability.json").read_bytes()
    proof = json.loads(raw)
    expected = (
        ("activation_telemetry", telemetry_window.OBLIGATION, "pass"),
        ("stabilization_telemetry", telemetry_window.OBLIGATION, "pass"),
        ("missing_telemetry", telemetry_window.OBLIGATION, "unknown"),
        ("stabilization_slo", post_change_slo.OBLIGATION, "pass"),
        ("stabilization_client", "migration:client-receipts", "pass"),
    )
    if require_restore:
        expected += (("retained_restore", retained_restore.OBLIGATION, "pass"),
                     ("audit_continuity", audit_continuity.OBLIGATION, "pass"))
    for name, obligation, result in expected:
        candidate = proof[name]
        record = candidate["envelope"]["evidence"]
        artifact = candidate["artifact"]
        if (record["obligation_id"] != obligation or record["result"] != result
                or artifact["program_sha256"] != proof["program_sha256"] or artifact["run"] != proof["run"]
                or record["artifact_digest"] != sha256(observation_text(artifact).encode()).hexdigest()):
            raise ValueError("Signed observation differs from the recorded handoff")
    client = proof["stabilization_client"]["artifact"]["observation"]
    slo = proof["stabilization_slo"]["artifact"]["observation"]
    verification = proof["run_verification"]
    if (proof["prometheus_image"] != image or proof["metrics_input"] != "controlled_mtls_http_canaries"
            or verification["status"] != "verified" or verification["run_id"] != proof["run"]["run_id"]
            or [item["phase"] for item in proof["gate_receipts"]] != ["stabilized", "before_activation"]
            or client["database_reconciled"] != 2 or client["fenced_intake"]["confirmed"] != 1
            or any(slo[side]["report_sha256"] != fingerprint for side, fingerprint in slo_reports.items())):
        raise ValueError("Same-run local TLS qualification is incomplete")
    summary = {"record_sha256": sha256(raw).hexdigest(), "prometheus_image": image,
            "gate_receipts": {item["phase"]: item["receipt_sha256"] for item in proof["gate_receipts"]},
            "two_independent_database_receipts": True, "missing_target_telemetry_blocked_stabilization": True}
    if require_restore:
        observed = proof["retained_restore"]["artifact"]["observation"]
        signed = proof["retained_restore"]["envelope"]["evidence"]
        restore = proof["restore_summary"]
        audit = proof["audit_continuity"]
        audit_record = audit["envelope"]["evidence"]
        audit_observation = audit["artifact"]["observation"]
        recovered_audit = proof["audit_recovery"]
        for phase in ("before_activation", "stabilized"):
            for record in (signed, audit_record):
                selection = proof["gate_selections"][phase][record["obligation_id"]]
                if (selection["artifact_sha256"] != record["artifact_digest"]
                        or selection["evidence_id"] != record["evidence_id"]):
                    raise ValueError("A recorded gate did not select the independent recovery observation")
        if (not all(proof[field] is True for field in (
            "missing_restore_preserved_source_writer", "missing_audit_preserved_source_writer",
            "restore_signature_selected_at_both_gates", "old_restore_rejected_after_hold_release",
            "old_audit_rejected_after_hold_release",
        )) or observed["report_sha256"] != restore["retained_restore_report_sha256"]
                or observed["archive_profile_sha256"] != restore["archive_profile_sha256"]
                or observed["recovered_rows"] != restore["restored_rehearsal_rows"] or observed["recovered_rows"] != 2
                or observed["excluded_later_rows"] != restore["excluded_rehearsal_rows"] or observed["excluded_later_rows"] != 1
                or restore["rehearsal_database_removed"] is not True or restore["isolated_rehearsal_data"] is not True):
            raise ValueError("Same-run retained recovery rehearsal evidence is incomplete")
        if (audit["envelope"]["issuer_id"] == proof["retained_restore"]["envelope"]["issuer_id"]
                or audit_observation["matched_records"] != recovered_audit["matched_records"] or audit_observation["matched_records"] != 2
                or audit_observation["provider_coverage"] != "UNKNOWN" or recovered_audit["state"] != "verified"
                or not all(recovered_audit[field] is True for field in (
                    "outside_scope_and_later_rows_excluded", "inherited_source_login_refused",
                    "foreign_client_certificate_refused", "audit_table_access_denied",
                ))):
            raise ValueError("Same-run restored audit continuity evidence is incomplete")
        summary["retained_restore"] = {
            **restore, "artifact_sha256": signed["artifact_digest"], "selected_at_both_gates": True,
            "old_restore_rejected_after_hold_release": True,
        }
        summary["audit_continuity"] = {
            "artifact_sha256": audit_record["artifact_digest"], "baseline_sha256": audit_observation["baseline_sha256"],
            "report_sha256": audit_observation["report_sha256"], "matched_records": audit_observation["matched_records"],
            "provider_coverage": audit_observation["provider_coverage"], "selected_at_both_gates": True,
            "missing_audit_preserved_source_writer": True, "old_audit_rejected_after_hold_release": True,
        }
    return summary


def intake_cpu_layout(available, client_count, reserved, *, reserve_journal):
    service_count = len(available) - reserved - int(reserve_journal)
    if not 1 <= reserved <= client_count or service_count < 3:
        raise ValueError("CPU reservation requires at least three service CPUs and one load client per reserved CPU")
    return available[:service_count], available[-reserved:], available[service_count] if reserve_journal else None


def checked_inputs(args):
    binaries = args.postgres_bin.resolve(strict=True)
    expected = (("postgres", args.postgres_sha256), ("initdb", args.initdb_sha256))
    for name, fingerprint in expected:
        if not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
            raise ValueError("Exact PostgreSQL and initdb binary digests required")
        with (binaries / name).open("rb") as executable:
            if file_digest(executable, "sha256").hexdigest() != fingerprint:
                raise ValueError(
                    f"Local {name} digest differs from the approved binary"
                )
    security = args.security_source.resolve(strict=True)
    pool = args.pool_source.resolve(strict=True) if args.pool_source else None
    pool_versions = (
        tuple(
            dist.version
            for dist in Distribution.discover(name="psycopg-pool", path=[str(pool)])
        )
        if pool
        else (version("psycopg-pool"),)
    )
    if not (security / "sova_security").is_dir() or pool_versions != ("3.3.3",):
        raise ValueError(
            "Pinned Sova security source and [intake-pool] dependencies required"
        )
    return binaries, security, pool


def start(root, side, stack, *, pg, output, env, stopped, transport_denials):
    directory = root / side
    directory.mkdir(mode=0o700)
    certificates(directory)
    conf = directory / "server/pg_hba.conf"
    conf.write_text(
        "local all all trust\nhostnossl all all 127.0.0.1/32 reject\n"
        "hostssl all all 127.0.0.1/32 trust clientcert=verify-ca\n"
    )
    data = directory / "pgdata"
    log = stack.enter_context((output / f"{side}-init.log").open("w"))
    subprocess.run(
        [
            str(pg / "initdb"),
            "-D",
            str(data),
            "-U",
            "postgres",
            "--no-locale",
            "--encoding=UTF8",
            "--auth-local=trust",
            "--auth-host=reject",
        ],
        stdout=log,
        stderr=subprocess.STDOUT,
        env=env,
        check=True,
        timeout=45,
    )
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    label, database = {
        "control": ("sova-persistence-test", "sova_test"),
        "consultation-target": ("sova-persistence-target-test", "sova_target_test"),
        "authority-source": ("sova-authority-source", None),
        "authority-target": ("sova-authority-target", None),
    }.get(side, (f"sova-intake-{side}", None))
    options = {
        "listen_addresses": "127.0.0.1",
        "port": str(port),
        "unix_socket_directories": str(directory),
        "cluster_name": label,
        "ssl": "on",
        "ssl_min_protocol_version": "TLSv1.2",
        "ssl_cert_file": str(directory / "server/server.pem"),
        "ssl_key_file": str(directory / "server/server-key.pem"),
        "ssl_ca_file": str(directory / "ca.pem"),
        "hba_file": str(conf),
        "wal_level": "logical",
        "max_prepared_transactions": "10",
        "shared_buffers": "48MB",
        "max_connections": "28",
    }
    cmd = [str(pg / "postgres"), "-D", str(data)]
    for key, value in options.items():
        cmd.extend(("-c", f"{key}={value}"))
    log = stack.enter_context((output / f"{side}-database.log").open("w"))
    proc = subprocess.Popen(
        cmd, stdout=log, stderr=subprocess.STDOUT, env=env, stdin=subprocess.DEVNULL
    )

    def stop():
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(5)
        stopped[side] = proc.poll() is not None

    stack.callback(stop)
    params = dict(
        host="localhost",
        hostaddr="127.0.0.1",
        port=port,
        user="postgres",
        dbname="postgres",
        sslmode="verify-full",
        connect_timeout=2,
        sslrootcert=str(directory / "ca.pem"),
        sslcert=str(directory / "client.pem"),
        sslkey=str(directory / "client-key.pem"),
    )
    deadline = monotonic() + 25
    while proc.poll() is None:
        try:
            with psycopg.connect(make_conninfo(**params), autocommit=True) as admin:
                assert admin.execute(
                    "SELECT current_setting('cluster_name'), ssl FROM pg_stat_ssl "
                    "WHERE pid=pg_backend_pid()"
                ).fetchone() == (label, True)
                assert admin.execute("SELECT current_setting('fsync')").fetchone() == (
                    "on",
                )
                if database is not None:
                    admin.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(database)))
                    params["dbname"] = database
                break
        except psycopg.OperationalError:
            if monotonic() >= deadline:
                raise
            sleep(0.15)
    else:
        raise RuntimeError("Owned PostgreSQL did not start")
    dsn = make_conninfo(**params)
    try:
        with psycopg.connect(dsn, sslcert="", sslkey=""):
            raise RuntimeError("Unregistered client passed mTLS")
    except psycopg.OperationalError:
        transport_denials[side] = True
    return dsn


# The workload spawns dispatcher and client processes. Terminate the test's
# private process group on timeout or interruption before stopping its DBs.
def run_test(command, env, log, *, timeout):
    with subprocess.Popen(
        command,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    ) as proc:
        try:
            return proc.wait(timeout=timeout)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=5)


def owned_object_storage(parser):
    keys = ("SOVA_TEST_S3_ENDPOINTS", "SOVA_TEST_S3_ROOT", "SOVA_TEST_S3_WRITERS")
    env = {key: os.environ.get(key, "") for key in keys}
    endpoint = re.fullmatch(r"(https?)://127\.0\.0\.1:([0-9]{1,5})", env[keys[0]])
    if not all(env.values()) or endpoint is None or not 1 <= int(endpoint[2]) <= 65535:
        parser.error("A single run-owned loopback object store is required")
    if endpoint[1] != "https":
        return env, None
    ca = Path(os.environ.get("SOVA_TEST_S3_CA_FILE", ""))
    if not ca.is_absolute() or not ca.is_file():
        parser.error("Direct HTTPS storage requires an absolute SOVA_TEST_S3_CA_FILE")
    env["SOVA_TEST_S3_CA_FILE"] = str(ca)
    return env, ca


def encrypted_attachment_environment(parser, openbao_sha256):
    env, storage_ca = owned_object_storage(parser)
    openbao = Path(os.environ.get("SOVA_TEST_OPENBAO_BINARY", ""))
    if (not openbao.is_absolute() or not openbao.is_file()
            or not re.fullmatch(r"[a-f0-9]{64}", openbao_sha256 or "")):
        parser.error("Encrypted attachment tests require pinned native OpenBao")
    with openbao.open("rb") as executable:
        if file_digest(executable, "sha256").hexdigest() != openbao_sha256:
            parser.error("OpenBao binary differs from the qualification pin")
    env.update({"SOVA_TEST_OPENBAO_BINARY": str(openbao), "SOVA_TEST_AGENT_MTLS": "1"})
    return env, storage_ca


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--postgres-bin", type=Path, required=True)
    parser.add_argument("--postgres-sha256", required=True)
    parser.add_argument("--initdb-sha256", required=True)
    parser.add_argument("--security-source", type=Path, required=True)
    parser.add_argument(
        "--pool-source",
        type=Path,
        help="Exact locked pool package directory, if installed separately",
    )
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--profile", choices=tuple(profile for profile in INTAKE_LOAD_PROFILES if profile != "baseline"),
                        default="high")
    parser.add_argument("--suite",
                        choices=("intake", "intake-status", "authority", "journey", "history", "service-runtime",
                                 "ai-upgrade", "ai-model",
                                 "core", "scanned-runtime", "harbor-evidence", "platform-sessions", "platform-exit", "recovery",
                                 "alert-delivery", "independence", "attachment-rotation", "attachment-browser", "ai-transport",
                                 "consultation", "consultation-transition", "consultation-wss",
                                 "program", "protection", "collector", "subscription", "cutover-budget",
                                 "lifecycle-audit-export", "plan-evidence", "telemetry-window"),
                        default="intake")
    parser.add_argument("--split-status-pool", action="store_true",
                        help="Reserve four admission and four status connections instead of sharing eight")
    parser.add_argument("--batch-intake-status", action="store_true",
                        help="Collect pending confirmations through the bounded status endpoint")
    parser.add_argument("--intake-status-start-delay-ms", type=int, default=0,
                        help="Offset the first receipt poll without changing the arrival schedule")
    parser.add_argument("--intake-status-batch-wait-ms", type=int,
                        help="Bound how long one poll waits to collect other order IDs before sending")
    parser.add_argument("--prewarm-intake-writers", action="store_true",
                        help="Measure established HTTPS writers after a health read on each test client")
    parser.add_argument("--prewarm-intake-writer-pool", action="store_true",
                        help="Establish and verify every writer pool connection before offering orders")
    parser.add_argument("--intake-writer-keepalive-seconds", type=int,
                        help="Compare a longer bounded writer idle lifetime on the isolated HTTPS gateway")
    writer_mode = parser.add_mutually_exclusive_group()
    writer_mode.add_argument("--single-intake-writer-connection", action="store_true",
                             help="Measure one HTTPS writer connection per client without changing scheduled arrivals")
    writer_mode.add_argument("--intake-writer-slots", type=int,
                             help="Bound active writer requests per client and measure wait for a slot separately")
    parser.add_argument("--intake-edge-protocol", choices=("http1", "http2"))
    parser.add_argument("--intake-edge-haproxy", type=Path)
    parser.add_argument("--intake-edge-haproxy-sha256")
    parser.add_argument("--intake-http2-wheels", type=Path,
                        help="Directory containing the pinned wheels for the intake edge comparison")
    parser.add_argument("--independent-intake-gateway", action="store_true",
                        help="Run the deployed intake CLI in its own local HTTPS process")
    parser.add_argument("--capture-intake-client-evidence", action="store_true",
                        help="Preserve private per-order journal and independent database evidence for this intake run")
    parser.add_argument("--exclusive-intake-journal-wal", action="store_true",
                        help="Compare fully synchronized exclusive WAL on dedicated native client journals")
    parser.add_argument("--intake-journal-page-bytes", type=int, choices=tuple(2**bits for bits in range(9, 17)),
                        help="Pin the page size of each new dedicated WAL journal")
    parser.add_argument("--defer-intake-wal-checkpoint", action="store_true",
                        help="Increase the checkpoint threshold for the bounded exclusive WAL trial")
    parser.add_argument("--offload-intake-journal", action="store_true",
                        help="Keep each captured client journal on a dedicated worker thread")
    parser.add_argument("--intake-offer-dispatch", choices=("queued", "eager"),
                        help="Compare asyncio task start modes under the signed local intake workload")
    parser.add_argument("--measure-intake-journal-worker", action="store_true",
                        help="Sample Linux run-queue wait, Python GC, and worker result delivery for first journal writes")
    parser.add_argument("--intake-program-gate", action="store_true",
                        help="Register the intake load before execution and submit signed client evidence to the service")
    parser.add_argument("--intake-cloud-pair", action="store_true",
                        help="Use run-owned AWS and GCP databases for the signed intake suite")
    parser.add_argument("--intake-cloud-preflight-only", action="store_true",
                        help="Check both signed intake peers before starting any local server or cloud provisioning")
    parser.add_argument("--intake-linux-client-image",
                        help="Use an immutable local Linux image for the isolated order generators")
    clients = parser.add_mutually_exclusive_group()
    clients.add_argument("--parallel-intake-clients", action="store_true",
                         help="Split the same arrival schedule between two process-local event loops")
    clients.add_argument("--intake-clients", type=int, choices=(1, 2, 4),
                         help="Split the same arrival schedule without increasing total HTTP connections")
    cpu_reservation = parser.add_mutually_exclusive_group()
    cpu_reservation.add_argument("--reserve-intake-client-cpu", dest="intake_client_cpu_count",
                                 action="store_const", const=1, default=0,
                                 help="Reserve one native Linux CPU for the load clients on an owned host")
    cpu_reservation.add_argument("--reserve-intake-client-cpus", dest="intake_client_cpu_count", type=int,
                                 choices=(1, 2, 4), help="Reserve this many CPUs for native Linux load clients")
    journal_placement = parser.add_mutually_exclusive_group()
    journal_placement.add_argument("--reserve-intake-journal-cpu", action="store_true",
                                   help="Place all journal workers on a separate CPU")
    journal_placement.add_argument("--pin-intake-journal-to-client", action="store_true",
                                   help="Run each offloaded journal on its own client's reserved CPU")
    parser.add_argument("--journey-case", choices=("complete", "unknown", "failback"))
    parser.add_argument("--journey-independent-placement", action="store_true",
                        help="Read and publish independent placement observations in the owned browser journey")
    parser.add_argument("--journey-online-cdc", action="store_true",
                        help="Observe TLS logical catch-up before the owned browser cutover")
    parser.add_argument("--browser-tools", type=Path)
    parser.add_argument("--browser-executable", type=Path)
    parser.add_argument("--browser-node", type=Path)
    parser.add_argument("--history-measured-cost", type=Path,
                        help="Private registration for actual cost and monitoring records in the history browser")
    parser.add_argument("--history-measured-cost-sha256")
    databases = parser.add_mutually_exclusive_group()
    databases.add_argument("--journey-linux-postgres")
    databases.add_argument("--journey-linux-postgres-build", type=Path)
    parser.add_argument("--journey-linux-app-build", type=Path)
    cloud_source = parser.add_mutually_exclusive_group()
    cloud_source.add_argument("--journey-aws-artifacts", type=Path)
    cloud_source.add_argument("--journey-gcp-artifacts", type=Path)
    cloud_target = parser.add_mutually_exclusive_group()
    cloud_target.add_argument("--journey-target-aws-artifacts", type=Path)
    cloud_target.add_argument("--journey-target-gcp-artifacts", type=Path)
    parser.add_argument("--journey-allow-temporary-aws-role", action="store_true")
    parser.add_argument("--journey-haproxy", type=Path)
    parser.add_argument("--journey-haproxy-sha256")
    parser.add_argument("--journey-private-managed-peers", type=Path,
                        help="Use the owning provisioner's private managed database tunnel receipt")
    parser.add_argument("--scanner-runtime", type=Path)
    parser.add_argument("--scanner-tool", type=Path)
    parser.add_argument("--scanner-order-workload", action="store_true")
    parser.add_argument("--scanner-order-harbor", action="store_true")
    parser.add_argument("--alert-runtime", type=Path)
    parser.add_argument("--retained-handoff-tools", type=Path, help="Pinned PITR and age tools for the program suite")
    parser.add_argument("--local-model-config", type=Path)
    parser.add_argument("--local-model-quality", choices=tuple(MODEL_QUALITY_PROFILES))
    parser.add_argument("--audit-age", type=Path)
    parser.add_argument("--audit-age-sha256")
    parser.add_argument("--audit-age-keygen-sha256")
    parser.add_argument("--openbao-sha256")
    parser.add_argument("--encrypted-consultation", action="store_true",
                        help="Verify browser WSS and encrypted attachments in the same transition")
    args = parser.parse_args(argv)
    measured_cost = args.history_measured_cost
    if measured_cost or args.history_measured_cost_sha256:
        if (args.suite != "history" or not measured_cost or not measured_cost.is_absolute()
                or not re.fullmatch(r"[a-f0-9]{64}", args.history_measured_cost_sha256 or "")):
            parser.error("Measured trial costs require a pinned private file in the history browser suite")
    if args.suite != "lifecycle-audit-export" and any((args.audit_age, args.audit_age_sha256, args.audit_age_keygen_sha256)):
        parser.error("The owned audit encryption toolchain is only used by the lifecycle export suite")
    if args.journey_independent_placement and (
            (args.suite, args.journey_case) != ("journey", "complete") or any((
                args.journey_aws_artifacts, args.journey_gcp_artifacts,
                args.journey_target_aws_artifacts, args.journey_target_gcp_artifacts))):
        parser.error("Independent placement fixture requires the local complete browser journey")
    if args.encrypted_consultation and args.suite != "consultation-wss":
        parser.error("The encrypted consultation browser profile requires the consultation-wss suite")
    if args.local_model_quality and args.suite != "ai-model":
        parser.error("Model quality assessment is supported only in the ai-model suite")
    if args.scanner_order_workload and args.suite != "scanned-runtime":
        parser.error("The scanned order workload requires the owned local scanned-runtime suite")
    if args.scanner_order_harbor and (not args.scanner_order_workload or not args.scanner_runtime
                                    or not (args.scanner_runtime / "order-harbor-binding.json").is_file()):
        parser.error("Order Harbor qualification requires the independently enrolled order artifact")
    if (args.prewarm_intake_writers or args.independent_intake_gateway) and args.suite != "intake":
        parser.error("Writer prewarming and the independent intake gateway require the intake suite")
    if args.single_intake_writer_connection and args.suite != "intake":
        parser.error("The writer connection limit requires the intake suite")
    if args.prewarm_intake_writer_pool and (not args.prewarm_intake_writers or not args.capture_intake_client_evidence
                                           or args.single_intake_writer_connection):
        parser.error("Whole-pool prewarming requires captured intake evidence and multiple prewarmed writer connections")
    if args.intake_writer_keepalive_seconds is not None and (not args.prewarm_intake_writer_pool
            or not args.independent_intake_gateway or not 6 <= args.intake_writer_keepalive_seconds <= 60):
        parser.error("A 6 to 60 second writer keep-alive requires the prewarmed pool and isolated HTTPS gateway")
    if args.capture_intake_client_evidence and (args.suite != "intake" or args.intake_linux_client_image):
        parser.error("Client evidence capture requires the intake suite with native client processes")
    if args.exclusive_intake_journal_wal and not args.capture_intake_client_evidence:
        parser.error("Exclusive WAL requires native client evidence capture")
    if args.intake_journal_page_bytes is not None and not args.exclusive_intake_journal_wal:
        parser.error("The journal page size requires dedicated WAL")
    if args.defer_intake_wal_checkpoint and not args.exclusive_intake_journal_wal:
        parser.error("Deferred checkpointing requires a dedicated WAL journal")
    if args.offload_intake_journal and not args.capture_intake_client_evidence:
        parser.error("Journal worker requires native client evidence capture")
    if args.measure_intake_journal_worker and (not args.offload_intake_journal or sys.platform != "linux"):
        parser.error("Journal scheduler sampling requires the native Linux journal worker")
    if args.intake_program_gate and not args.capture_intake_client_evidence:
        parser.error("The intake program gate requires per-order client evidence")
    if args.intake_offer_dispatch and (
            sys.version_info < (3, 14) or not args.offload_intake_journal
            or not args.intake_program_gate or args.intake_cloud_pair):
        parser.error("Explicit offer dispatch requires Python 3.14 or newer and signed local intake with a journal worker")
    if args.intake_cloud_pair and not (args.suite == "intake" and args.intake_program_gate):
        parser.error("Cloud intake requires the intake suite and signed program evidence")
    if args.intake_cloud_preflight_only and not args.intake_cloud_pair:
        parser.error("Cloud intake preflight requires the exact signed intake pair")
    if not 0 <= args.intake_status_start_delay_ms <= 500 or (args.intake_status_start_delay_ms and args.suite != "intake"):
        parser.error("An initial status polling delay from 0 to 500 ms may be used with the intake suite")
    if args.intake_status_batch_wait_ms is not None and (args.suite != "intake" or not args.batch_intake_status
                                                       or not 1 <= args.intake_status_batch_wait_ms <= 500):
        parser.error("A wait from 1 to 500 ms may be used with batched intake status polling")
    intake_clients = args.intake_clients or (2 if args.parallel_intake_clients else 1)
    if args.intake_writer_slots is not None and (
        not args.capture_intake_client_evidence or not 1 <= args.intake_writer_slots <= 16 // intake_clients
    ):
        parser.error("Writer slots require captured intake evidence and must fit the per-client connection budget")
    writer_connection_limit = args.intake_writer_slots or (
        1 if args.single_intake_writer_connection else 16 // intake_clients
    )
    intake_edge = {}
    http2_wheels = {}
    edge_protocol_inputs = (args.intake_edge_haproxy, args.intake_edge_haproxy_sha256, args.intake_http2_wheels)
    if args.intake_edge_protocol:
        if (args.suite != "intake" or not args.independent_intake_gateway or not args.intake_program_gate
                or args.intake_cloud_pair or args.intake_linux_client_image or args.prewarm_intake_writer_pool
                or not args.prewarm_intake_writers or args.intake_writer_slots != 2):
            parser.error("Protocol comparison requires local native intake and two request slots on one TLS socket")
        if (not all(edge_protocol_inputs) or not args.intake_edge_haproxy.is_absolute()
                or not args.intake_edge_haproxy.is_file()
                or not re.fullmatch(r"[a-f0-9]{64}", args.intake_edge_haproxy_sha256)):
            parser.error("Protocol comparison requires an absolute HAProxy binary, its SHA-256, and the pinned wheels")
        from qualification_intake_edge import pinned_http2_wheels

        try:
            with args.intake_edge_haproxy.open("rb") as executable:
                if file_digest(executable, "sha256").hexdigest() != args.intake_edge_haproxy_sha256:
                    raise ValueError("HAProxy binary differs from the intake qualification pin")
            http2_wheels, wheels_sha256 = pinned_http2_wheels(args.intake_http2_wheels)
        except (OSError, ValueError) as error:
            parser.error(str(error))
        intake_edge = {"writer_edge_protocol": args.intake_edge_protocol,
                       "edge_sha256": args.intake_edge_haproxy_sha256, "edge_http2_requirements_sha256": wheels_sha256}
        writer_connection_limit = 1
    elif any(edge_protocol_inputs):
        parser.error("The intake edge inputs require a selected writer protocol")
    if args.prewarm_intake_writer_pool and writer_connection_limit < 2:
        parser.error("Whole-pool prewarming requires multiple writer connections")
    writer_keepalive = args.intake_writer_keepalive_seconds or 5
    gateway_keepalive = writer_keepalive + 5 if writer_keepalive > 5 else 5
    writer_probes = (writer_connection_limit if args.prewarm_intake_writer_pool else 1) * intake_clients if args.prewarm_intake_writers else 0
    reserved = args.intake_client_cpu_count
    if args.reserve_intake_journal_cpu and not (reserved and args.offload_intake_journal):
        parser.error("Journal CPU reservation requires dedicated client CPUs and offloaded journals")
    if args.pin_intake_journal_to_client and not (reserved == intake_clients and args.offload_intake_journal):
        parser.error("Journal pinning to the client requires one reserved CPU per client and offloaded journals")
    server_cpus, client_cpus, journal_cpu = [], [], None
    if reserved:
        if args.suite != "intake" or sys.platform != "linux" or args.intake_linux_client_image:
            parser.error("Client CPU reservation requires the native Linux intake suite")
        available_cpus = sorted(os.sched_getaffinity(0))
        try:
            server_cpus, client_cpus, journal_cpu = intake_cpu_layout(
                available_cpus, intake_clients, reserved, reserve_journal=args.reserve_intake_journal_cpu)
        except ValueError as error:
            parser.error(str(error))
    pg, security_source, pool_source = checked_inputs(args)
    source_paths = (repo / "src", security_source, *((pool_source,) if pool_source else ()))
    sys.path[:0] = [str(path) for path in source_paths]
    linux_db = args.journey_linux_postgres
    linux_db_build = None
    if linux_db or args.journey_linux_postgres_build:
        if args.suite != "journey" or not args.journey_haproxy:
            parser.error("The Linux target database requires the browser journey with a registered HAProxy edge")
        from qualification_workspace_linux import approved_postgres_build, pinned_postgres_image
        try:
            if args.journey_linux_postgres_build:
                linux_db_build = approved_postgres_build(args.journey_linux_postgres_build, repo)
                linux_db = linux_db_build["manifest_digest"]
            else:
                pinned_postgres_image(linux_db)
        except (OSError, ValueError) as error:
            parser.error(str(error))
    clouds = {}
    for side, aws, gcp in (
        ("source", args.journey_aws_artifacts, args.journey_gcp_artifacts),
        ("target", args.journey_target_aws_artifacts, args.journey_target_gcp_artifacts),
    ):
        destination = aws or gcp
        if destination is None:
            continue
        if ((not args.intake_cloud_pair and (args.suite != "journey" or not args.journey_haproxy))
                or not destination.is_absolute() or destination.exists()
                or destination.parent.resolve(strict=True) != destination.parent
                or destination == args.artifacts.resolve()):
            parser.error("Cloud peers require a browser journey with HAProxy or signed intake and fresh absolute receipt directories")
        clouds[side] = ("aws" if aws else "gcp", destination)
    providers = {provider for provider, _ in clouds.values()}
    if "target" in clouds and (len(providers) != 2 or linux_db
                               or clouds["source"][1] == clouds["target"][1]
                               or (not args.intake_cloud_pair and args.journey_case not in ("complete", "failback"))):
        parser.error("A cloud pair requires two distinct providers and receipt directories")
    if args.intake_cloud_pair and set(clouds) != {"source", "target"}:
        parser.error("Signed cloud intake requires one AWS peer and one GCP peer")
    if "source" in clouds and "target" not in clouds and not linux_db and not args.journey_online_cdc:
        parser.error("A single cloud source requires the separately configured Linux target")
    if args.journey_allow_temporary_aws_role and "aws" not in providers:
        parser.error("Temporary AWS role setup requires a run-owned AWS peer")
    if args.journey_private_managed_peers and (
            (args.suite, args.journey_case) != ("journey", "failback") or not args.journey_haproxy
            or clouds or linux_db or args.journey_independent_placement
            or not args.journey_private_managed_peers.is_absolute()
            or not args.journey_private_managed_peers.is_file()):
        parser.error("Owned managed peers require the complete failback journey and its dedicated HAProxy")
    cloud_cdc_pair = set(clouds) == {"source", "target"}
    cloud_cdc_source = set(clouds) == {"source"} and providers == {"aws"}
    use_cloud_cdc = args.journey_online_cdc or args.intake_cloud_pair
    if args.journey_online_cdc and (args.suite != "journey" or args.journey_case not in ("complete", "failback")
            or not args.journey_haproxy or (clouds and not (cloud_cdc_source or cloud_cdc_pair))
            or linux_db or args.journey_private_managed_peers):
        parser.error("Online CDC requires HAProxy and a native local target or a dedicated AWS and GCP pair")
    linux_app = None
    if args.journey_linux_app_build:
        if not linux_db:
            parser.error("A Linux app requires the dedicated Linux target database")
        from qualification_workspace_linux_app import approved_build, require_loaded_app

        try:
            manifest, receipt = approved_build(args.journey_linux_app_build, repo)
            require_loaded_app(manifest)
        except (OSError, ValueError) as error:
            parser.error(str(error))
        linux_app = {"manifest_digest": manifest, "build_receipt_sha256": receipt}
    if args.journey_haproxy or args.journey_haproxy_sha256:
        if (args.suite not in ("journey", "consultation-wss") or not args.journey_haproxy or not args.journey_haproxy.is_absolute()
                or not args.journey_haproxy.is_file()
                or not re.fullmatch(r"[a-f0-9]{64}", args.journey_haproxy_sha256 or "")):
            parser.error("An absolute HAProxy binary and exact SHA-256 are supported for browser journeys")
        with args.journey_haproxy.open("rb") as executable:
            if file_digest(executable, "sha256").hexdigest() != args.journey_haproxy_sha256:
                parser.error("HAProxy binary differs from the qualification pin")
    suite_env, identity_owner, suite_timeout = {}, None, 270
    program_prometheus = None
    retained_tools = None
    if args.retained_handoff_tools:
        if args.suite != "program":
            parser.error("Retained restore handoff qualification requires the program suite")
        retained_tools = json.loads(args.retained_handoff_tools.read_text())
        if type(retained_tools) is not dict or set(retained_tools) != {
            "age", "age_sha256", "age_keygen_sha256", "pg_basebackup_sha256", "pg_verifybackup_sha256",
            "pg_waldump_sha256",
        }:
            parser.error("Use the exact retained backup toolchain binding")
        age = Path(retained_tools["age"])
        for binary, expected in (
            (age, retained_tools["age_sha256"]), (age.with_name("age-keygen"), retained_tools["age_keygen_sha256"]),
            *((pg / tool, retained_tools[tool.replace("-", "_") + "_sha256"]) for tool in
              ("pg_basebackup", "pg_verifybackup", "pg_waldump")),
        ):
            if not binary.is_absolute() or not binary.is_file() or sha256(binary.read_bytes()).hexdigest() != expected:
                parser.error("Retained backup tool differs from the pinned digest")
        keys = ("SOVA_TEST_S3_ENDPOINTS", "SOVA_TEST_S3_CA_FILE", "SOVA_TEST_S3_ROOT", "SOVA_TEST_S3_WRITERS")
        if not all(os.environ.get(key) for key in keys):
            parser.error("Retained backup qualification requires the owned TLS store and separate fixture identities")
        suite_env.update({key: os.environ[key] for key in keys})
        suite_env["SOVA_TEST_RETAINED_HANDOFF_TOOLS"] = json.dumps({
            "pg": str(pg), "age": str(age), "age-keygen": str(age.with_name("age-keygen")),
        })
    linux_intake_owner = None
    if args.intake_linux_client_image:
        if (args.suite != "intake" or not args.independent_intake_gateway
                or os.environ.get("DOCKER_CONTEXT") != "desktop-linux"
                or not re.fullmatch(r"sha256:[a-f0-9]{64}", args.intake_linux_client_image)):
            parser.error("An owned independent intake gateway and pinned local Docker Desktop image are required")
        image_info = json.loads(subprocess.check_output(
            ["docker", "--context", "desktop-linux", "image", "inspect", args.intake_linux_client_image], timeout=10))
        if (len(image_info) != 1 or image_info[0].get("Id") != args.intake_linux_client_image
                or image_info[0].get("Os") != "linux"):
            parser.error("Pinned Linux order-client image must already be present locally")
        linux_intake_owner = "sova-intake-linux-" + uuid4().hex[:24]
        suite_env.update(DOCKER_CONTEXT="desktop-linux", SOVA_TEST_INTAKE_LINUX_IMAGE=args.intake_linux_client_image,
                         SOVA_TEST_INTAKE_LINUX_OWNER=linux_intake_owner,
                         SOVA_TEST_INTAKE_LINUX_SECURITY_SOURCE=str(security_source))
    storage_ca = None
    consultation_replication = args.suite in ("consultation-transition", "consultation-wss")
    if args.suite == "intake":
        tests = ("tests/integration/test_order_intake.py",)
        selector = ("logical-independent-servers or status_pool_saturation or pooled_intake_checks or gateway_readiness "
                    "or role_bound_durable_intake or registered_intake_duty or status_batch or conflicting_role_defaults "
                    "or scope_policy_upgrade or preserves_the_case or queue_observer or http_accepts_while or restart_recovers "
                    "or retry_near_intake_deadline")
        count, interval = INTAKE_LOAD_PROFILES[args.profile]
        suite_timeout = max(suite_timeout, int(count * interval) + 180)
    elif args.suite in ("intake-status", "telemetry-window"):
        if args.suite == "telemetry-window":
            tests, selector = ("tests/integration/test_telemetry_window_live.py",), None
            if not args.alert_runtime:
                parser.error("Telemetry window qualification requires the pinned local Prometheus image")
        else:
            tests = ("tests/integration/test_order_intake.py",)
            selector = ("status_batch or scope_policy_upgrade or preserves_the_case or retry_near_intake_deadline "
                        "or pooled_intake_checks or gateway_readiness or queue_observer or role_bound_durable_intake "
                        "or registered_intake_duty")
        if args.alert_runtime:
            image = pinned_prometheus(parser, args.alert_runtime)
            suite_env = {"DOCKER_CONTEXT": "desktop-linux", "SOVA_TEST_INTAKE_PROMETHEUS_IMAGE": image}
        if args.suite == "telemetry-window" and any((args.browser_tools, args.browser_node, args.browser_executable)):
            from qualification_workspace_oidc import OPTIMIZED_IMAGE

            if (not all((args.browser_tools, args.browser_node, args.browser_executable))
                    or not all(path.is_absolute() and path.is_file() for path in (
                        args.browser_tools / "node_modules/playwright-core/index.mjs", args.browser_node, args.browser_executable))
                    or not (repo / "console/dist/workspace/index.html").is_file()):
                parser.error("Telemetry browser qualification requires exact browser tooling and the built workspace")
            identity_owner = "change-history-" + uuid4().hex
            suite_timeout = 750
            suite_env.update(SOVA_TEST_WORKSPACE_JOURNEY_OWNER=identity_owner, SOVA_TEST_JOURNEY_KEYCLOAK_IMAGE=OPTIMIZED_IMAGE,
                             SOVA_TEST_JOURNEY_IDENTITY_SETUP="realm-import", SOVA_TEST_RECOVERY_BROWSER_TOOLS=str(args.browser_tools),
                             SOVA_TEST_RECOVERY_BROWSER_EXECUTABLE=str(args.browser_executable),
                             SOVA_TEST_RECOVERY_BROWSER_NODE=str(args.browser_node))
    elif args.suite == "consultation":
        tests, selector = ("tests/integration/test_consultation_workload.py",
                           "tests/integration/test_consultation_management.py"), None
    elif args.suite == "platform-sessions":
        tests, selector = ("tests/integration/test_postgres_platform_sessions.py",
                           "tests/unit/test_platform_lockout.py"), None
    elif args.suite == "lifecycle-audit-export":
        age = args.audit_age
        if not age or not age.is_absolute() or age.resolve(strict=True) != age:
            parser.error("An exact local age toolchain is required for lifecycle audit export")
        for tool, expected in ((age, args.audit_age_sha256), (age.with_name("age-keygen"), args.audit_age_keygen_sha256)):
            with tool.open("rb") as binary:
                if file_digest(binary, "sha256").hexdigest() != expected:
                    parser.error("The lifecycle audit encryption toolchain differs from its pinned digest")
        tests, selector = ("tests/integration/test_lifecycle_audit_export.py",), None
        suite_env = {"SOVA_TEST_AUDIT_AGE": str(age), "SOVA_TEST_AUDIT_AGE_SHA256": args.audit_age_sha256,
                     "SOVA_TEST_AUDIT_AGE_KEYGEN_SHA256": args.audit_age_keygen_sha256}
    elif args.suite == "recovery":
        tests = ("tests/integration/test_postgres_physical_recovery_worker.py",
                 "tests/integration/test_physical_recovery_settlement.py", "tests/integration/test_physical_recovery_observer.py",
                 "tests/integration/test_recovery_status.py")
        selector, suite_timeout = None, 420
    elif args.suite == "independence":
        tests = (
            "tests/integration/test_postgres_handoff_execution.py",
            "tests/unit/test_exit_readiness.py",
            "tests/unit/test_handoff_readiness.py",
        )
        selector = None
    elif args.suite in ("attachment-rotation", "attachment-browser", "consultation-transition"):
        suite_env, storage_ca = encrypted_attachment_environment(parser, args.openbao_sha256)
        if args.suite == "attachment-rotation":
            tests = ("tests/integration/test_onprem_object_encryption.py",)
            selector, suite_timeout = ("storage_credentials_rotate_without_restarting or "
                                       "consultation_attachment_api_remains_usable or "
                                       "consultation_http_uses_encrypted_destination or "
                                       "unauthorized_storage_principal_and_wrong_cert_hostname"), 420
            if storage_ca is None:
                selector += " or conditional_conflict_only_reads_the_existing_real_encrypted_attachment"
        elif args.suite == "attachment-browser":
            if storage_ca is None or not all(
                path is not None and path.is_absolute() and path.is_file()
                for path in (args.browser_node, args.browser_executable)
            ) or args.browser_tools is None or not args.browser_tools.is_absolute() or not all(
                (args.browser_tools / name).is_file()
                for name in ("node_modules/playwright-core/index.mjs", "package-lock.json")
            ):
                parser.error("Encrypted attachment browser qualification requires direct TLS storage and explicit local Chromium tools")
            tests = ("tests/integration/test_onprem_object_encryption.py",)
            selector = "consultation_browser_confirms_encrypted_upload_after_response_loss"
            suite_env.update({
                "SOVA_TEST_CONSULTATION_BROWSER_TOOLS": str(args.browser_tools),
                "SOVA_TEST_CONSULTATION_BROWSER_EXECUTABLE": str(args.browser_executable),
                "SOVA_TEST_CONSULTATION_BROWSER_NODE": str(args.browser_node),
            })
        else:
            tests, selector, suite_timeout = ("tests/integration/test_consultation_data_transition.py",), "not websocket-browser", 420
    elif args.suite == "consultation-wss":
        from importlib.util import find_spec

        if (not args.journey_haproxy or not args.browser_tools or not args.browser_node or not args.browser_executable
                or not all(path.is_absolute() and path.is_file() for path in (
                    args.browser_tools / "node_modules/playwright-core/index.mjs",
                    args.browser_tools / "package-lock.json", args.browser_node, args.browser_executable))):
            parser.error("Consultation WSS requires pinned local HAProxy, Node and Chromium")
        if find_spec("websockets") is None:
            parser.error("Install the project's locked demo dependencies for native WebSocket serving")
        tests = ("tests/integration/test_consultation_data_transition.py",)
        if args.encrypted_consultation:
            suite_env, storage_ca = encrypted_attachment_environment(parser, args.openbao_sha256)
            if storage_ca is None:
                parser.error("The encrypted consultation browser requires direct TLS object storage")
            selector = "encrypted-websocket-browser"
        else:
            selector = "websocket-browser and not encrypted-websocket-browser"
        suite_env.update({
            "SOVA_TEST_CONSULTATION_WSS": "1",
            "SOVA_TEST_WORKSPACE_HAPROXY": str(args.journey_haproxy),
            "SOVA_TEST_CONSULTATION_BROWSER_TOOLS": str(args.browser_tools),
            "SOVA_TEST_CONSULTATION_BROWSER_NODE": str(args.browser_node),
            "SOVA_TEST_CONSULTATION_BROWSER_EXECUTABLE": str(args.browser_executable),
        })
    elif args.suite == "ai-transport":
        tests = ("tests/integration/test_hosted_ai_text.py", "tests/integration/test_private_model_transport.py",
                 "tests/unit/test_ai_local_route.py")
        selector = ("not local_dispatch_reaches_the_registered_model_once "
                    "and not local_model_quality_for_synthetic_ticket_classification")
    elif args.suite in ("alert-delivery", "collector"):
        if (not args.alert_runtime or not args.alert_runtime.is_file()
                or os.environ.get("DOCKER_CONTEXT") != "desktop-linux"):
            parser.error("Observability qualification requires local Docker and exact runtime image registrations")
        bindings = json.loads(args.alert_runtime.read_text())
        if (type(bindings) is not dict or set(bindings) != {"prometheus", "alertmanager", "haproxy", "python", "collector"}
                or any(type(value) is not str or not re.fullmatch(r"(?:[a-z0-9./_-]+@)?sha256:[0-9a-f]{64}", value)
                       for value in bindings.values())):
            parser.error("Observability qualification requires all five pinned local image registrations")
        tests, suite_timeout = ("tests/integration/test_otel_collector_runtime.py",), 720
        suite_env = {"DOCKER_CONTEXT": "desktop-linux", "SOVA_TEST_COLLECTOR": "1"}
        if args.suite == "collector":
            selector = "test_real_collector_tls_auth_scope_and_minimal_projection"
            suite_env.update(SOVA_TEST_COLLECTOR_IMAGE=bindings["collector"],
                             SOVA_TEST_PROMETHEUS_IMAGE=bindings["prometheus"], SOVA_TEST_OTLP_POSTGRES="1")
        else:
            selector = "test_actual_database_login_failure_alerts or test_actual_attachment_unavailability_alerts"
            suite_env["SOVA_TEST_LOCAL_ALERT_RUNTIME"] = str(args.alert_runtime.resolve())
    elif args.suite == "platform-exit":
        tests, selector, suite_timeout = ("tests/integration/test_platform_exit.py",), None, 660
        keys = ("SOVA_TEST_KUBECONFIG", "SOVA_TEST_KUBE_CONTEXT", "SOVA_TEST_KEYCLOAK_URLS",
                "SOVA_TEST_KEYCLOAK_ADMIN", "SOVA_TEST_S3_ENDPOINTS", "SOVA_TEST_S3_ROOT",
                "SOVA_TEST_S3_WRITERS", "SOVA_TEST_S3_PLATFORM", "SOVA_TEST_PLATFORM_EXIT_APP_IMAGE")
        suite_env = {key: os.environ.get(key, "") for key in keys}
        local_context = re.fullmatch(r"kind-sova-exit-([a-f0-9]{12})", suite_env["SOVA_TEST_KUBE_CONTEXT"])
        local_url = r"http://127\.0\.0\.1:[0-9]{1,5}"
        if (not all(suite_env.values())
                or local_context is None
                or not Path(suite_env["SOVA_TEST_KUBECONFIG"]).is_file()
                or suite_env["SOVA_TEST_PLATFORM_EXIT_APP_IMAGE"] !=
                    "sova-qualification.local/platform-exit:" + local_context[1]
                or not re.fullmatch(f"{local_url},{local_url}", suite_env["SOVA_TEST_KEYCLOAK_URLS"])
                or not re.fullmatch(local_url, suite_env["SOVA_TEST_S3_ENDPOINTS"])):
            parser.error("Platform exit requires the run-owned local kind, Keycloak and storage settings")
        suite_env["SOVA_TEST_POSTGRES_EXEC"] = shlex.join((sys.executable, str(repo / "tests/qualification_pg_tools.py")))
        suite_env["SOVA_TEST_PLATFORM_EXIT_PLACEMENT_FIXTURE"] = "1"
    elif args.suite == "ai-upgrade":
        tests, selector = ("tests/integration/test_ai_dispatch_schema_upgrade.py",), None
    elif args.suite == "ai-model":
        if not args.local_model_config or not args.local_model_config.is_file():
            parser.error("AI model qualification requires an explicit local HTTPS test registration")
        tests, selector = ("tests/integration/test_hosted_ai_text.py",), "local_dispatch_reaches_the_registered_model_once"
        suite_env = {"SOVA_TEST_LOCAL_MODEL_CONFIG": str(args.local_model_config.resolve())}
        if args.local_model_quality:
            selector += f" or (test_local_model_quality and {args.local_model_quality})"
            suite_timeout = 720
            suite_env["SOVA_TEST_LOCAL_MODEL_QUALITY"] = "1"
            suite_env["SOVA_TEST_LOCAL_MODEL_QUALITY_PROFILE"] = args.local_model_quality
    elif args.suite == "core":
        tests, selector, suite_timeout = CORE_TESTS, None, 480
    elif args.suite == "plan-evidence":
        tests = ("tests/integration/test_service_worker.py",)
        selector = "workspace_worker_evidence or indexed_runtime_gate or what_each_probe_observed"
    elif args.suite == "service-runtime":
        tests, selector, suite_timeout = ("tests/integration/test_service_runtime_journey.py",), None, 420
    elif args.suite == "protection":
        tests = ("tests/integration/test_service_worker.py", "tests/integration/test_service_control_plane.py")
        selector = "protection or independent_placement or test_revocation_after_route_reservation"
        suite_timeout = 300
    elif args.suite == "harbor-evidence":
        tests = ("tests/integration/test_postgres_security_patch.py",)
        selector = "harbor_patch_requires_verified_candidate"
    elif args.suite == "program":
        tests = ("tests/integration/test_native_program_observation.py", "tests/integration/test_service_worker.py")
        selector = ("test_native_readiness or test_opted_in_worker_requires_current_and_causal_program_evidence "
                    "or test_program_rejects_superseded_environment_before_target_writes")
        suite_timeout = 420
        if args.alert_runtime:
            program_prometheus = pinned_prometheus(parser, args.alert_runtime)
            suite_env.update(DOCKER_CONTEXT="desktop-linux", SOVA_TEST_PROGRAM_TELEMETRY_IMAGE=program_prometheus)
        if retained_tools:
            tests += ("tests/integration/test_retained_restore_handoff.py",)
            selector += " or test_retained_restore_is_required_by_the_actual_handoff"
    elif args.suite == "cutover-budget":
        tests = ("tests/integration/test_service_worker.py", "tests/integration/test_cutover_timing_postgres.py")
        selector = ("pause_budget or durable_pause_start or test_real_timing_is_plan_bound "
                    "or test_a_worker_takes_an_admitted_handoff_to_completion "
                    "or test_failed_order_effects_in_equal_data_block_target_activation")
    elif args.suite == "subscription":
        tests, selector = ("tests/integration/test_postgres_subscription_catalog.py",), None
    elif args.suite == "scanned-runtime":
        if (not args.scanner_runtime or not args.scanner_runtime.is_dir() or not args.scanner_tool
                or not args.scanner_tool.is_file() or os.environ.get("DOCKER_CONTEXT") != "desktop-linux"):
            parser.error("Scanned runtime requires explicit local Docker, owned kind assets and a scanner binary")
        tests = ("tests/integration/test_postgres_security_patch.py",)
        selector, suite_timeout = "scanner_backed_kubernetes_remediation", 750
        suite_env = {"DOCKER_CONTEXT": "desktop-linux", "SOVA_TEST_CONTROL_POOL_PINNED": "1",
                     "SOVA_TEST_LOCAL_SCANNED_RUNTIME": str(args.scanner_runtime.resolve()),
                     "SOVA_TEST_LOCAL_TRIVY": str(args.scanner_tool.resolve())}
        if args.scanner_order_workload:
            suite_env["SOVA_TEST_SCANNER_ORDERS"] = "1"
        if args.scanner_order_harbor:
            suite_env["SOVA_TEST_SCANNER_ORDER_HARBOR"] = "1"
    elif args.suite == "authority":
        tests, selector = ("tests/integration/test_s3_authority_witness.py",), None
        suite_env, storage_ca = owned_object_storage(parser)
    else:
        from qualification_workspace_oidc import OPTIMIZED_IMAGE

        if ((args.suite == "journey") != bool(args.journey_case)
                or not args.browser_tools or not args.browser_node or not args.browser_executable
                or not all(path.is_absolute() and path.is_file() for path in (
                    args.browser_tools / "node_modules/playwright-core/index.mjs", args.browser_node, args.browser_executable))
                or not (repo / "console/dist/workspace/index.html").is_file()
                or os.environ.get("DOCKER_CONTEXT") != "desktop-linux"):
            parser.error("Browser qualification requires a built console, local Docker, exact browser tooling, "
                         "and --journey-case for the journey suite only")
        if args.suite == "journey":
            tests, selector = ("tests/integration/test_workspace_user_journey.py",), args.journey_case
            identity_owner = "workspace-journey-" + uuid4().hex
        else:
            tests, selector = ("tests/integration/test_workspace_change_history_browser.py",), None
            identity_owner = "change-history-" + uuid4().hex
        suite_timeout = 750
        suite_env = {"DOCKER_CONTEXT": "desktop-linux", "SOVA_TEST_WORKSPACE_JOURNEY_OWNER": identity_owner,
                     "SOVA_TEST_JOURNEY_KEYCLOAK_IMAGE": OPTIMIZED_IMAGE, "SOVA_TEST_JOURNEY_IDENTITY_SETUP": "realm-import",
                     "SOVA_TEST_RECOVERY_BROWSER_TOOLS": str(args.browser_tools),
                     "SOVA_TEST_RECOVERY_BROWSER_EXECUTABLE": str(args.browser_executable),
                     "SOVA_TEST_RECOVERY_BROWSER_NODE": str(args.browser_node)}
        if measured_cost:
            suite_env.update(SOVA_TEST_HISTORY_MEASURED_COST_FILE=str(measured_cost),
                             SOVA_TEST_HISTORY_MEASURED_COST_SHA256=args.history_measured_cost_sha256)
        if args.journey_haproxy:
            suite_env["SOVA_TEST_WORKSPACE_HAPROXY"] = str(args.journey_haproxy)
        if args.journey_independent_placement:
            suite_env["SOVA_TEST_WORKSPACE_INDEPENDENT_PLACEMENT"] = "1"
        if args.journey_online_cdc:
            suite_env["SOVA_TEST_WORKSPACE_ONLINE_CDC"] = "1"
    output = args.artifacts.resolve()
    output.mkdir(mode=0o700)
    os.umask(0o077)
    env = {
        key: value
        for key, value in os.environ.items()
        if key in ("PATH", "HOME", "LANG", "LC_ALL")
    }
    env["PATH"] = str(pg) + ":" + env.get("PATH", "/usr/bin:/bin")
    stopped, transport_denials = {}, {}
    report = {
        "suite": args.suite,
        "case": args.journey_case,
        "runtime": "two independent PostgreSQL processes sharing one host" if consultation_replication else
        "three independent PostgreSQL processes sharing one host" if args.suite in (
            "intake", "program", "authority", "journey", "service-runtime", "subscription"
        )
        else "one PostgreSQL server with isolated fixture databases on the host",
        "architecture": platform.machine(),
        "host_os": platform.system(),
        "split_status_pool": args.split_status_pool,
        "parallel_intake_clients": intake_clients > 1,
        "intake_client_processes": intake_clients if args.suite == "intake" else None,
        "batch_intake_status": args.batch_intake_status if args.suite == "intake" else None,
        "intake_status_batch_wait_ms": ((args.intake_status_batch_wait_ms or 25)
                                       if args.suite == "intake" and args.batch_intake_status else None),
        "intake_status_start_delay_ms": args.intake_status_start_delay_ms if args.suite == "intake" else None,
        "prewarm_intake_writers": args.prewarm_intake_writers if args.suite == "intake" else None,
        "independent_intake_gateway": args.independent_intake_gateway if args.suite == "intake" else None,
        "cloud_resources_created": False,
        "qualification_issued": False,
        "started_at": datetime.now(UTC).isoformat(),
        "postgres_binary_sha256": args.postgres_sha256,
        "initdb_binary_sha256": args.initdb_sha256,
        "postgres_version": subprocess.check_output(
            [str(pg / "postgres"), "--version"], text=True, env=env
        ).strip(),
        "stopped": stopped,
        "missing_client_certificate_denied": transport_denials,
    }
    generated = []
    if args.suite in ("attachment-rotation", "attachment-browser", "consultation-transition") or args.encrypted_consultation:
        report["s3_tls_path"] = "direct" if storage_ca is not None else "relay"
    if args.suite == "authority":
        report["s3_tls_path"] = "direct" if storage_ca is not None else "http-fixture"
    if storage_ca is not None:
        with storage_ca.open("rb") as trust:
            report["s3_trust_sha256"] = file_digest(trust, "sha256").hexdigest()
    if identity_owner:
        report["identity_owner"] = identity_owner
    if identity_owner or args.suite in ("attachment-browser", "consultation-wss"):
        with args.browser_executable.open("rb") as executable:
            report["browser_executable_sha256"] = file_digest(executable, "sha256").hexdigest()
        report["browser_driver_lock_sha256"] = sha256((args.browser_tools / "package-lock.json").read_bytes()).hexdigest()
    sources = [repo / "tests" / path for path in (
        "qualification_native_postgres.py", "qualification_postgres.py", "qualification_source_integrity.py",
        "qualification_intake_client.py", "handoff_drive.py",
    )]
    sources.extend(repo / test for test in tests)
    if intake_edge:
        sources.extend((repo / "tests/qualification_intake_edge.py",
                        repo / "examples/qualification/intake-http2-requirements.txt"))
    if args.suite in ("intake", "intake-status"):
        sources.extend(sorted((repo / "src/sova/adapters/sql").glob("postgres_order_intake_v*.sql")))
    if args.suite == "intake":
        sources.append(repo / "tests/qualification_orders.py")
    if args.suite == "service-runtime":
        sources.extend(repo / path for path in (
            "tests/qualification_runtime.py", "tests/qualification_service.py", "tests/oidc_fixture.py",
            "tests/integration/test_order_http_handoff.py", "tests/integration/test_order_service_journey.py",
            "src/sova/service/auth.py", "src/sova/service/main.py", "src/sova/adapters/oidc_signing_keys.py",
        ))
    if args.suite == "core":
        sources.extend(repo / "tests" / name for name in (
            "adapter_conformance.py", "postgres_business.py", "postgres_fixtures.py",
            "postgres_world.py", "qualification_fixture_placement.py",
        ))
    if args.suite == "authority":
        sources.extend(repo / "tests" / name for name in (
            "authority_effect_recovery.py", "authority_restore_support.py", "authority_write_transport.py", "handoff_support.py",
            "postgres_business.py", "postgres_fixtures.py", "s3_fixtures.py",
        ))
    if args.suite == "core":
        sources.extend(repo / "tests" / path for path in (
            "security_patch_support.py", "oidc_fixture.py", "ai_quality_samples.py",
        ))
        sources.extend(repo / path for path in (
            "src/sova/adapters/sql/postgres_external_change_observers_v1.sql",
            "src/sova/adapters/sql/postgres_external_change_observers_v2.sql",
            "src/sova/adapters/sql/postgres_external_change_observers_v3.sql",
            "src/sova/adapters/postgres_change_feed.py", "src/sova/service/schema.py",
        ))
    if args.suite in ("core", "platform-sessions", "platform-exit"):
        sources.append(repo / "tests" / "platform_exit_support.py")
    if args.suite in ("core", "journey", "independence", "authority", "platform-exit", "intake"):
        sources.extend(repo / "src/sova/adapters" / name for name in (
            "postgres_offline_copy.py", "postgres_handoff_probes.py", "postgres_digest.py", "postgres_row_copy.py",
            "postgres_logical_replication.py", "postgres_connections.py",
        ))
    if args.suite == "platform-exit":
        sources.extend(repo / "tests" / path for path in (
            "qualification_pg_tools.py", "postgres_fixtures.py", "postgres_business.py", "kind_support.py",
            "keycloak_fixtures.py", "s3_fixtures.py",
        ))
    if args.suite == "recovery":
        sources.extend(repo / "tests" / path for path in (
            "postgres_fixtures.py", "postgres_business.py", "qualification_fixture_clock.py",
            "qualification_orders.py", "security_patch_support.py",
        ))
    if args.suite in ("core", "independence"):
        sources.extend(repo / path for path in (
            "src/sova/application/exit_readiness.py", "src/sova/domain/exit_readiness.py",
            "src/sova/service/control_plane.py", "src/sova/service/api.py",
            "src/sova/adapters/postgres_handoff_authority.py",
            "tests/handoff_support.py", "tests/postgres_fixtures.py",
        ))
    if args.suite == "intake" and args.intake_program_gate:
        sources.extend(repo / path for path in (
            "tests/qualification_intake_cli.py", "tests/qualification_intake_program.py",
            "tests/integration/test_service_worker.py", "src/sova/qualification/client_completion_runtime.py",
            "src/sova/qualification/__main__.py", "src/sova/adapters/postgres_readonly.py",
            "src/sova/adapters/postgres_effects.py", "src/sova/qualification/postgres_orders.py",
        ))
    if clouds:
        sources.extend(repo / "infra/personal-journey" / name for name in (
            "aws_native_trial.py", "aws_direct_trial.py", "gcp_native_trial.py", "gcp_rke2_canary.py",
            "gcp_trial_source.py", "qualify_aws_gcp.py", "workspace_source_orders.py",
        ))
    if args.intake_cloud_pair:
        report["runtime"] = "owned AWS and GCP PostgreSQL peers, native control database and local HTTPS applications"
        sources.append(repo / "tests/qualification_workspace_cloud.py")
    if args.suite == "journey":
        if args.journey_haproxy:
            report["haproxy_binary_sha256"] = args.journey_haproxy_sha256
        if linux_db:
            report["runtime"] = "two independent native PostgreSQL processes and a local Linux VM target"
            report["linux_target_postgres_image"] = linux_db
        if linux_db_build:
            report["linux_target_postgres_oci"] = linux_db_build
            sources.append(repo / "examples/order-canary/Postgres.Dockerfile")
        if clouds:
            names = {"aws": "AWS EC2", "gcp": "GCP Compute Engine"}
            source_name = names[clouds["source"][0]]
            if "target" in clouds:
                target_name = names[clouds["target"][0]] + " app and PostgreSQL"
            else:
                target_name = "local Linux VM target" if linux_db else "independent native local PostgreSQL target"
            report["runtime"] = f"owned {source_name} app and PostgreSQL, {target_name}, native control database"
        if args.journey_private_managed_peers:
            report["runtime"] = "owned private RDS and Cloud SQL with a native control database and local HTTPS apps"
            report["external_owned_managed_peers"] = True
            sources.extend(repo / "tests" / name for name in ("qualification_managed_peers.py", "managed_postgres.py"))
        if linux_app:
            report["linux_target_oci"] = linux_app
            sources.extend((repo / "tests/qualification_workspace_linux_app.py",
                            repo / "tests/qualification_workspace_observation.py", repo / "tests/qualification_workspace_browser.mjs",
                            repo / "examples/order-canary/Dockerfile", repo / "examples/order-canary/requirements.lock"))
        sources.extend(repo / "tests" / name for name in (
            "qualification_workspace_orders.py", "qualification_workspace_edge.py", "qualification_workspace_linux.py",
            "qualification_workspace_cloud.py", "qualification_orders.py", "postgres_fixtures.py",
            "integration/test_order_intake.py", "integration/test_worker_process_journey.py",
        ))
    if args.suite == "program":
        sources.extend(repo / path for path in (
            "src/sova/qualification/client_completion.py", "src/sova/qualification/http_orders.py",
            "src/sova/qualification/requests.py", "src/sova/qualification/azure_blob_parity.py",
            "src/sova/qualification/ai_dispatch_receipts.py", "src/sova/domain/ai_dispatch_evidence.py",
            "src/sova/domain/priced_comparison.py", "src/sova/service/cost_comparison.py",
            "src/sova/qualification/priced_comparison.py", "src/sova/qualification/program_delivery.py",
            "src/sova/qualification/__main__.py",
            "src/sova/adapters/postgres_ai_dispatch.py", "tests/integration/test_hosted_ai_text.py",
            "src/sova/domain/azure_blob_parity.py", "src/sova/domain/azure_vault_parity.py",
            "src/sova/qualification/azure_vault_parity.py", "src/sova/interfaces/azure_vault_verification.py",
            "src/sova/domain/service_contracts.py", "src/sova/domain/migration_program.py",
            "src/sova/interfaces/azure_blob_inventory.py",
            "src/sova/qualification/service_level.py",
            "src/sova/service/program_observation.py", "src/sova/service/worker.py",
            "src/sova/adapters/postgres_migration_programs.py", "tests/qualification_orders.py",
            "tests/integration/test_order_intake.py", "tests/postgres_business.py",
            "tests/qualification_intake_cli.py",
        ))
        if program_prometheus:
            sources.extend(repo / path for path in (
                "tests/integration/test_telemetry_window_live.py", "tests/integration/order_prometheus_scrape.py",
                "src/sova/domain/telemetry_window.py", "src/sova/qualification/telemetry_window.py",
                "src/sova/service/plan_gate_receipts.py", "src/sova/service/prometheus_samples.py",
            ))
        if retained_tools:
            sources.extend(repo / path for path in (
                "tests/qualification_native_pitr.py", "tests/qualification_retained_pitr.py",
                "src/sova/adapters/s3_recovery_archive.py", "src/sova/interfaces/recovery_archive.py",
                "src/sova/domain/retained_restore.py", "src/sova/qualification/order_app.py",
            ))
            if program_prometheus:
                sources.extend(repo / path for path in (
                    "src/sova/domain/audit_continuity.py", "src/sova/interfaces/lifecycle_audit.py",
                    "src/sova/qualification/audit_continuity.py",
                ))
            report["retained_handoff_toolchain_sha256"] = sha256(args.retained_handoff_tools.read_bytes()).hexdigest()
    if args.suite == "telemetry-window" and identity_owner:
        sources.extend(repo / "tests" / name for name in ("qualification_gate_receipt_browser.py",
                                                         "qualification_gate_receipt_browser.mjs"))
    if args.suite in ("cutover-budget", "protection"):
        sources.extend(repo / path for path in (
            "src/sova/service/worker.py", "src/sova/application/handoff_coordinator.py",
            "src/sova/adapters/postgres_effects.py", "tests/postgres_business.py", "tests/qualification_timing.py",
        ))
    if args.suite == "cutover-budget":
        sources.append(repo / "tests/qualification_intake_program.py")
    if args.suite == "protection":
        sources.extend(repo / path for path in (
            "src/sova/service/api.py", "src/sova/service/control_plane.py", "src/sova/service/placement_observation.py",
            "src/sova/domain/placement.py", "src/sova/domain/plan_lowering.py", "src/sova/interfaces/placement_evidence.py",
            "tests/worker_crash_child.py",
        ))
    if args.suite == "subscription":
        sources.extend(repo / "tests" / path for path in (
            "adapter_conformance.py", "postgres_fixtures.py", "integration/test_order_intake.py",
        ))
    if args.suite == "intake-status":
        sources.extend(repo / "tests" / path for path in (
            "qualification_postgres.py", "postgres_fixtures.py", "integration/order_prometheus_scrape.py",
        ))
        sources.extend(repo / "src/sova" / path for path in (
            "qualification/order_intake_observer.py", "service/operational_reads.py", "service/prometheus_samples.py",
        ))
    if linux_intake_owner:
        sources.append(repo / "tests/qualification_linux_intake.py")
    if args.suite in ("attachment-rotation", "attachment-browser"):
        report["openbao_sha256"] = args.openbao_sha256
        sources.extend(repo / path for path in (
            "tests/integration/test_consultation_workload.py", "tests/postgres_fixtures.py", "tests/s3_fixtures.py",
            "examples/consultation/schema.sql",
        ))
        sources.extend(sorted((repo / "examples/consultation").glob("*.py")))
    if args.suite == "attachment-browser":
        sources.extend(repo / "tests" / name for name in (
            "qualification_consultation_attachment_browser.mjs", "qualification_orders.py",
        ))
        sources.extend(repo / "examples/consultation/web" / name for name in ("index.html", "app.js", "style.css"))
    if args.suite == "consultation":
        sources.extend(sorted((repo / "examples/consultation").glob("*.py")))
        sources.append(repo / "tests/postgres_fixtures.py")
    if args.suite == "consultation-transition" or args.encrypted_consultation:
        report["openbao_sha256"] = args.openbao_sha256
    if consultation_replication:
        sources.extend(sorted((repo / "examples/consultation").glob("*.py")))
        sources.extend(repo / "tests" / name for name in (
            "postgres_fixtures.py", "replication_support.py", "s3_fixtures.py",
            "integration/test_onprem_object_encryption.py",
        ))
        sources.append(repo / "examples/consultation/schema.sql")
    if args.suite == "consultation-wss":
        sources.extend(repo / "tests" / name for name in (
            "qualification_consultation_websocket.py", "qualification_consultation_websocket.mjs",
            "qualification_orders.py", "qualification_workspace_edge.py",
        ))
        sources.extend(repo / "examples/consultation/web" / name for name in ("index.html", "app.js", "style.css"))
    if args.suite in ("ai-transport", "ai-model"):
        sources.extend(repo / path for path in (
            "src/sova/adapters/ai_text_routes.py", "src/sova/service/ai_text.py",
            "tests/postgres_fixtures.py", "tests/ai_quality_samples.py",
        ))
    if args.suite in ("alert-delivery", "collector"):
        sources.extend(repo / "tests" / path for path in (
            "postgres_fixtures.py", "qualification_alert_delivery.py", "qualification_alert_receiver.py",
            "integration/otel_metrics_backend.py",
        ))
        sources.extend(sorted((repo / "examples/consultation").glob("*.py")))
        sources.extend(sorted((repo / "deploy/observability/metrics").glob("*")))
        report["alert_runtime_sha256"] = sha256(args.alert_runtime.read_bytes()).hexdigest()
    if args.suite == "scanned-runtime":
        sources.extend(repo / "tests" / path for path in (
            "qualification_kind_scanner.py", "qualification_kind_harbor.py", "qualification_pool.py",
            "postgres_fixtures.py", "security_patch_support.py",
        ))
        if args.scanner_order_workload:
            sources.extend((repo / "tests/qualification_kind_orders.py",
                            repo / "examples/order-canary/Dockerfile",
                            repo / "examples/order-canary/Postgres.Dockerfile"))
        if args.scanner_order_harbor:
            sources.extend((repo / "tests/qualification_order_harbor_agent.py",
                            repo / "tests/qualification_stage_order_harbor.py"))
    sources.extend(sorted(path for path in (repo / "src/sova").rglob("*") if path.suffix in {".py", ".sql"}))
    if identity_owner:
        sources.extend([repo / "tests" / path for path in (
            "contract_world.py", "qualification_workspace_oidc.py", "qualification_imported_identity.py",
            "qualification_runtime.py", "qualification_workspace_browser.mjs", "qualification_service.py", "qualification_worker.py",
        )])
        if args.suite == "history":
            sources.append(repo / "tests/qualification_change_history_browser.mjs")
        generated.extend(sorted(path for path in (repo / "console/dist").rglob("*") if path.is_file()))
    report.update(record_sources(repo, sources, generated))

    if args.intake_cloud_pair:
        from qualification_workspace_cloud import preflight_workspace_cloud_pair

        report["cloud_preflight_only"] = args.intake_cloud_preflight_only
        pair = {side: provider for side, (provider, _) in clouds.items()}
        report["intake_cloud_databases"] = pair
        if not report["source_checkout_mismatches"]:
            report["cloud_preflight"] = preflight_workspace_cloud_pair(
                output, pair, allow_temporary_aws_role=args.journey_allow_temporary_aws_role,
            )
        report["source_changes_detected"] = changed_sources(repo, report["sources_sha256"], report["source_links_sha256"])
        findings = report.get("cloud_preflight", {})
        readback_passed = (set(findings) == set(pair) and all(row["readback_passed"] for row in findings.values()))
        report["cloud_preflight_ready"] = (readback_passed and not report["source_changes_detected"]
                                           and all(row["ready_to_attempt"] for row in findings.values()))
        if args.intake_cloud_preflight_only or not report["cloud_preflight_ready"]:
            report["passed"] = False
            (output / "run.json").write_text(json.dumps(report, indent=2) + "\n")
            return 0 if report["cloud_preflight_ready"] else 1

    def interrupt(signum, _frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, interrupt)
    cloud_receipts = {}
    try:
        with (
            TemporaryDirectory(prefix="sova-qualification-pg-", dir="/tmp") as temp,
            ExitStack() as stack,
        ):
            root = Path(temp)
            subprocess_sources = source_paths
            if http2_wheels:
                wheel_directory = root / "http2-wheels"
                wheel_directory.mkdir(mode=0o700)
                staged_wheels = []
                for name, payload in http2_wheels.items():
                    wheel = wheel_directory / name
                    wheel.write_bytes(payload)
                    staged_wheels.append(wheel)
                subprocess_sources = (*source_paths, *staged_wheels)
            if client_cpus:
                os.sched_setaffinity(0, server_cpus)
                stack.callback(os.sched_setaffinity, 0, available_cpus)
            sides = {
                "intake": ("control", "source", "target"),
                "program": ("control", "source", "target"),
                "service-runtime": ("control", "source", "target"),
                "subscription": ("control", "source", "target"),
                "journey": ("control", "source", "target"),
                "consultation-transition": ("control", "consultation-target"),
                "consultation-wss": ("control", "consultation-target"),
                "authority": ("control", "authority-source", "authority-target"),
            }.get(args.suite, ("control",))
            if args.journey_private_managed_peers:
                sides = ("control",)
            servers = {
                side: start(
                    root,
                    side,
                    stack,
                    pg=pg,
                    output=output,
                    env=env,
                    stopped=stopped,
                    transport_denials=transport_denials,
                )
                for side in sides if side not in clouds and not (side == "target" and linux_db)
            }
            linux_network = None
            if linux_db:
                from qualification_workspace_linux import start_linux_target

                servers["target"], linux_network = start_linux_target(
                    root, stack, image=linux_db, output=output, stopped=stopped,
                    transport_denials=transport_denials, built=bool(linux_db_build),
                )
                if linux_db_build:
                    report["linux_target_postgres_nonroot_verified"] = True
            cloud_configs = {}
            if clouds:
                from qualification_workspace_cloud import start_workspace_cloud_peer

                run, token = "workspace-" + uuid4().hex, token_urlsafe(40)
                for side, (provider, destination) in clouds.items():
                    publisher = cloud_configs["source"] if use_cloud_cdc and cloud_cdc_pair and side == "target" else None
                    servers[side], cloud_configs[side], cloud_receipts[side] = start_workspace_cloud_peer(
                        root, stack, provider=provider, side=side, artifacts=destination, run=run, token=token,
                        allow_temporary_role=args.journey_allow_temporary_aws_role and provider == "aws",
                        replication_trial=use_cloud_cdc and side == "source", publisher_config=publisher,
                    )
            local = env | {
                "AWS_EC2_METADATA_DISABLED": "true",
                "PYTHONPATH": os.pathsep.join(map(str, subprocess_sources)),
                "SOVA_TEST_POSTGRES_DSN": servers["control"],
                "SOVA_TEST_QUALIFICATION_ARTIFACTS": str(output),
            } | suite_env
            if args.suite == "core":
                local["SOVA_TEST_POSTGRES_REPLICATION_CONNINFO"] = servers["control"]
            if args.journey_private_managed_peers:
                local.update(SOVA_TEST_INDEPENDENT_WORKSPACE_DATABASES="1",
                             SOVA_TEST_WORKSPACE_PRIVATE_MANAGED_PEERS=str(args.journey_private_managed_peers))
            elif args.suite in ("journey", "program", "service-runtime", "subscription"):
                local.update(SOVA_TEST_INDEPENDENT_WORKSPACE_DATABASES="1",
                             SOVA_TEST_PROGRAM_INDEPENDENT="1",
                             SOVA_TEST_ORDER_INDEPENDENT_SOURCE_DSN=servers["source"],
                             SOVA_TEST_ORDER_INDEPENDENT_TARGET_DSN=servers["target"],
                             SOVA_TEST_POSTGRES_REPLICATION_CONNINFO=servers["source"])
            if args.suite == "intake":
                local.update(SOVA_TEST_ORDER_INDEPENDENT_SOURCE_DSN=servers["source"],
                             SOVA_TEST_ORDER_INDEPENDENT_TARGET_DSN=servers["target"],
                             SOVA_TEST_POSTGRES_REPLICATION_CONNINFO=servers["source"],
                             SOVA_TEST_INDEPENDENT_DISPATCHERS="1", SOVA_TEST_INTAKE_ADMIN_POOL="1",
                             SOVA_TEST_INTAKE_CONTROL_POOL="1", SOVA_TEST_CONTROL_POOL_PINNED="1",
                             SOVA_TEST_INTAKE_STORE_POOL="1", SOVA_TEST_INDEPENDENT_INTAKE_CLIENT="1",
                             SOVA_TEST_SPLIT_STATUS_POOL="1" if args.split_status_pool else "0",
                             SOVA_TEST_BATCH_INTAKE_STATUS="1" if args.batch_intake_status else "0",
                             SOVA_TEST_INTAKE_STATUS_BATCH_WAIT_MS=str(args.intake_status_batch_wait_ms or ""),
                             SOVA_TEST_INTAKE_STATUS_START_DELAY_MS=str(args.intake_status_start_delay_ms),
                             SOVA_TEST_PREWARM_INTAKE_WRITERS="1" if args.prewarm_intake_writers else "0",
                             SOVA_TEST_PREWARM_INTAKE_WRITER_POOL="1" if args.prewarm_intake_writer_pool else "0",
                             SOVA_TEST_INTAKE_WRITER_KEEPALIVE_SECONDS=str(writer_keepalive),
                             SOVA_TEST_SINGLE_INTAKE_WRITER_CONNECTION="1" if args.single_intake_writer_connection else "0",
                             SOVA_TEST_INTAKE_WRITER_SLOTS=str(args.intake_writer_slots) if args.intake_writer_slots is not None else "",
                             SOVA_TEST_INDEPENDENT_INTAKE_GATEWAY="1" if args.independent_intake_gateway else "0",
                             SOVA_TEST_CAPTURE_INTAKE_CLIENT_EVIDENCE="1" if args.capture_intake_client_evidence else "0",
                             SOVA_TEST_EXCLUSIVE_INTAKE_WAL="1" if args.exclusive_intake_journal_wal else "0",
                             SOVA_TEST_INTAKE_WAL_PAGE_BYTES=str(args.intake_journal_page_bytes) if args.intake_journal_page_bytes is not None else "",
                             SOVA_TEST_DEFER_INTAKE_WAL_CHECKPOINT="1" if args.defer_intake_wal_checkpoint else "0",
                             SOVA_TEST_OFFLOAD_INTAKE_JOURNAL="1" if args.offload_intake_journal else "0",
                             SOVA_TEST_INTAKE_OFFER_DISPATCH=args.intake_offer_dispatch or "",
                             SOVA_TEST_MEASURE_INTAKE_JOURNAL_WORKER="1" if args.measure_intake_journal_worker else "0",
                             SOVA_TEST_INTAKE_PIN_JOURNAL_TO_CLIENT="1" if args.pin_intake_journal_to_client else "0",
                             SOVA_TEST_INTAKE_PROGRAM_GATE="1" if args.intake_program_gate else "0",
                             SOVA_TEST_INTAKE_CLIENT_PROCESSES=str(intake_clients),
                             SOVA_TEST_INTAKE_LOAD_PROFILE=args.profile)
                if intake_edge:
                    local.update(SOVA_TEST_INTAKE_EDGE_PROTOCOL=args.intake_edge_protocol,
                                 SOVA_TEST_INTAKE_EDGE_BINARY=str(args.intake_edge_haproxy),
                                 SOVA_TEST_INTAKE_EDGE_SHA256=intake_edge["edge_sha256"],
                                 SOVA_TEST_INTAKE_EDGE_HTTP2_REQUIREMENTS_SHA256=intake_edge["edge_http2_requirements_sha256"])
                if args.intake_cloud_pair:
                    local["SOVA_TEST_INTAKE_CLOUD_PAIR"] = "1"
                if client_cpus:
                    local["SOVA_TEST_INTAKE_RESERVED_CLIENT_CPUS"] = ",".join(map(str, client_cpus))
                if journal_cpu is not None:
                    local["SOVA_TEST_INTAKE_RESERVED_JOURNAL_CPU"] = str(journal_cpu)
            if args.suite == "authority":
                local.update(SOVA_TEST_AUTHORITY_SOURCE_DSN=servers["authority-source"],
                             SOVA_TEST_AUTHORITY_TARGET_DSN=servers["authority-target"])
            for side, path in cloud_configs.items():
                local[f"SOVA_TEST_WORKSPACE_CLOUD_{side.upper()}"] = str(path)
            if linux_app:
                local["SOVA_TEST_WORKSPACE_LINUX_APP"] = json.dumps(linux_app | {"network": linux_network})
            target_monitor = None
            if consultation_replication:
                target = servers["consultation-target"]
                local.update(SOVA_TEST_SECOND_POSTGRES_DSN=target,
                             SOVA_TEST_POSTGRES_TLS_ROOT=str(root / "control"),
                             SOVA_TEST_NATIVE_CONSULTATION_REPLICATION="1")
            monitor = ClockWatch(servers["control"])
            monitor.start()
            try:
                if consultation_replication:
                    observer = ClockWatch(target)
                    observer.start()
                    target_monitor = observer
                with (output / "pytest.log").open("w") as log:
                    test = [
                        sys.executable,
                        "-m",
                        "pytest",
                        "-q",
                        "--tb=short",
                        "-p",
                        "no:cacheprovider",
                        *tests,
                        *(["-k", selector] if selector else []),
                        "--junitxml=" + str(output / "results.xml"),
                    ]
                    report["pytest_exit_code"] = run_test(test, local, log, timeout=suite_timeout)
            finally:
                try:
                    if target_monitor is not None:
                        report["target_clock_checks"] = target_monitor.stop()
                finally:
                    report["clock_checks"] = monitor.stop()
        report["database_files_removed"] = not root.exists()
        expected_local = set(sides) - clouds.keys()
        report["cloud_resources_created"] = any(receipt["provisioning_started"] for receipt in cloud_receipts.values())
        for side, (provider, _) in clouds.items():
            cleanup_key = f"{provider}_cleanup_verified"
            receipt = cloud_receipts.get(side, {})
            report[cleanup_key] = receipt.get(cleanup_key) is True
            report[f"{provider}_access_key_absent"] = receipt.get("local_access_key_absent") is True
        result_file = output / "results.xml"
        test_fields = ("tests", "skipped", "failures", "errors")
        counts = dict.fromkeys(test_fields, 0)
        try:
            testsuite = parse(result_file).find("testsuite")
            if testsuite is not None:
                counts = {key: int(testsuite.get(key, "0")) for key in test_fields}
        except (OSError, ParseError, ValueError):
            pass
        report["test_counts"] = counts
        report["passed"] = (report["pytest_exit_code"] == 0 and report["clock_checks"]["passed"]
                            and counts["tests"] > counts["skipped"] and not (counts["failures"] or counts["errors"])
                            and report["database_files_removed"] and stopped == transport_denials
                            and set(stopped) == expected_local and all(stopped.values())
                            and all(report[f"{provider}_cleanup_verified"] and report[f"{provider}_access_key_absent"]
                                    for provider in providers))
        if identity_owner and report["passed"]:
            if args.suite == "journey":
                case = f"workspace-user-journey-{args.journey_case}"
                journey = json.loads((output / f"{case}.json").read_text())
                durable = journey["durable_order"]
                expected = {"accepted_http_status": 202, "deferred_during_fence": True}
                if args.journey_case == "unknown":
                    expected.update(state="accepted", matching_rows=0)
                else:
                    expected.update(state="confirmed", served_by="target", matching_rows=1)
                if args.journey_case == "failback":
                    expected.update(visible_after_failback=True, failback_order={
                        "accepted_http_status": 202, "deferred_during_fence": True,
                        "state": "confirmed", "served_by": "source", "matching_rows": 1,
                    })
                browser_verified = (journey["browser"].get("plan_workload_map_visible") is True
                                    and journey["browser"].get("polling_after_update_failure") is True
                                    and journey["browser"].get("live_plan_updates_reconnected") is True
                                    and journey["browser"].get("plan_worker_measurements_visible") is True
                                    and journey["independent_database_servers"] is True and durable == expected)
                if args.journey_independent_placement:
                    report["browser_verified_independent_placement"] = (
                        journey["browser"].get("independent_placement_visible") is True
                        and journey.get("independent_placement") == {
                            "waited_with_source_active": True, "published": 3,
                            "browser_visible": 3, "fixture_inventory": True,
                        })
                    browser_verified &= report["browser_verified_independent_placement"]
                if args.journey_private_managed_peers:
                    managed = journey.get("private_managed_store_direction", {})
                    direction_verified = type(managed) is dict and set(managed) == {"source", "target"} and (
                        {managed["source"], managed["target"]} == {"aws", "gcp"})
                    report["private_managed_browser_verified"] = direction_verified and all(journey.get(flag) is True for flag in (
                        "managed_target_verified_tls_and_rejected_source_credential",
                        "managed_return_verified_tls_and_rejected_target_credential",
                    ))
                    browser_verified &= report["private_managed_browser_verified"]
                if args.journey_online_cdc:
                    continued_to_stabilization = args.journey_case == "complete"
                    report["browser_verified_online_cdc"] = journey.get("online_sync") == {
                        "writes_confirmed_while_syncing": 3, "read_back_before_fence": 3,
                        "logical_stream_tls": True, "replication_objects_removed": True,
                    } and (journey["measurement"]["counts"]["confirmed_requests"] == (6 if continued_to_stabilization else 7)
                           and journey.get("forward_profile_stabilization_completed") is continued_to_stabilization)
                    browser_verified &= report["browser_verified_online_cdc"]
                    report["online_cdc_forward_stabilization_verified"] = bool(
                        report["browser_verified_online_cdc"] and continued_to_stabilization)
                    if clouds:
                        scoped_reader = f"{clouds['source'][0]}_scoped_cdc_reader_verified"
                        report[scoped_reader] = journey.get(scoped_reader) is True
                        browser_verified &= report[scoped_reader]
                    if cloud_cdc_pair:
                        private_subscription = f"{clouds['target'][0]}_private_subscription_confirmed"
                        report[private_subscription] = journey.get(private_subscription) is True
                        browser_verified &= report[private_subscription]
                report["durable_order_sha256"] = sha256(json.dumps(durable, sort_keys=True).encode()).hexdigest()
                if args.journey_haproxy:
                    restarts = {"complete": ["target"], "unknown": ["source"], "failback": ["target", "source"]}
                    edge = journey["stable_haproxy_edge"]
                    browser_verified = browser_verified and edge == {
                        "tls": True, "verified_restarts": restarts[args.journey_case],
                    }
                    report["stable_haproxy_edge"] = edge
                    for side, (provider, _) in clouds.items():
                        verified = f"run_owned_{provider}_app_verified"
                        report[verified] = journey.get(verified) is True
                        profile = f"physical_{side}_profile"
                        report[profile] = journey.get(profile)
                        expected_backend = {"aws": "ec2", "gcp": "gce"}[provider]
                        browser_verified = (browser_verified and report[verified] and report[profile] == {
                            "provider": provider, "backend": expected_backend, "architecture": "amd64",
                        })
                    if "target" in clouds:
                        checks = ["target_rejected_original_database_credentials"]
                        if args.journey_case == "failback":
                            checks.extend(("original_cloud_app_verified_after_failback",
                                           "original_rejected_target_database_credentials"))
                        for check in checks:
                            report[check] = journey.get(check) is True
                            browser_verified &= report[check]
                    if linux_app:
                        report["linux_target_app_verified"] = journey.get("linux_target_app_verified") is True
                        browser_verified = browser_verified and (
                            report["linux_target_app_verified"] == (args.journey_case != "unknown")
                            and journey.get("linux_target_app_ready") is True
                        )
                        if args.journey_case in ("complete", "unknown"):
                            map_readback = journey["browser"].get("linux_map_observed")
                            browser_verified = browser_verified and map_readback is (args.journey_case == "complete")
                            report["linux_map_observed"] = map_readback
                            if args.journey_case == "complete":
                                skew_checked = journey["browser"].get("browser_clock_skew_verified") is True
                                browser_verified = browser_verified and skew_checked
                                report["browser_clock_skew_verified"] = skew_checked
                    with args.journey_haproxy.open("rb") as executable:
                        browser_verified = browser_verified and (
                            file_digest(executable, "sha256").hexdigest() == args.journey_haproxy_sha256
                        )
            elif args.suite == "telemetry-window":
                case = "gate-history-browser"
                browser = output / case / "browser.json"
                shown = json.loads(browser.read_text())
                screenshot = output / case / "recorded-gate.png"
                browser_verified = (shown["pkce"] is True and shown["detail_status"] == 200
                                    and shown["phase"] == "before_activation" and 1 <= shown["evidence_count"] <= 256
                                    and shown["authorizes_execution"] is False and shown["receipt_visible"] is True
                                    and shown["mobile_receipt_wraps"] is True and shown["bound_current_plan"] is True
                                    and shown["current_evidence_expires_with_frozen_wall_clock"] is True
                                    and shown["recorded_receipt_retained_after_expiry"] is True
                                    and shown["prom_samples_read_over_authenticated_api"] is True
                                    and shown["operational_samples_expire_with_frozen_wall_clock"] is True
                                    and screenshot.is_file())
                report["gate_history_browser_sha256"] = sha256(browser.read_bytes()).hexdigest()
                if browser_verified:
                    report["gate_history_screenshot_sha256"] = sha256(screenshot.read_bytes()).hexdigest()
            else:
                case = "workspace-change-history"
                history = json.loads((output / "change-history-browser/result.json").read_text())
                failed_upload = output / "first-upload-overage-browser/result.json"
                failed_history = json.loads(failed_upload.read_text())
                failed_identity = json.loads((output / "workspace-first-upload-overage-identity.json").read_text())
                report["first_upload_failure_browser_sha256"] = sha256(failed_upload.read_bytes()).hexdigest()
                cost_screenshot = output / "change-history-browser/trial-costs.png"
                cost_screenshot_sha256 = sha256(cost_screenshot.read_bytes()).hexdigest()
                report["trial_cost_screenshot_sha256"] = cost_screenshot_sha256
                if measured_cost:
                    report["measured_trial_cost_registration_sha256"] = args.history_measured_cost_sha256
                browser_verified = (history["scoped_billing_visible"] is True and history["fixture_billing_exports"] is True
                                    and history["provider_rate_capture_visible"] is True and history["fixture_public_rates"] is True
                                    and history["same_run_trial_cost_visible"] is True
                                    and history["pinned_trial_billing_visible"] is True
                                    and failed_history["pinned_trial_billing_visible"] is True
                                    and failed_history["altered_trial_billing_rejected"] is True
                                    and history["unlinked_trial_billing_rejected"] is (not bool(measured_cost))
                                    and failed_history["unlinked_trial_billing_rejected"] is True
                                    and history["fixture_trial_costs"] is (not bool(measured_cost))
                                    and failed_history["fixture_trial_costs"] is True
                                    and history["trial_cost_screenshot_sha256"] == cost_screenshot_sha256
                                    and history["bounded_client_completion_visible"] is True
                                    and failed_history["signed_first_upload_failure_visible"] is True
                                    and failed_history["bounded_client_completion_visible"] is False
                                    and failed_identity["run_id"].startswith("sova-journey-oidc-")
                                    and failed_identity["authorization_form_ready"] is True
                                    and failed_identity["container_removed"] and failed_identity["network_removed"])
            identity = json.loads((output / f"{case}-identity.json").read_text())
            report["passed"] = (browser_verified and identity["run_id"].startswith("sova-journey-oidc-")
                                and identity.get("authorization_form_ready") is True
                                and identity["container_removed"] and identity["network_removed"])
        if args.suite == "intake-status" and "SOVA_TEST_INTAKE_PROMETHEUS_IMAGE" in suite_env and report["passed"]:
            scrape = output / "queue-prometheus.json"
            if scrape.is_file():
                result = json.loads(scrape.read_text())
                report["queue_prometheus_sha256"] = sha256(scrape.read_bytes()).hexdigest()
                report["passed"] = (result.get("backend_image") == suite_env["SOVA_TEST_INTAKE_PROMETHEUS_IMAGE"]
                                    and all(result.get(key) is True for key in (
                                        "registered_queue_scraped", "revocation_marked_unavailable_and_old_samples_hidden",
                                        "rebound_role_scraped", "scoped_queue_readback", "observer_stopped", "container_removed",
                                        "registered_secondary_served_fresh_metrics_after_primary_stop",
                                        "fallback_did_not_mask_queue_authority_revocation",
                                    )))
            else:
                report["passed"] = False
        if args.suite == "program" and report["passed"]:
            client_report = output / "independent-program-client-report.json"
            command_result = (output / "registered-client-command.json").read_bytes()
            report["registered_client_command_sha256"] = sha256(command_result).hexdigest()
            client_mismatch = (output / "registered-client-mismatch.json").read_bytes()
            report["registered_client_mismatch_sha256"] = sha256(client_mismatch).hexdigest()
            observation = json.loads((output / "independent-program-client-observation.json").read_text())
            report["program_client_report_sha256"] = sha256(client_report.read_bytes()).hexdigest()
            profile = json.loads(client_report.read_text())["required_workload_profile"]
            azure_summary = (output / "azure-blob-parity-acceptance.json").read_bytes()
            report["program_azure_blob_parity_sha256"] = sha256(azure_summary).hexdigest()
            vault_summary = (output / "azure-vault-parity-acceptance.json").read_bytes()
            report["program_azure_vault_parity_sha256"] = sha256(vault_summary).hexdigest()
            priced_summary = output / "priced-comparison-acceptance.json"
            priced_receipt = b"null"
            if priced_summary.is_file():
                priced_receipt = priced_summary.read_bytes()
                report["program_priced_comparison_sha256"] = sha256(priced_receipt).hexdigest()
            service_level = json.loads((output / "independent-program-slo-observation.json").read_text())
            report["program_service_level"] = {
                label: sha256((output / f"independent-program-slo-{side}.json").read_bytes()).hexdigest()
                for label, side in (("before", "source"), ("after", "target"))
            }
            if program_prometheus:
                report["program_same_run_observability"] = same_run_observability(
                    output, program_prometheus, report["program_service_level"], require_restore=retained_tools is not None)
            if retained_tools:
                restored = (output / "retained-restore-handoff.json").read_bytes()
                verified_restore = json.loads(restored)
                if (not all(verified_restore[key] is True for key in (
                    "same_run", "rehearsal_database_removed", "missing_restore_preserved_source_writer",
                    "independent_restore_signature_selected", "same_https_order_receipt_in_destination",
                )) or verified_restore["restored_rehearsal_rows"] != 2 or verified_restore["excluded_rehearsal_rows"] != 1):
                    raise ValueError("The retained restore has not been verified against a live handoff")
                report["program_retained_restore_handoff_sha256"] = sha256(restored).hexdigest()
            quality_results = {}
            for label, decision, correct, latency in (("pass", "pass", 1, 125), ("wrong-output", "fail", 0, 125),
                                                       ("latency", "fail", 1, 5001)):
                raw = (output / f"model-quality-{label}.json").read_bytes()
                if json.loads(raw) == {"result": decision, "summary": {"cases": 1, "correct": correct, "longest_case_ms": latency},
                                       "wrong_dispatch_refused": True, "revoked_signer_hidden": True, "authorizes_execution": False}:
                    quality_results[label] = sha256(raw).hexdigest()
            report["program_model_quality_results"] = quality_results
            expected_program_tests = 15 if retained_tools else 14
            report["passed"] = (report["passed"] and counts["tests"] == expected_program_tests and counts["skipped"] == 0
                                and len(quality_results) == 3
                                and json.loads(command_result) == {"registered_database_and_run": True, "http_status": 201,
                                    "receipts": 2, "fenced_receipts": 1, "wrong_database_denied": True,
                                    "wrong_journal_hash_denied": True, "different_fenced_intake_denied": True,
                                    "destination_write_grant_denied": True, "authorizes_execution": False}
                                and json.loads(client_mismatch) == {"verification_result": "fail", "publication_status": 201,
                                    "matches_private_report_digest": True, "run_verified": False,
                                    "authorizes_execution": False, "restored_receipts": 2}
                                and observation["report_sha256"] == report["program_client_report_sha256"]
                                and observation["workload_profile_sha256"] == profile["sha256"]
                                and 0 <= observation["maximum_first_upload_delay_ms"] <= profile["max_first_upload_delay_ms"]
                                and observation["scheduled"] == observation["first_attempt_accepted"]
                                == observation["client_confirmed"] == observation["database_reconciled"]
                                == profile["scheduled_requests"] == 2
                                and json.loads(azure_summary) == {"input": "controlled_provider_observation",
                                    "wrong_digest_denied": True, "auditor_publication_denied": True,
                                    "verified_objects": 1, "verified_bytes": 34, "authorizes_execution": False}
                                and json.loads(vault_summary) == {"input": "controlled_provider_observation",
                                    "verified_secret_versions": 1, "authorizes_execution": False,
                                    "wrong_run_denied": True, "wrong_version_denied": True,
                                    "later_hold_requires_fresh_evidence": True}
                                and json.loads(priced_receipt) == {"input": "synthetic_estimates", "live_tls_publication": True,
                                    "exact_receipt_replayed": True, "wrong_file_denied": True, "auditor_publication_denied": True,
                                    "wrong_scopes_denied": True, "post_release_proof_required": True, "authorizes_execution": False}
                                and all(service_level[label]["report_sha256"] == fingerprint
                                        and service_level[label]["requests"] == service_level[label]["within_latency"] == 10
                                        and service_level[label]["errors"] == 0
                                        for label, fingerprint in report["program_service_level"].items()))
        if args.suite == "ai-model":
            evidence = output / "local-model-dispatch.json"
            expected_tests = 2 if args.local_model_quality else 1
            report["passed"] = (report["passed"] and counts["tests"] == expected_tests and counts["skipped"] == 0
                                and evidence.is_file())
            if evidence.is_file():
                report["local_model_dispatch_sha256"] = sha256(evidence.read_bytes()).hexdigest()
                dispatch = json.loads(evidence.read_bytes())
                report["passed"] = (report["passed"] and re.fullmatch(r"[a-f0-9]{64}", dispatch.get("program_bound_receipt", "")) is not None
                                    and dispatch["customer_residency_qualified"] is False)
            if args.local_model_quality:
                assessment = output / "local-model-classification.json"
                report["local_model_quality_profile"] = args.local_model_quality
                report["passed"] = report["passed"] and assessment.is_file()
                if assessment.is_file():
                    report["local_model_classification_sha256"] = sha256(assessment.read_bytes()).hexdigest()
                    classified = json.loads(assessment.read_bytes())
                    proof = classified.get("same_run_quality_evidence") or {}
                    expected_samples, expected_groups, expected_quality = MODEL_QUALITY_PROFILES[args.local_model_quality]
                    report["passed"] = (report["passed"] and proof.get("cases") == expected_samples
                                        and proof.get("verified_group_count") == expected_groups
                                        and proof.get("verification_result") == expected_quality
                                        and proof.get("correct") == classified.get("correct")
                                        and classified.get("customer_quality_qualified") is False)
        if args.suite == "ai-upgrade":
            evidence = output / "ai-dispatch-schema-upgrade.json"
            report["passed"] = report["passed"] and evidence.is_file()
            if evidence.is_file():
                report["ai_schema_upgrade_sha256"] = sha256(evidence.read_bytes()).hexdigest()
        if args.suite == "attachment-rotation":
            expected_tests = 5 if storage_ca is None else 4
            report["passed"] = report["passed"] and counts["tests"] == expected_tests and counts["skipped"] == 0
        if args.suite == "attachment-browser":
            evidence = output / "encrypted-browser-attachment.json"
            report["passed"] = report["passed"] and counts["tests"] == 1 and counts["skipped"] == 0 and evidence.is_file()
            if evidence.is_file():
                raw = evidence.read_bytes()
                report["encrypted_attachment_browser_sha256"] = sha256(raw).hexdigest()
                report["passed"] = report["passed"] and json.loads(raw) == {
                    "initial_status": 503, "replay_status": 200, "different_file_denied_without_request": True,
                    "downloaded_bytes_match": True, "other_room_download_denied": True, "retry_after_observed": True,
                    "browser_page_errors": 0, "encrypted_objects": 2,
                    "ready_rows": 2, "ready_audit_events": 2,
                }
        if args.suite == "authority":
            receipts = {}
            for phase, persisted in (("after-storage", 1), ("before-storage", 0)):
                path = output / f"authority-connection-loss-{phase}.json"
                expected = {
                    "fault": "tls_socket_closed_before_final_http_response",
                    "downstream_put_requests": 1,
                    "sdk_error_type": "ConnectionClosedError",
                    "sdk_attempts": 1,
                    "store_http_status": 200 if persisted else None,
                    "retained_versions": persisted,
                    "postgres_decisions": persisted,
                }
                if path.is_file():
                    raw = path.read_bytes()
                    if json.dumps(json.loads(raw), sort_keys=True) == json.dumps(expected, sort_keys=True):
                        receipts[phase] = sha256(raw).hexdigest()
            outage_receipt = output / "authority-connection-loss-readback-outage.json"
            if outage_receipt.is_file():
                raw = outage_receipt.read_bytes()
                outage = json.loads(raw)
                closed = outage.pop("confirmation_connections_closed", None)
                expected = {
                    "fault": "tls_socket_closed_during_write_and_confirmation",
                    "downstream_put_requests": 1,
                    "store_http_status": 200,
                    "retained_versions_before_recovery": 2,
                    "postgres_transitions_before_recovery": 0,
                    "recovered_state": "SAFE_HOLD",
                    "recovery_epoch_delta": 1,
                    "missing_proof_denied": True,
                    "different_outcome_proof_denied": True,
                    "proof_before_hold_denied": True,
                    "fresh_signed_proof_resumed_same_step": True,
                    "old_lease_current_before_recovery": True,
                    "old_lease_denied": True,
                    "old_command_under_replacement_lease_denied": True,
                    "replacement_command_prepared": True,
                    "resumed_effect": {
                        "effect_journal_statuses": ["prepared", "in_flight", "unknown", "confirmed_applied"],
                        "postgresql_stage_applies": 1,
                        "failed_fence_rolled_back_schema": True,
                        "response_fault": "executor_acknowledgement_lost_after_sql_commit",
                        "independent_source_target_servers": True,
                        "target_schema_committed": True,
                        "target_writer_fenced": True,
                        "open_adapter_sessions": 0,
                        "source_writer_probe_succeeded": True,
                        "target_writer_login_denied": True,
                        "route_stayed_on_source": True,
                        "readbacks": 1,
                        "authority_state": "TARGET_PREPARED",
                        "authority_step_delta": 1,
                        "replay_blocked_during_uncertainty": True,
                        "recovery_lease_mutation_denied": True,
                        "historical_receipt_reused": True,
                    },
                }
                if (type(closed) is int and 1 <= closed <= 4
                        and json.dumps(outage, sort_keys=True) == json.dumps(expected, sort_keys=True)):
                    receipts["readback-outage"] = sha256(raw).hexdigest()
            report["authority_connection_loss_sha256"] = receipts
            report["passed"] = report["passed"] and counts["skipped"] == 0 and len(receipts) == 3
        if args.suite == "platform-exit":
            evidence = output / "customer-operations-after-platform-exit.json"
            report["passed"] = report["passed"] and evidence.is_file()
            if evidence.is_file():
                recorded = json.loads(evidence.read_bytes())
                report["passed"] = (report["passed"] and recorded["profiles"].get("PLATFORM_EXIT_VERIFIED") == "PASS"
                                    and recorded["profiles"].get("PROVIDER_EXIT_VERIFIED") == "UNKNOWN"
                                    and recorded.get("placement_evidence_fixture_only") is True
                                    and recorded.get("physical_residency_verified") is False
                                    and recorded.get("production_qualification_issued") is False
                                    and recorded.get("observation", {}).get("platform_rechecked") is True)
                report["platform_exit_sha256"] = sha256(evidence.read_bytes()).hexdigest()
        if args.suite == "consultation-transition":
            evidence = output / "encrypted-consultation-transition.json"
            report["passed"] = (report["passed"] and counts == {"tests": 3, "skipped": 0, "failures": 0, "errors": 0}
                                and report["target_clock_checks"]["passed"] and evidence.is_file())
            if evidence.is_file():
                transition = json.loads(evidence.read_bytes())
                report["passed"] = (report["passed"]
                                    and transition.get("destination_cold_start_with_fresh_session_and_private_files") is True)
                report["encrypted_consultation_transition_sha256"] = sha256(evidence.read_bytes()).hexdigest()
        if args.suite == "consultation-wss":
            evidence = output / "consultation-wss" / "browser.json"
            report["passed"] = (report["passed"] and counts == {"tests": 1, "skipped": 0, "failures": 0, "errors": 0}
                                and report["target_clock_checks"]["passed"] and evidence.is_file())
            if evidence.is_file():
                report["consultation_wss_sha256"] = sha256(evidence.read_bytes()).hexdigest()
            if args.encrypted_consultation:
                transition = output / "encrypted-consultation-transition.json"
                report["passed"] = report["passed"] and transition.is_file()
                if transition.is_file():
                    report["encrypted_consultation_transition_sha256"] = sha256(transition.read_bytes()).hexdigest()
        if args.suite == "alert-delivery":
            receipts = {}
            for key, label in (("database", "application"), ("attachment", "attachment")):
                evidence = output / (label + "-alert-delivery") / "qualification.json"
                if evidence.is_file():
                    raw = evidence.read_bytes()
                    recorded = json.loads(raw)
                    if (recorded.get("network_removed") is True and recorded.get("containers_removed") is True
                            and recorded.get("delivery") == [["firing", 503], ["firing", 204], ["resolved", 204]]
                            and recorded.get("receiver_restart") == {"firing_receipt_survived": True,
                                    "retry_added_receipt": False, "resolved_receipt_stored": True}):
                        receipts[key] = sha256(raw).hexdigest()
            report["alert_receipts_sha256"] = receipts
            report["passed"] = report["passed"] and set(receipts) == {"database", "attachment"}
            if sha256(args.alert_runtime.read_bytes()).hexdigest() != report["alert_runtime_sha256"]:
                report["passed"] = False
        if args.suite == "collector" and report["passed"]:
            receipts = ("sampled-metric-restart.json", "collector-credential-rotation.json",
                        "collector-persisted-health.json", "collector-ingress-credential-rotation.json",
                        "collector-ingress-registration-reload.json")
            report["collector_receipts_sha256"] = {
                name: sha256((output / name).read_bytes()).hexdigest() for name in receipts if (output / name).is_file()
            }
            report["passed"] = (counts["tests"] == 2 and counts["skipped"] == 0
                                and len(report["collector_receipts_sha256"]) == len(receipts)
                                and sha256(args.alert_runtime.read_bytes()).hexdigest() == report["alert_runtime_sha256"])
        if args.suite == "subscription":
            evidence = output / "subscription-tls.json"
            report["passed"] = report["passed"] and counts["tests"] == 1 and counts["skipped"] == 0 and evidence.is_file()
            if evidence.is_file():
                recorded = json.loads(evidence.read_bytes())
                report["passed"] = report["passed"] and all(recorded.get(key) is True for key in (
                    "publisher_tls_verified", "incorrect_server_name_denied", "source_role_writes_denied",
                    "post_snapshot_order_preserved", "replication_released", "different_subscription_left_untouched",
                    "public_only_reader_connection_denied_before_setup", "write_capable_replication_reader_denied",
                    "reader_reconnected_after_fence", "different_slot_left_untouched",
                    "different_subscription_resources_left_untouched",
                    "unexpected_subscribed_table_rejected",
                    "unexpected_replication_left_blocks_checkpoint",
                    "data_drift_after_checkpoint_blocks_independent_final_state",
                    "mismatched_sequence_definitions_left_replication_open",
                )) and recorded.get("different_publications_left_untouched") == 4
                report["passed"] = report["passed"] and all(
                    recorded.get(key) == {"source": 1, "target": 1} for key in (
                        "post_release_checkpoint_connections", "independent_final_state_connections",
                    )
                )
                report["passed"] = (report["passed"] and recorded.get("subscription_has_inline_password") is False
                                    and recorded.get("operational_qualification") is False)
                report["subscription_tls_sha256"] = sha256(evidence.read_bytes()).hexdigest()
        if args.suite == "ai-model":
            evidence = output / "local-model-dispatch.json"
            report["passed"] = report["passed"] and evidence.is_file()
            if evidence.is_file():
                recorded = json.loads(evidence.read_bytes())
                report["passed"] = (report["passed"] and recorded.get("reservation_count") == 1
                                    and recorded.get("block_before_dispatch") is True
                                    and recorded.get("duplicate_http_status") == 409)
                report["local_model_dispatch_sha256"] = sha256(evidence.read_bytes()).hexdigest()
        if args.suite == "scanned-runtime":
            evidence = output / "scanner-backed-kind-remediation.json"
            report["passed"] = report["passed"] and evidence.is_file()
            if evidence.is_file():
                recorded = json.loads(evidence.read_bytes())
                disposition = recorded.get("disposition")
                report["scanner_runtime_disposition"] = disposition
                if disposition == "incomplete_assessment_blocked":
                    valid = (recorded["before"]["counts"]["UNKNOWN"] > 0 and all(recorded.get(key) is False for key in (
                        "plan_created", "operation_queued", "candidate_executed",
                    )))
                else:
                    valid = disposition == "remediation_applied" and all(recorded.get(key) is True for key in (
                        "effective_approval_required", "vulnerable_rollback_refused",
                    ))
                report["passed"] = report["passed"] and valid and recorded.get("actual_http_bytes_verified") is True
                if args.scanner_order_workload:
                    report["passed"] = report["passed"] and recorded.get("business_receipts_verified") is True
                if args.scanner_order_harbor:
                    report["harbor_registered_candidate_applied"] = recorded.get("harbor_registered_candidate_applied") is True
                    report["same_run_harbor_runtime_pass"] = (recorded.get("same_run_harbor_runtime_pass") is True
                        and recorded.get("runtime_image_sha256") == recorded.get("runtime_manifest")
                        and re.fullmatch(r"[a-f0-9]{64}", recorded.get("runtime_snapshot_sha256", "")) is not None)
                    report["passed"] = (report["passed"] and report["harbor_registered_candidate_applied"]
                                        and report["same_run_harbor_runtime_pass"])
                report["scanner_runtime_sha256"] = sha256(evidence.read_bytes()).hexdigest()
        result = output / "durable-order-independent-arrivals.json"
        if args.suite == "intake" and result.is_file():
            from sova.domain.migration_program import write_admission_pause_bound_ms
            from sova.qualification.order_intake import MAX_STATUS_IDS

            raw = result.read_bytes()
            proof = json.loads(raw)
            count, interval = INTAKE_LOAD_PROFILES[args.profile]
            expected_affinity = ({"server": server_cpus,
                                  "clients": [[client_cpus[shard % reserved]] for shard in range(intake_clients)]}
                                 if client_cpus else None)
            if args.offload_intake_journal and expected_affinity is not None:
                expected_affinity["journal_workers"] = (
                    expected_affinity["clients"] if args.pin_intake_journal_to_client
                    else [server_cpus if journal_cpu is None else [journal_cpu]] * intake_clients
                )
            report["business_report_sha256"] = sha256(raw).hexdigest()
            pause_events = proof["write_admission_pause_events"]
            dispatch = datetime.fromisoformat(pause_events["pause_dispatched_at"])
            confirmation = datetime.fromisoformat(pause_events["route_confirmed_at"])
            pause_upper_bound_ms = write_admission_pause_bound_ms((dispatch, confirmation))
            report["offered_schedule_met"] = proof["offered_schedule_met"] is True
            report["writer_connection_limit"] = proof["writer_connection_limit"]
            report["writer_keepalive_seconds"] = proof["writer_keepalive_seconds"]
            report["gateway_keepalive_seconds"] = proof["gateway_keepalive_seconds"]
            report["write_admission_pause_upper_bound_ms"] = pause_upper_bound_ms
            opened, leases = (proof.get(name) for name in (
                "handoff_admin_connections_opened", "handoff_admin_connection_leases",
            ))
            report["handoff_admin_connections"] = {"opened": opened, "leased": leases}
            report["handoff_admin_pool_reuse_observed"] = (
                proof.get("handoff_admin_pool") is True
                and type(opened) is int and type(leases) is int and 2 <= opened < leases
            )
            report["passed"] = report["passed"] and report["handoff_admin_pool_reuse_observed"]
            requests = proof["status_http_requests"]
            requested_ids = proof["status_http_requested_ids"]
            multi_order_requests = proof["status_http_multi_order_requests"]
            report["intake_status_batch_counts_reconciled"] = (
                0 <= multi_order_requests <= requests
                and multi_order_requests <= requested_ids - requests <= (MAX_STATUS_IDS - 1) * multi_order_requests
                and (args.batch_intake_status or multi_order_requests == 0)
            )
            report["passed"] = report["passed"] and report["intake_status_batch_counts_reconciled"]
            if args.intake_cloud_pair:
                report["passed"] = report["passed"] and proof.get("cloud_databases") == report["intake_cloud_databases"]
            if args.capture_intake_client_evidence:
                from qualification_intake_client import readback_first_uploads
                from sova.qualification.requests import WAL_PAGE_SIZES, reconcile, wal_checkpoint_pages

                raw_client = (output / "intake-client-evidence.json").read_bytes()
                client_evidence = json.loads(raw_client)
                replay = reconcile(client_evidence["journal"], client_evidence["database_readback"])
                workload = client_evidence["workload"]
                interval_ns = round(interval * 1_000_000_000)
                workload_sha = sha256(json.dumps(workload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                expected_execution = {"client_processes": intake_clients, "prewarm_writers": args.prewarm_intake_writers,
                                      "batch_status": args.batch_intake_status,
                                      "status_start_delay_ms": args.intake_status_start_delay_ms,
                                      "split_status_pool": args.split_status_pool,
                                      "independent_gateway": args.independent_intake_gateway,
                                      "native_cpu_affinity": expected_affinity}
                if args.single_intake_writer_connection or args.prewarm_intake_writer_pool or args.intake_writer_slots is not None:
                    expected_execution["writer_connection_limit"] = writer_connection_limit
                if args.intake_writer_slots is not None:
                    expected_execution["writer_slots"] = args.intake_writer_slots
                expected_execution.update(intake_edge)
                if args.intake_offer_dispatch:
                    expected_execution.update(offer_dispatch=args.intake_offer_dispatch,
                                              client_python_version=platform.python_version())
                if args.prewarm_intake_writer_pool:
                    expected_execution["prewarm_writer_pool"] = True
                if args.intake_writer_keepalive_seconds is not None:
                    expected_execution["writer_keepalive_seconds"] = writer_keepalive
                    expected_execution["gateway_keepalive_seconds"] = gateway_keepalive
                if args.intake_status_batch_wait_ms is not None:
                    expected_execution["status_batch_wait_ms"] = args.intake_status_batch_wait_ms
                if args.offload_intake_journal:
                    expected_execution["offload_journal"] = True
                if args.measure_intake_journal_worker:
                    expected_execution["measure_journal_worker"] = True
                if args.defer_intake_wal_checkpoint:
                    expected_execution["defer_wal_checkpoint"] = True
                report["intake_execution_reconciled"] = (
                    workload.get("execution") == expected_execution
                    and proof["client_processes"] == intake_clients
                    and proof["writer_connection_limit"] == writer_connection_limit
                    and proof["writer_keepalive_seconds"] == writer_keepalive
                    and proof["writer_edge_protocol"] == args.intake_edge_protocol
                    and proof.get("offer_dispatch") == args.intake_offer_dispatch
                    and (not args.intake_offer_dispatch or proof.get("client_python_version") == platform.python_version())
                    and proof["gateway_keepalive_seconds"] == (gateway_keepalive if args.independent_intake_gateway else None)
                    and proof["writer_health_reads_before_offers"] == writer_probes
                    and (args.intake_writer_slots is None or (
                        proof["client_stage_latency"]["writer_slot_wait"]["samples"] == count
                        and proof["client_stage_latency"]["writer_slot_to_transport"]["samples"] == count
                    ))
                    and (not args.measure_intake_journal_worker or all(
                        proof["client_stage_latency"][stage]["samples"] == count
                        for stage in ("initial_journal_runnable_wait", "initial_journal_worker_gc",
                                      "journal_worker_after_commit", "journal_worker_to_loop", "journal_loop_to_task")
                    ))
                    and proof["batch_status"] is args.batch_intake_status
                    and proof["status_batch_wait_ms"] == report["intake_status_batch_wait_ms"]
                    and proof["status_start_delay_ms"] == args.intake_status_start_delay_ms
                    and proof["separate_status_pool"] is args.split_status_pool
                    and proof["independent_intake_gateway"] is args.independent_intake_gateway
                    and proof["native_linux_cpu_affinity"] == expected_affinity
                )
                report["intake_workload_reconciled"] = (
                    workload["profile"] == args.profile and workload["requests"] == count
                    and workload["interval_ns"] == interval_ns
                    and report["intake_execution_reconciled"]
                    and workload.get("journal_wal_page_bytes") == args.intake_journal_page_bytes
                    and workload_sha == client_evidence["journal"]["scope"]["profile_digest"]
                    == proof["client_evidence"]["profile_sha256"]
                )
                transmission = readback_first_uploads(client_evidence["journal"], count=count, interval_ns=interval_ns)
                report["first_upload_readback"] = transmission
                report["first_upload_measurement_reconciled"] = (
                    proof["first_attempt_uploads_observed"] == count
                    and proof["first_attempt_uploads_within_interval"] == transmission["within_interval"]
                    and proof["maximum_first_upload_delay_ms"] == transmission["maximum_delay_ns"] / 1_000_000
                    and (not report["offered_schedule_met"] or transmission["within_interval"] == count)
                )
                client_sha = sha256(raw_client).hexdigest()
                report["client_evidence_sha256"] = client_sha
                report["intake_client_journal_mode"] = "exclusive-wal" if args.exclusive_intake_journal_wal else "rollback"
                expected_sqlite_mode = "wal" if args.exclusive_intake_journal_wal else "delete"
                wal_states = proof["client_wal_states"]
                report["intake_wal_checkpoint_readback"] = wal_states
                wal_state_matches = len(wal_states) == (intake_clients if args.exclusive_intake_journal_wal else 0)
                for state in wal_states:
                    if (type(state) is not dict or set(state) != {"page_bytes", "checkpoint_pages", "synchronous", "wal_bytes"}
                            or any(type(value) is not int for value in state.values())):
                        wal_state_matches = False
                        continue
                    page = state["page_bytes"]
                    pages = state["checkpoint_pages"]
                    size = state["wal_bytes"]
                    if (page not in WAL_PAGE_SIZES or pages <= 0 or state["synchronous"] != 2
                            or (args.intake_journal_page_bytes is not None and page != args.intake_journal_page_bytes)):
                        wal_state_matches = False
                        continue
                    frame_bytes = page + 24
                    wal_state_matches &= size >= 32 + frame_bytes and (size - 32) % frame_bytes == 0
                    if args.defer_intake_wal_checkpoint:
                        wal_state_matches &= pages == wal_checkpoint_pages(page) and size < 32 + pages * frame_bytes
                report["passed"] = (
                    report["passed"]
                    and proof["client_journal_modes"] == [expected_sqlite_mode] * intake_clients
                    and wal_state_matches
                    and client_evidence["workload"].get("journal_mode", "rollback") == report["intake_client_journal_mode"]
                    and client_sha == proof["client_evidence"]["sha256"]
                    and replay == client_evidence["receipt_reconciliation"]
                    and replay["data_integrity"] == "SATISFIED"
                    and replay["counts"]["confirmed_requests"] == count
                    and report["intake_workload_reconciled"]
                    and report["first_upload_measurement_reconciled"]
                    and client_evidence["write_admission_pause_events"] == pause_events
                    and client_evidence["plan_sha256"] == proof["client_evidence"]["plan_sha256"]
                )
            if args.intake_program_gate:
                from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
                from sova.adapters.postgres_evidence_observations import observation_text
                from sova.adapters.signed_evidence_codec import decode_envelope
                from sova.qualification.client_completion import matches_offer_schedule

                report["postgres_final_changes_phases"] = proof["postgres_final_changes_phases"]
                report["control_operation_timings"] = proof["control_operation_timings"]
                receipt = (output / "intake-program-signed-receipt.json").read_bytes()
                private_report = (output / "intake-program-client-report.json").read_bytes()
                signed = json.loads(receipt)
                raw_program = json.loads(private_report)
                artifact = signed["signed_submission"]["artifact"]
                envelope = decode_envelope(signed["signed_submission"]["envelope"])
                public_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(signed["signer_public_key_hex"]))
                public_key.verify(bytes.fromhex(envelope.signature_hex), envelope.signing_bytes)
                report["intake_program_receipt_sha256"] = sha256(receipt).hexdigest()
                report["intake_program_client_report_sha256"] = sha256(private_report).hexdigest()
                report["intake_program_published_decision"] = signed["published_decision"]
                report["intake_program_registered_readers"] = signed["registered_reader_commands"] is True
                observation = artifact["observation"]
                maximum_delay_us = (transmission["maximum_delay_ns"] + 999) // 1000
                signed_timing_matches = (
                    raw_program["maximum_first_upload_delay_us"] == maximum_delay_us
                    and raw_program["verified_offer_slots"] == count
                    and matches_offer_schedule(client_evidence["journal"]["offers"], count,
                                               interval_us=interval_ns // 1000, clients=intake_clients)
                )
                if envelope.evidence.result.value == "pass":
                    signed_timing_matches = (signed_timing_matches and transmission["within_interval"] == count
                                             and observation.get("verified_offer_slots") == count
                                             and observation.get("maximum_first_upload_delay_us") == maximum_delay_us)
                if "first_upload_overage" in observation:
                    overage = observation["first_upload_overage"]
                    signed_timing_matches = (signed_timing_matches and overage.get("maximum_delay_us") == maximum_delay_us
                                             and overage.get("completed_requests") == count
                                             and overage.get("verified_offer_slots") == count
                                             and overage.get("late_requests") == count - transmission["within_interval"])
                report["intake_program_first_upload_timing_bound"] = signed_timing_matches
                report["intake_program_off_schedule_journal_refused"] = signed["off_schedule_journal_refused"] is True
                timeline = raw_program["write_timeline"]
                report["intake_program_write_timeline_state"] = timeline["state"]
                if timeline["state"] == "observed":
                    report["intake_program_write_steps_ms"] = {
                        step["action"]: step["dispatch_to_confirmation_ms"] for step in timeline["steps"]
                    }
                report["intake_program_evidence_bound"] = (
                    signed["status"] == proof["program_run_verification"]
                    and signed["plan_sha256"] == raw_program["plan_sha256"] == client_evidence["plan_sha256"]
                    and signed["run"] == artifact["run"] == raw_program["reference"]["run"]
                    and signed["program_sha256"] == artifact["program_sha256"] == raw_program["reference"]["program_sha256"]
                    and envelope.evidence.artifact_digest == sha256(observation_text(artifact).encode()).hexdigest()
                    and signed["published_http_status"] == 201 and signed["publication_transport"] == "verified-tls"
                    and signed["different_run_rejected"] is True
                    and report["intake_program_registered_readers"]
                    and report["intake_program_off_schedule_journal_refused"]
                    and signed["summary"] == artifact["observation"]
                    and signed["summary"]["report_sha256"] == report["intake_program_client_report_sha256"]
                    and signed["published_decision"] == envelope.evidence.result.value
                    and signed_timing_matches
                    and report["intake_workload_reconciled"]
                    and raw_program["required_workload_profile"] == {
                        "sha256": workload_sha, "scheduled_requests": count, "max_first_upload_delay_us": interval_ns // 1000,
                        "offer_schedule": {"interval_us": interval_ns // 1000, "client_processes": intake_clients},
                    }
                    and raw_program["journal"] == client_evidence["journal"]
                    and raw_program["database_readback"] == client_evidence["database_readback"]
                )
                report["intake_program_run_verified"] = (
                    report["intake_program_evidence_bound"]
                    and signed["published_decision"] == "pass"
                    and signed["status"] == "verified"
                    and len(set(signed["phase_receipts"].values())) == 2
                    and signed["summary"]["database_reconciled"] == count
                )
                report["passed"] = report["passed"] and report["intake_program_run_verified"]
            if linux_intake_owner:
                bounds = proof["linux_client_clock_boundaries"]
                report["linux_client_runtime_verified"] = (
                    proof["client_runtime"] == "linux-containers"
                    and proof["linux_client_image"] == args.intake_linux_client_image
                    and 1 <= bounds["linux_clock_domains"] <= intake_clients
                    and 0 <= bounds["maximum_offset_uncertainty_ms"] <= 30
                    and 0 <= bounds["minimum_possible_offset_drift_ms"] <= 10)
                report["linux_client_clock_boundaries"] = bounds
                report["passed"] = report["passed"] and report["linux_client_runtime_verified"]
            if client_cpus:
                affinity = proof["native_linux_cpu_affinity"]
                report["native_linux_cpu_affinity"] = affinity
                report["passed"] = report["passed"] and affinity == expected_affinity
            report["met_example_budgets"] = bool(
                report["passed"]
                and set(stopped) == expected_local
                and proof["client_processes"] == intake_clients
                and proof["writer_connection_limit"] == writer_connection_limit
                and proof["writer_health_reads_before_offers"] == writer_probes
                and proof["independent_intake_gateway"] is args.independent_intake_gateway
                and proof["intake_gateway_cleaned_up"] is args.independent_intake_gateway
                and proof.get("batch_status", False) is args.batch_intake_status
                and proof["status_batch_wait_ms"] == report["intake_status_batch_wait_ms"]
                and proof.get("status_start_delay_ms") == args.intake_status_start_delay_ms
                and report["offered_schedule_met"]
                and proof["first_attempt_accepted"] == proof["confirmed"] == count
                and proof["matching_receipt_ids"]
                and proof["matching_committed_amounts"]
                and proof["accepted_while_old_writer_fenced"]
                and pause_upper_bound_ms == proof["write_admission_pause_upper_bound_ms"]
                    <= proof["example_contract"]["write_pause_budget_ms"]
                and proof["example_contract"]["all_client_completions_within_budget"]
            )
    except BaseException as error:
        # A successful pytest exit is insufficient when required proof is
        # missing, malformed, or could not be checked by the supervisor.
        report["passed"] = False
        if args.suite == "intake":
            report["met_example_budgets"] = False
        report["supervisor_failure_type"] = type(error).__name__
        raise
    finally:
        for side, (provider, destination) in clouds.items():
            cleanup_key = f"{provider}_cleanup_verified"
            receipt = cloud_receipts.get(side)
            if receipt is None and (receipt_file := destination / "result.json").is_file():
                from sova.adapters.kubernetes.https import private_text

                try:
                    early = json.loads(private_text(receipt_file, limit=65536))
                    if type(early) is dict and early.get("scope") == f"{provider}-native-linux-vm":
                        receipt = early
                except (OSError, ValueError):
                    pass
            if receipt is not None:
                report["cloud_resources_created"] |= receipt.get("provisioning_started") is True
                report[cleanup_key] = receipt.get(cleanup_key) is True
                report[f"{provider}_access_key_absent"] = receipt.get("local_access_key_absent") is True
            else:
                report[cleanup_key] = False
        if identity_owner:
            try:
                report["orphaned_identity_removed"] = remove_owned_workspace_identity(identity_owner)
            except (RuntimeError, ValueError, KeyError, subprocess.CalledProcessError):
                report["identity_cleanup_failed"] = True
                report["passed"] = False
        if linux_intake_owner:
            from qualification_linux_intake import remove_owned_intake_load

            try:
                report["orphaned_intake_clients_removed"] = remove_owned_intake_load(linux_intake_owner)
                report["linux_client_cleanup_verified"] = True
            except (RuntimeError, subprocess.SubprocessError):
                report["linux_client_cleanup_verified"] = False
                report["passed"] = False
        changes = changed_sources(repo, report["sources_sha256"], report["source_links_sha256"])
        report["source_changes_detected"] = changes
        if changes or report["source_checkout_mismatches"]:
            report["met_example_budgets"] = False
            report["passed"] = False
        if storage_ca is not None:
            try:
                with storage_ca.open("rb") as trust:
                    trust_unchanged = file_digest(trust, "sha256").hexdigest() == report["s3_trust_sha256"]
            except OSError:
                trust_unchanged = False
            report["s3_trust_unchanged"] = trust_unchanged
            report["passed"] = report["passed"] and trust_unchanged
        if args.suite == "intake":
            report["runtime_checks_passed"] = report.get("passed") is True
            report["met_example_budgets"] = report["runtime_checks_passed"] and report.get("met_example_budgets") is True
            report["passed"] = report["met_example_budgets"]
            if (held := output / "intake-cutover-held.json").is_file():
                report["intake_hold_observation_sha256"] = sha256(held.read_bytes()).hexdigest()
                report["passed"] = False
        (output / "run.json").write_text(json.dumps(report, indent=2) + "\n")
    return 0 if report.get("passed") else 1


if __name__ == "__main__":
    os.chdir(repo)
    raise SystemExit(main())
