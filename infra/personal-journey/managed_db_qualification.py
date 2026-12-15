"""TLS and business verification shared by private managed PostgreSQL trials."""

from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import psycopg

from handoff_drive import local_budgets, run_handoff
from managed_postgres import managed_business
from postgres_business import TABLES
from postgres_fixtures import registered_runtime_database
from qualification_native_postgres import start
from sova.domain.handoff_authority import HandoffState


def verify_database_tls(dsn):
    def check():
        with psycopg.connect(dsn) as conn:
            if conn.execute("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()").fetchone() != (True,):
                raise RuntimeError("PostgreSQL did not confirm the registered TLS session")

    check()
    for options in ({"sslmode": "disable"}, {"host": "wrong-managed-database.invalid"}):
        try:
            with psycopg.connect(dsn, **options):
                raise RuntimeError("Managed database allowed a connection without its registered TLS identity")
        except psycopg.OperationalError:
            continue
    check()


def handoff_to_local(remote, local, control, result):
    """Use the existing migration adapter and compare independently through both DBs."""
    world = managed_business(local, remote, uuid4().hex)
    try:
        runtime = registered_runtime_database(control)
        run = run_handoff(runtime, datetime.now(UTC) - timedelta(seconds=1), world, adjust=local_budgets)
        result["handoff_state"] = str(run["record"].state)
        if run["record"].state != HandoffState.HANDOFF_COMPLETE:
            result["handoff_failure"] = {
                "reason": run["record"].reason, "held_from": run["record"].held_from,
                "failed_obligations": [obligation for obligation, _ in run["observed"].get("failed", ())],
                "observed_steps": sorted(key for key in run["observed"] if key not in {"failed", "uncertain"}),
            }
            raise RuntimeError(f"Managed PostgreSQL handoff stopped in {run['record'].state}: {run['record'].reason}")
        probes = run["probes"]
        result["all_table_fingerprints_match"] = all(probes.content_equal(table)[0] for table, _ in TABLES)
        result["source_writes_denied"] = probes.write_denied("source")[0]
        result["single_writer"] = probes.single_writer()[0]
        result["source_and_target_tls_verified"] = all(probes.transport_encrypted(side)[0] for side in ("source", "target"))
        with world["connect_as"](world["names"]["tgt"], world["app"]) as conn:
            result["destination_accepts_new_orders"] = conn.execute(
                "INSERT INTO orders VALUES (99,'private-trial-customer','new-order',990) RETURNING id").fetchone()[0] == 99
        result["handoff_passed"] = all(result[key] for key in ("all_table_fingerprints_match", "source_writes_denied",
            "single_writer", "source_and_target_tls_verified", "destination_accepts_new_orders"))
    finally:
        world["release"]()


def qualify_local_destination(remote, postgres_bin, output, result):
    verify_database_tls(remote)
    result["tls_negative_controls_denied"] = True
    stopped, transport = {}, {}
    with TemporaryDirectory(dir="/tmp", prefix="sova-db-") as temp, ExitStack() as stack:
        options = {"pg": postgres_bin, "output": output, "env": os.environ.copy(),
                   "stopped": stopped, "transport_denials": transport}
        control = start(Path(temp), "control", stack, **options)
        local = start(Path(temp), "target", stack, **options)
        handoff_to_local(remote, local, control, result)
    result["native_database_removed"] = not Path(temp).exists() and all(stopped.values())
