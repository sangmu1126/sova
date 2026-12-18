"""Verify the mounted PostgreSQL subscription connection on three owned servers."""

from collections import Counter
import json
import os
from pathlib import Path
from threading import Barrier
from time import perf_counter_ns

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg import sql
import pytest

from adapter_conformance import apply, readback
from postgres_business import Route
from qualification_runtime import private_file
from test_order_intake import independent_business

from sova.domain.contracts import ContractError, EffectStatus
from sova.qualification.order_schema import PROBE_INSERT, SCHEMA, TABLES
from sova.service.catalog import catalog_from


pytestmark = [pytest.mark.postgres, pytest.mark.postgres_tls]


def test_registered_subscription_uses_tls_and_a_separate_source_role(postgres_database, tmp_path, monkeypatch):
    world = independent_business(postgres_database[0])
    names, app, batch = world["names"], world["app"], world["batch"]
    source = names["src"]
    target = names["tgt"]
    reader = world["replication_role"]
    expected_tls = conninfo_to_dict(world["replication_conninfo"](source))
    assert expected_tls["user"] == reader
    assert "password" not in expected_tls
    credentials = {}
    for db, dsn in world["admin_dsns"].items():
        credentials[db] = {"dsn_file": str(private_file(tmp_path / f"{db}.dsn", dsn))}
    password_paths = {
        role: str(private_file(tmp_path / role, password)) for role, password in world["role_passwords"].items()
    }
    configured = {
        "tenant_id": "subscription-fixture", "application_id": "orders",
        "adapter_id": "postgres-logical-replication", "mode": "logical_replication",
        "databases": credentials, "source_db": source, "target_db": target,
        "scratch_db": names["scratch"], "other_db": names["other"], "app_role": app,
        "writer_roles": [app, batch], "role_password_files": password_paths,
        "tables": [list(table) for table in TABLES], "probe_insert": PROBE_INSERT,
        "schema_sql_file": str(private_file(tmp_path / "schema.sql", SCHEMA)),
        "source_conninfo_file": str(private_file(tmp_path / "subscription.dsn", make_conninfo(**expected_tls))),
        "route": {"kind": "kubernetes_service"},
    }
    with pytest.raises(psycopg.OperationalError):
        with psycopg.connect(make_conninfo(**(expected_tls | {"host": "incorrect-source.invalid"}))):
            pytest.fail("The wrong TLS hostname reached the publisher")

    catalog, close = catalog_from(
        {"version": 1, "applications": [configured]}, route_for=lambda _: Route(source),
    )
    execution = catalog.build("subscription-fixture", "orders", configured["adapter_id"], None)
    adapter = execution.adapter
    try:
        apply(adapter, "stage_target")
        publication = sql.Identifier(adapter.name)
        database, replication_role = sql.Identifier(source), sql.Identifier(reader)
        with world["connect"](source) as conn:
            conn.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM {}").format(database, replication_role))
        try:
            with pytest.raises(ContractError, match="Replication reader requires explicit CONNECT"):
                apply(adapter, "start_sync")
            with world["connect"](source) as conn:
                assert conn.execute("SELECT 1 FROM pg_publication WHERE pubname=%s", (adapter.name,)).fetchone() is None
        finally:
            with world["connect"](source) as conn:
                conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, replication_role))
        with world["connect"](source) as conn:
            conn.execute(sql.SQL("GRANT INSERT ON orders TO {}").format(replication_role))
        try:
            with pytest.raises(ContractError, match="Replication reader must be read-only"):
                apply(adapter, "start_sync")
        finally:
            with world["connect"](source) as conn:
                conn.execute(sql.SQL("REVOKE INSERT ON orders FROM {}").format(replication_role))
        with psycopg.connect(world["admin_dsns"][source], dbname="postgres", autocommit=True) as collision:
            collision.execute("SELECT pg_create_logical_replication_slot(%s,'pgoutput',true)", (adapter.name,))
            try:
                with pytest.raises(ContractError, match="slot differs from the registered PostgreSQL source"):
                    apply(adapter, "start_sync")
                with pytest.raises(ContractError, match="slot differs from the registered PostgreSQL source"):
                    adapter.release_replication()
                assert collision.execute(
                    "SELECT database,temporary FROM pg_replication_slots WHERE slot_name=%s", (adapter.name,),
                ).fetchone() == ("postgres", True)
                with world["connect"](source) as conn:
                    assert conn.execute("SELECT 1 FROM pg_publication WHERE pubname=%s", (adapter.name,)).fetchone() is None
            finally:
                collision.execute("SELECT pg_drop_replication_slot(%s)", (adapter.name,))
        subscription = sql.Identifier(adapter.name)
        with world["connect"](target) as conn:
            conn.execute(sql.SQL(
                "CREATE SUBSCRIPTION {} CONNECTION {} PUBLICATION different_publication "
                "WITH (connect=false, slot_name='different_slot')"
            ).format(subscription, sql.Literal(adapter.source_conninfo)))
        try:
            with pytest.raises(ContractError, match="subscription does not name the registered publication and slot"):
                apply(adapter, "start_sync")
            with pytest.raises(ContractError, match="subscription does not name the registered publication and slot"):
                adapter.release_replication()
            with world["connect"](target) as conn:
                assert conn.execute(
                    "SELECT subslotname FROM pg_subscription WHERE subname=%s", (adapter.name,),
                ).fetchone() == ("different_slot",)
        finally:
            with world["connect"](target) as conn:
                conn.execute(sql.SQL("ALTER SUBSCRIPTION {} SET (slot_name=NONE)").format(subscription))
                conn.execute(sql.SQL("DROP SUBSCRIPTION {}").format(subscription))
        for definition in (
            "FOR TABLE orders, work_items, idempotency_results, other_scope.other_orders",
            "FOR TABLE orders, work_items, idempotency_results WITH (publish = 'insert')",
            "FOR TABLE orders WHERE (id > 100), work_items, idempotency_results",
            "FOR TABLE orders (id), work_items, idempotency_results",
        ):
            with world["connect"](source) as conn:
                conn.execute("CREATE SCHEMA IF NOT EXISTS other_scope")
                conn.execute("CREATE TABLE IF NOT EXISTS other_scope.other_orders (id int PRIMARY KEY)")
                conn.execute(sql.SQL("CREATE PUBLICATION {} ").format(publication) + sql.SQL(definition))
            try:
                with pytest.raises(ContractError, match="publication differs from the registered PostgreSQL tables"):
                    apply(adapter, "start_sync")
                with pytest.raises(ContractError, match="publication differs from the registered PostgreSQL tables"):
                    adapter.release_replication()
                with world["connect"](source) as conn:
                    assert conn.execute("SELECT 1 FROM pg_publication WHERE pubname=%s", (adapter.name,)).fetchone() == (1,)
                    assert conn.execute(
                        "SELECT 1 FROM pg_replication_slots WHERE slot_name=%s", (adapter.name,),
                    ).fetchone() is None
                with world["connect"](target) as conn:
                    assert conn.execute(
                        "SELECT 1 FROM pg_subscription WHERE subname=%s", (adapter.name,),
                    ).fetchone() is None
            finally:
                with world["connect"](source) as conn:
                    conn.execute(sql.SQL("DROP PUBLICATION {}").format(publication))
        apply(adapter, "start_sync")
        with world["connect"](source) as conn:
            (tls, protocol), = conn.execute(
                "SELECT ssl, version FROM pg_stat_replication JOIN pg_stat_ssl USING(pid) WHERE usename=%s",
                (reader,),
            ).fetchall()
            assert tls is True and protocol in ("TLSv1.2", "TLSv1.3")
            assert conn.execute(
                "SELECT rolsuper, rolreplication, has_table_privilege(rolname, 'orders', 'INSERT') "
                "FROM pg_roles WHERE rolname=%s", (reader,),
            ).fetchone() == (False, True, False)
        # A bad publisher registration must leave the valid subscriber and slot
        # in place, even when the two catalog checks finish concurrently.
        original_source_read = adapter._read_source_replication_state
        original_target_read = adapter._read_subscription
        checks_started = Barrier(2, timeout=5)

        def read_source(conn):
            checks_started.wait()
            return original_source_read(conn)

        def read_target(conn):
            subscription = original_target_read(conn)
            checks_started.wait()
            return subscription

        with world["connect"](source) as conn:
            conn.execute(sql.SQL("ALTER PUBLICATION {} SET (publish = 'insert')").format(publication))
        try:
            with monkeypatch.context() as concurrent_checks:
                concurrent_checks.setattr(adapter, "_read_source_replication_state", read_source)
                concurrent_checks.setattr(adapter, "_read_subscription", read_target)
                with pytest.raises(ContractError, match="publication differs from the registered PostgreSQL tables"):
                    adapter.release_replication()
            assert adapter._subscription()["enabled"] is True
            assert adapter._slot() is not None
        finally:
            with world["connect"](source) as conn:
                conn.execute(sql.SQL("ALTER PUBLICATION {} SET (publish = 'insert, update, delete, truncate')")
                             .format(publication))
        with world["connect"](target) as conn:
            (stored,) = conn.execute(
                "SELECT subconninfo FROM pg_subscription WHERE subname=%s", (adapter.name,),
            ).fetchone()
            assert conninfo_to_dict(stored) == conninfo_to_dict(adapter.source_conninfo)
            assert "password" not in conninfo_to_dict(stored)
        different = make_conninfo(stored, application_name="another-registered-consumer")
        with world["connect"](target) as conn:
            conn.execute(sql.SQL("ALTER SUBSCRIPTION {} DISABLE").format(subscription))
            conn.execute(sql.SQL("ALTER SUBSCRIPTION {} CONNECTION {}").format(subscription, sql.Literal(different)))
        try:
            with pytest.raises(ContractError, match="differs from the registered PostgreSQL source"):
                apply(adapter, "start_sync")
            with pytest.raises(ContractError, match="differs from the registered PostgreSQL source"):
                adapter.release_replication()
            with pytest.raises(ContractError, match="differs from the registered PostgreSQL source"):
                readback(adapter, "apply_final_changes")
            with world["connect"](target) as conn:
                assert conn.execute(
                    "SELECT subenabled FROM pg_subscription WHERE subname=%s", (adapter.name,),
                ).fetchone() == (False,)
            with world["connect"](source) as conn:
                assert conn.execute(
                    "SELECT count(*) FROM pg_replication_slots WHERE slot_name=%s", (adapter.name,),
                ).fetchone() == (1,)
        finally:
            with world["connect"](target) as conn:
                conn.execute(sql.SQL("ALTER SUBSCRIPTION {} CONNECTION {}").format(subscription, sql.Literal(stored)))
                conn.execute(sql.SQL("ALTER SUBSCRIPTION {} ENABLE").format(subscription))
        for db in (source, target):
            with world["connect"](db) as conn:
                conn.execute("CREATE SCHEMA IF NOT EXISTS other_scope")
                conn.execute("CREATE TABLE IF NOT EXISTS other_scope.other_orders (id int PRIMARY KEY)")
        with world["connect"](source) as conn:
            conn.execute(sql.SQL("ALTER PUBLICATION {} ADD TABLE other_scope.other_orders").format(publication))
        refresh = sql.SQL("ALTER SUBSCRIPTION {} REFRESH PUBLICATION WITH (copy_data=false)").format(subscription)
        with psycopg.connect(world["admin_dsns"][target], dbname=target, autocommit=True) as conn:
            try:
                conn.execute(refresh)
            finally:
                with world["connect"](source) as origin:
                    origin.execute(sql.SQL("ALTER PUBLICATION {} DROP TABLE other_scope.other_orders").format(publication))
            try:
                with pytest.raises(ContractError, match="tables outside the registered PostgreSQL scope"):
                    adapter.replication_released()
                with pytest.raises(ContractError, match="tables outside the registered PostgreSQL scope"):
                    adapter.release_replication()
                with pytest.raises(ContractError, match="tables outside the registered PostgreSQL scope"):
                    readback(adapter, "apply_final_changes")
            finally:
                conn.execute(refresh)
        with world["connect_as"](source, app) as conn:
            conn.execute("INSERT INTO orders VALUES (771,'late','after-copy',19.70)")
            conn.execute("INSERT INTO work_items VALUES (771,771,'done')")
            conn.execute("INSERT INTO idempotency_results VALUES ('late','after-copy','confirmed')")

        for action in ("pause_admission", "fence_source_writes"):
            apply(adapter, action)
        with psycopg.connect(adapter.source_conninfo) as observer:
            assert observer.execute("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()").fetchone() == (True,)
        with world["connect"](source) as conn:
            conn.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM {}").format(database, replication_role))
        try:
            with pytest.raises(ContractError, match="Replication reader requires explicit CONNECT"):
                apply(adapter, "apply_final_changes")
            assert adapter.replication_released() == (
                False, {"publication": True, "slot": True, "subscription": True},
            )
        finally:
            with world["connect"](source) as conn:
                conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, replication_role))

        with world["connect"](target) as conn:
            conn.execute("ALTER SEQUENCE order_number_seq CACHE 2")
            target_state = conn.execute("SELECT last_value, is_called FROM order_number_seq").fetchone()
        try:
            with pytest.raises(ContractError, match="sequence definitions differ"):
                apply(adapter, "apply_final_changes")
            assert adapter.replication_released() == (
                False, {"publication": True, "slot": True, "subscription": True},
            )
            with world["connect"](target) as conn:
                assert conn.execute("SELECT last_value, is_called FROM order_number_seq").fetchone() == target_state
        finally:
            with world["connect"](target) as conn:
                conn.execute("ALTER SEQUENCE order_number_seq CACHE 1")

        connect = adapter.connect
        opened = Counter()
        final_phases = []

        def count_connections(db):
            opened[db] += 1
            return connect(db)

        with monkeypatch.context() as counters:
            counters.setattr(adapter, "connect", count_connections)
            counters.setattr(adapter, "final_changes_timing", lambda phase, elapsed: final_phases.append((phase, elapsed)))
            start = perf_counter_ns()
            apply(adapter, "apply_final_changes")
            elapsed_ms = (perf_counter_ns() - start) / 1_000_000
            apply_connections = dict(opened)
            opened.clear()
            assert readback(adapter, "apply_final_changes") == EffectStatus.APPLIED
            checkpoint_connections = dict(opened)
            opened.clear()
            assert readback(adapter, "verify_final_state") == EffectStatus.APPLIED
            independent_connections = dict(opened)
        assert apply_connections == {source: 5, target: 4}
        assert checkpoint_connections == independent_connections == {source: 1, target: 1}
        assert [phase for phase, _ in final_phases] == [
            "source_fence", "replication_registration", "wal_acknowledgement", "sequence_copy",
            "parity_before_release", "replication_release", "post_release_checkpoint", "independent_final_state",
        ]
        assert all(elapsed > 0 for _, elapsed in final_phases)
        with world["connect"](source) as conn:
            conn.execute(sql.SQL("CREATE PUBLICATION {} FOR TABLE orders, work_items, idempotency_results")
                         .format(publication))
        try:
            assert readback(adapter, "apply_final_changes") == EffectStatus.UNKNOWN
        finally:
            with world["connect"](source) as conn:
                conn.execute(sql.SQL("DROP PUBLICATION {}").format(publication))
        with world["connect"](target) as conn:
            conn.execute("UPDATE orders SET amount=0 WHERE id=771")
        assert readback(adapter, "verify_final_state") == EffectStatus.UNKNOWN
        with world["connect"](target) as conn:
            conn.execute("UPDATE orders SET amount=19.70 WHERE id=771")
            assert conn.execute("SELECT count(*) FROM orders WHERE id=771").fetchone() == (1,)
        assert readback(adapter, "verify_final_state") == EffectStatus.APPLIED
        assert adapter.replication_released()[0]
    finally:
        try:
            adapter.release_replication()
        finally:
            close()
    if directory := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS"):
        private_file(Path(directory) / "subscription-tls.json", json.dumps({
            "publisher_tls_verified": True, "incorrect_server_name_denied": True,
            "source_role_writes_denied": True, "subscription_has_inline_password": False,
            "post_snapshot_order_preserved": True, "replication_released": True,
            "different_subscription_left_untouched": True,
            "different_publications_left_untouched": 4,
            "public_only_reader_connection_denied_before_setup": True,
            "write_capable_replication_reader_denied": True,
            "reader_reconnected_after_fence": True,
            "reader_connect_revoked_before_final_checkpoint_denied": True,
            "mismatched_sequence_definitions_left_replication_open": True,
            "final_checkpoint_action_connections": {"source": apply_connections[source], "target": apply_connections[target]},
            "post_release_checkpoint_connections": {
                "source": checkpoint_connections[source], "target": checkpoint_connections[target],
            },
            "independent_final_state_connections": {
                "source": independent_connections[source], "target": independent_connections[target],
            },
            "unexpected_replication_left_blocks_checkpoint": True,
            "data_drift_after_checkpoint_blocks_independent_final_state": True,
            "final_checkpoint_action_elapsed_ms": round(elapsed_ms, 3),
            "final_checkpoint_phases": [{"phase": phase, "elapsed_ns": elapsed} for phase, elapsed in final_phases],
            "different_slot_left_untouched": True,
            "different_subscription_resources_left_untouched": True,
            "unexpected_subscribed_table_rejected": True,
            "operational_qualification": False,
        }))
