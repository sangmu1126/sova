"""TLS and business verification shared by private managed PostgreSQL trials."""

from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import psycopg

from adapter_conformance import HandoffAdapterConformance, SEQUENCES
from handoff_drive import local_budgets, run_handoff
from managed_postgres import managed_business
from postgres_business import TABLES
from postgres_fixtures import registered_runtime_database
from postgres_world import PostgresWorld
from qualification_native_postgres import start
from sova.adapters.postgres_handoff_probes import PostgresHandoffProbes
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


def observe_control_gate(remote, local, control, result):
    """Verify that a plan without placement evidence keeps its original writer."""
    world = managed_business(local, remote, uuid4().hex)
    try:
        runtime = registered_runtime_database(control)
        run = run_handoff(runtime, datetime.now(UTC) - timedelta(seconds=1), world, adjust=local_budgets)
        result["handoff_state"] = str(run["record"].state)
        failed = {obligation: observation for obligation, observation in run["observed"].get("failed", ())}
        result["handoff_obligations_withheld"] = sorted(failed)
        result["source_route_and_writes_preserved"] = (
            run["route"].get() == world["names"]["src"] and PostgresWorld(world).can_write("source", "app"))
        if (run["record"].state != HandoffState.SAFE_HOLD
                or set(failed) != {"residency.audit", "residency.backups", "residency.business_data"}
                or any(observation.get("reason") != "category_observer_unavailable" for observation in failed.values())
                or not result["source_route_and_writes_preserved"]):
            raise RuntimeError("The managed control-plane run did not stop at the expected placement boundary")
    finally:
        world["release"]()


def handoff_adapter_to_local(remote, local, result):
    """Exercise live SQL effects on a different pair of disposable test databases."""
    world = managed_business(local, remote, uuid4().hex)
    try:
        HandoffAdapterConformance().test_forward_handoff_holds_every_property(PostgresWorld(world), "offline-copy")
        result["adapter_effects_applied_and_independently_read"] = list(SEQUENCES["offline-copy"])
        result["route_type"] = "in-process-conformance-route"
        probes = PostgresHandoffProbes(
            connect_as=world["connect_as"], admin_connect=world["connect"], source_db=world["names"]["src"],
            target_db=world["names"]["tgt"], app_role=world["app"], tables=TABLES,
            probe_insert="INSERT INTO orders VALUES (-1, 'managed-trial-probe', 'managed-trial-probe', 0)",
            writer_roles=(world["app"], world["batch"]),
        )
        result["all_table_fingerprints_match"] = all(probes.content_equal(table)[0] for table, _ in TABLES)
        result["source_writes_denied"] = probes.write_denied("source")[0]
        result["single_writer"] = probes.single_writer()[0]
        result["source_and_target_tls_verified"] = all(probes.transport_encrypted(side)[0] for side in ("source", "target"))
        with world["connect_as"](world["names"]["tgt"], world["app"]) as conn:
            conn.execute("INSERT INTO orders VALUES (99,'private-trial-customer','new-order',990)")
            conn.execute("INSERT INTO work_items VALUES (99,99,'done')")
            conn.execute("INSERT INTO idempotency_results VALUES ('private-trial-customer','new-order','confirmed')")
        with world["connect"](world["names"]["tgt"]) as observer:
            result["destination_accepts_new_orders"] = observer.execute("""SELECT count(*) FROM orders o
                JOIN work_items w ON w.order_id=o.id JOIN idempotency_results r USING (customer,idempotency_key)
                WHERE o.id=99 AND o.amount=990 AND w.state='done' AND r.result='confirmed'""").fetchone() == (1,)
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
        result["operational_qualification"] = False
        observe_control_gate(remote, local, control, result)
        handoff_adapter_to_local(remote, local, result)
    result["native_database_removed"] = not Path(temp).exists() and all(stopped.values())
