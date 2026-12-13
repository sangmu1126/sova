"""Settle a lost acknowledgement of actual PostgreSQL target preparation."""

from datetime import timedelta
from functools import partial
from hashlib import sha256
import os
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest

from sova.adapters.postgres_effects import PostgresEffectJournal
from sova.adapters.postgres_offline_copy import PostgresOfflineCopyAdapter
from sova.application.effects import EffectExecutor, UncertainEffect
from sova.application.execution_recovery import ExecutionRecovery
from sova.domain.contracts import ContractError, EffectStatus, canonical_json
from sova.domain.execution import ExecutionMode, QuiescenceProof, pending_digest
from sova.domain.handoff_authority import EffectOutcome, HandoffState
from sova.ports.execution import RecoveryRequired
from sova.qualification.order_schema import PROBE_INSERT, SCHEMA, TABLES
from postgres_business import Route
from support import permit_for


class CommittedStageWithoutReply:
    """Inject failure at the executor boundary after the synchronous SQL commits."""

    def __init__(self, writer, reader):
        self.adapter_id = writer.adapter_id
        self.writer, self.reader = writer, reader
        self.completed_applies = self.readbacks = 0

    def validate(self, command):
        self.writer.validate(command)

    def apply(self, command):
        self.writer.apply(command)
        self.completed_applies += 1
        raise ConnectionError("Test acknowledgement lost after target preparation committed")

    def readback(self, command, now):
        self.readbacks += 1
        return self.reader.readback(command, now)


class LocalStageDatabases:
    def __init__(self, postgres_database):
        control, _ = postgres_database
        dedicated_source = os.environ.get("SOVA_TEST_AUTHORITY_SOURCE_DSN")
        dedicated_target = os.environ.get("SOVA_TEST_AUTHORITY_TARGET_DSN")
        assert bool(dedicated_source) == bool(dedicated_target)
        suffix = uuid4().hex[:12]
        self.source, self.target, self.role = (f"authority_{kind}_{suffix}" for kind in ("src", "tgt", "app"))
        self.session = f"authority-stage-{suffix}"
        self.dsns = {self.source: dedicated_source or control, self.target: dedicated_target or control}

        def cluster_identity(dsn, expected_label):
            with psycopg.connect(dsn) as conn:
                return conn.execute(
                    "SELECT system_identifier FROM pg_control_system() WHERE current_setting('cluster_name')=%s",
                    (expected_label,),
                ).fetchone()[0]

        source_id = cluster_identity(self.dsns[self.source], "sova-authority-source" if dedicated_source
                                     else "sova-persistence-test")
        target_id = cluster_identity(self.dsns[self.target], "sova-authority-target" if dedicated_target
                                     else "sova-persistence-test")
        assert (source_id != target_id) == bool(dedicated_source)
        self.independent_servers = source_id != target_id

        for dsn in set(self.dsns.values()):
            with psycopg.connect(dsn, autocommit=True) as conn:
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(self.role)))
        for database, dsn in self.dsns.items():
            with psycopg.connect(dsn, autocommit=True) as conn:
                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        with self.connect(self.source) as conn:
            conn.execute(SCHEMA)
            conn.execute(sql.SQL("GRANT INSERT ON orders TO {}").format(sql.Identifier(self.role)))
        with self.connect(self.target, read_only=True) as conn:
            assert conn.execute("SELECT to_regclass('public.orders')").fetchone() == (None,)

    def connect(self, database, *, read_only=False, worker=False, **kwargs):
        conn = psycopg.connect(
            self.dsns[database], dbname=database, application_name=self.session if worker else "authority-observer",
            **kwargs,
        )
        conn.read_only = read_only
        return conn

    def observe_stage(self):
        """Separate sessions check the committed schema, writer fence and drained worker connections."""
        with self.connect(self.target, read_only=True) as conn:
            target_rows, target_can_connect = conn.execute(
                "SELECT count(*), has_database_privilege(%s, current_database(), 'CONNECT') FROM orders",
                (self.role,),
            ).fetchone()
        outstanding = 0
        for database in self.dsns:
            with self.connect(database, read_only=True) as conn:
                outstanding += conn.execute(
                    "SELECT count(*) FROM pg_stat_activity WHERE application_name=%s AND datname=current_database()",
                    (self.session,),
                ).fetchone()[0]
        assert (target_rows, target_can_connect, outstanding) == (0, False, 0)
        return {"target_schema_committed": True, "target_writer_fenced": True,
                "open_adapter_sessions": outstanding}

    def assert_failed_fence_rolls_back(self, command, **config):
        missing_role = self.role + "_missing"
        adapter = PostgresOfflineCopyAdapter(
            command.adapter_id, connect=partial(self.connect, autocommit=True),
            **(config | {"app_role": missing_role, "schema_sql": SCHEMA + "GRANT INSERT ON orders TO PUBLIC;"}),
        )
        with pytest.raises(psycopg.errors.UndefinedObject, match=missing_role):
            adapter.apply(command)
        with self.connect(self.target, read_only=True) as conn:
            assert conn.execute("SELECT to_regclass('public.orders')").fetchone() == (None,)

    def assert_writer_placement(self):
        with self.connect(self.source, user=self.role) as conn:
            assert conn.execute(PROBE_INSERT).rowcount == 1
            conn.rollback()
        with pytest.raises(psycopg.OperationalError, match="permission denied for database"):
            self.connect(self.target, user=self.role).close()


def qualify_resumed_effect(handoff, ownership, lease, command, resumed, postgres_database):
    revision, plan, coordinator = (handoff[key] for key in ("revision", "plan", "coordinator"))
    authority, lifecycle = handoff["store"], handoff["lifecycle"]
    app, operation = command.scope.application_id, command.operation_id
    databases = LocalStageDatabases(postgres_database)
    route = Route(databases.source)
    config = dict(source_db=databases.source, target_db=databases.target, app_role=databases.role,
                  tables=TABLES, schema_sql=SCHEMA, route=route)
    databases.assert_failed_fence_rolls_back(command, **config)
    adapter = CommittedStageWithoutReply(
        PostgresOfflineCopyAdapter(command.adapter_id, connect=partial(databases.connect, worker=True), **config),
        PostgresOfflineCopyAdapter(command.adapter_id, connect=partial(databases.connect, read_only=True), **config),
    )

    def executor(current_lease):
        journal = PostgresEffectJournal(ownership, current_lease)
        return EffectExecutor(journal, authorize=journal.authorize,
                              before_dispatch=lambda issued: coordinator.require_current_dispatch(revision, plan, issued))

    worker = executor(lease)
    assert worker.journal.get(command).status == EffectStatus.PREPARED
    with pytest.raises(UncertainEffect) as uncertain:
        worker.execute(command, permit_for(command), adapter)
    assert isinstance(uncertain.value.__cause__, ConnectionError)
    assert adapter.completed_applies == 1 and adapter.readbacks == 0
    unknown = worker.journal.get(command)
    assert unknown.status == EffectStatus.UNKNOWN
    held = coordinator.advance_from_ledger(revision, plan, effect=unknown, actor_id="replacement-worker")
    assert held.state == HandoffState.SAFE_HOLD and held.next_operation == resumed.next_operation
    with pytest.raises(UncertainEffect, match="cannot be replayed"):
        worker.execute(command, permit_for(command), adapter)

    ownership.retire_after_uncertainty(lease, command)
    with pytest.raises(RecoveryRequired):
        ownership.acquire(app, operation, "unverified-successor")
    with lifecycle.transaction() as conn:
        pending = ownership.pending(conn, app)
        observed_at, = conn.execute("SELECT clock_timestamp()").fetchone()
    assert pending == (command.fingerprint,)
    # This fixture knows the synchronous call returned and no extra sender was
    # started. Its database checks do not establish quiescence for remote workers.
    observation = databases.observe_stage()
    proof = QuiescenceProof(
        lease.tenant_id, app, operation, lease.epoch, pending_digest(pending),
        sha256(canonical_json(observation).encode()).hexdigest(), observed_at, observed_at + timedelta(minutes=1),
    )

    def authenticate(candidate):
        if candidate != proof or adapter.completed_applies != 1 or databases.observe_stage() != observation:
            raise ContractError("Local PostgreSQL settlement does not match")

    recovery = ExecutionRecovery(ownership, authenticate_proof=authenticate).acquire(proof, "local-observer")
    assert recovery.mode == ExecutionMode.RECONCILE
    observer = executor(recovery)
    with pytest.raises(ContractError, match="epoch cannot mutate"):
        observer.execute(command, permit_for(command), adapter)
    settled = observer.reconcile(command, permit_for(command), adapter)
    assert settled.command == command and settled.status == EffectStatus.APPLIED
    assert settled.observation.command_digest == command.fingerprint
    assert adapter.readbacks == 1 and adapter.completed_applies == 1
    ownership.release(recovery)

    for obligation_id in handoff["ops"][held.next_operation]["required_evidence"]:
        handoff["prove"](obligation_id)
    advanced = coordinator.reconcile(
        revision, plan, outcome=EffectOutcome.EFFECT_CONFIRMED, actor_id="local-observer",
    )
    assert advanced.state == HandoffState.TARGET_PREPARED and advanced.next_operation == resumed.next_operation + 1
    assert authority.current(app, advanced.unit_digest) == advanced
    assert handoff["witness"].latest(app, advanced.unit_digest) == advanced.document
    with pytest.raises(ContractError, match="another plan step"):
        coordinator.advance_from_ledger(revision, plan, effect=settled, actor_id="local-observer")

    following = ownership.acquire(app, operation, "following-worker")
    duplicate = plan.command(command.step_id, operation_id=operation, epoch=following.epoch)
    assert executor(following).execute(duplicate, permit_for(duplicate), adapter) == settled
    ownership.release(following)
    assert adapter.completed_applies == 1 and adapter.readbacks == 1
    assert databases.observe_stage() == observation and route.get() == databases.source
    databases.assert_writer_placement()
    with lifecycle.transaction() as conn:
        events = conn.execute(
            """SELECT status FROM sova_control.effect_events
            WHERE tenant_id=%s AND application_id=%s AND idempotency_key=%s ORDER BY revision""",
            (lease.tenant_id, app, command.idempotency_key),
        ).fetchall()
    statuses = [status for status, in events]
    assert statuses == [str(status) for status in (
        EffectStatus.PREPARED, EffectStatus.IN_FLIGHT, EffectStatus.UNKNOWN, EffectStatus.APPLIED,
    )]
    return {
        "effect_journal_statuses": statuses,
        "postgresql_stage_applies": adapter.completed_applies,
        "failed_fence_rolled_back_schema": True,
        "response_fault": "executor_acknowledgement_lost_after_sql_commit",
        "independent_source_target_servers": databases.independent_servers,
        **observation,
        "source_writer_probe_succeeded": True,
        "target_writer_login_denied": True,
        "route_stayed_on_source": True,
        "readbacks": adapter.readbacks,
        "authority_state": str(advanced.state),
        "authority_step_delta": advanced.next_operation - resumed.next_operation,
        "replay_blocked_during_uncertainty": True,
        "recovery_lease_mutation_denied": True,
        "historical_receipt_reused": True,
    }
