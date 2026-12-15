"""Provider observations and their privilege boundary in a real database."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from time import monotonic, sleep
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest

from sova.adapters.postgres_change_feed import PostgresChangeFeed, PostgresExternalChangeObserver
from sova.domain.change_impact import ChangeEvent, ChangeKind
from sova.domain.contracts import ContractError
from sova.service import schema

pytestmark = pytest.mark.postgres


@pytest.fixture
def observers(postgres_database):
    dsn, runtime = postgres_database
    role = "external_observation_" + uuid4().hex
    tenant = "tenant-" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(sql.Identifier(role)))
        now = admin.execute("SELECT clock_timestamp()").fetchone()[0]
        schema.grant_external_change_observer(
            admin, role, tenant_id=tenant, application_id="orders", environment_id="gcp-source",
            resource_uid="bucket", collector_id="audit-source", provider="gcp", expires_at=now + timedelta(hours=1))
    def connect():
        return psycopg.connect(dsn, user=role)
    event = ChangeEvent("audit-source:gcp-audit-v2:" + "a" * 64, tenant, "orders", ChangeKind.POLICY,
                        "gcp-source", "bucket", None, now - timedelta(seconds=1))
    reader = PostgresChangeFeed(lambda: psycopg.connect(dsn, user=runtime), tenant_id=tenant)
    return dsn, runtime, role, connect, reader, event


def test_scoped_login_appends_and_existing_history_can_read_but_cannot_admit(observers):
    _, _, _, connect, reader, event = observers
    writer = PostgresExternalChangeObserver(connect)
    scope = dict(tenant_id=event.tenant_id, application_id="orders", collector_id="audit-source",
                 provider="gcp", resources={"provider-name": ["gcp-source", "bucket"]})
    writer.require_bindings(**scope)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        writer.require_bindings(**(scope | {"resources": {"provider-name": ["gcp-source", "other"]}}))
    assert writer.record(event, collector_id="audit-source") is True
    assert PostgresExternalChangeObserver(connect).record(event, collector_id="audit-source") is False
    with pytest.raises(psycopg.errors.UniqueViolation, match="conflicts"):
        writer.record(replace(event, kind=ChangeKind.RESOURCE), collector_id="audit-source")
    assert reader.events(application_id="orders", environments=("gcp-source",),
                         since=event.observed_at - timedelta(seconds=1)) == (event,)
    assert reader.watermarks(("gcp-source",)) == ()
    for statement in ("SELECT * FROM sova_control.change_events", "SELECT * FROM sova_control.plans",
                      "SELECT * FROM sova_control.change_feed_watermarks",
                      "UPDATE sova_control.change_events SET kind='resource'",
                      "SELECT * FROM sova_change_observation.bindings"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), connect() as conn:
            conn.execute(statement)


def test_direct_calls_cannot_expand_provider_scope_or_observation_period(observers):
    _, _, _, connect, reader, event = observers
    current = datetime.now(UTC)
    baseline = [event.tenant_id, "orders", "gcp-source", "bucket", "audit-source", event.event_id,
                "policy", event.observed_at]
    for index, value in ((0, "another-tenant"), (1, "another-app"), (2, "another-environment"),
                         (3, "another-resource"), (4, "another-collector"),
                         (5, "audit-source:cloudtrail-v2:" + "a" * 64), (5, event.event_id + "#"),
                         (6, "qualification"), (7, current + timedelta(minutes=1)),
                         (7, current - timedelta(days=2))):
        params = baseline.copy()
        params[index] = value
        with pytest.raises(psycopg.errors.InsufficientPrivilege), connect() as conn:
            conn.execute("SELECT set_config('sova.tenant_id',%s,true)", (str(params[0]),))
            conn.execute("SELECT sova_change_observation.record(%s,%s,%s,%s,%s,%s,%s,%s)", params)
    assert reader.events(application_id="orders", environments=("gcp-source",),
                         since=event.observed_at - timedelta(seconds=1)) == ()


def test_observer_refuses_an_unverified_tls_session_and_autocommit(observers):
    dsn, _, role, _, _, event = observers
    for options in ({"sslmode": "require"}, {"autocommit": True}):
        writer = PostgresExternalChangeObserver(lambda: psycopg.connect(dsn, user=role, **options))
        with pytest.raises(ContractError, match="TLS-verified transaction"):
            writer.record(event, collector_id="audit-source")


def test_a_waiting_observation_cannot_use_a_binding_that_expires_while_blocked(observers):
    dsn, _, role, connect, reader, event = observers
    writer = PostgresExternalChangeObserver(connect)
    with ThreadPoolExecutor(max_workers=1) as worker, psycopg.connect(dsn) as blocker:
        with psycopg.connect(dsn, autocommit=True) as probe:
            expires_at = probe.execute("SELECT clock_timestamp() + interval '2 seconds'").fetchone()[0]
            probe.execute("UPDATE sova_change_observation.bindings SET expires_at=%s WHERE tenant_id=%s",
                          (expires_at, event.tenant_id))
            blocker.execute("SELECT role_id FROM sova_change_observation.bindings WHERE tenant_id=%s FOR UPDATE",
                            (event.tenant_id,))
            pending = worker.submit(writer.record, event, collector_id="audit-source")
            try:
                deadline = monotonic() + 5
                while True:
                    waiting, before_expiry = probe.execute("""SELECT EXISTS (SELECT FROM pg_stat_activity
                        WHERE usename=%s AND wait_event_type='Lock'), clock_timestamp() < %s""",
                        (role, expires_at)).fetchone()
                    if waiting:
                        assert before_expiry
                        break
                    assert before_expiry and monotonic() < deadline
                    sleep(0.02)
                while probe.execute("SELECT clock_timestamp() < %s", (expires_at,)).fetchone()[0]:
                    assert monotonic() < deadline
                    sleep(0.02)
            finally:
                blocker.rollback()
            with pytest.raises(psycopg.errors.InsufficientPrivilege, match="outside its active binding"):
                pending.result(timeout=5)
    assert not reader.events(application_id="orders", environments=("gcp-source",),
                             since=event.observed_at - timedelta(seconds=1))


def test_role_drift_and_binding_revocation_stop_the_existing_login(observers):
    dsn, runtime, role, connect, _, event = observers
    writer = PostgresExternalChangeObserver(connect)
    with psycopg.connect(dsn, autocommit=True) as admin:
        with pytest.raises(ContractError, match="Dedicated"):
            schema.grant_external_change_observer(
                admin, runtime, tenant_id=event.tenant_id, application_id="orders", environment_id="gcp-source",
                resource_uid="bucket", collector_id="audit-source", provider="gcp",
                expires_at=datetime.now(UTC) + timedelta(minutes=30))
        membership = sql.SQL("{} {} {} {}").format(sql.SQL("GRANT"), sql.Identifier(runtime),
                                                    sql.SQL("TO"), sql.Identifier(role))
        admin.execute(membership)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.record(event, collector_id="audit-source")
        admin.execute(sql.SQL("REVOKE {} FROM {}").format(sql.Identifier(runtime), sql.Identifier(role)))
        assert writer.record(event, collector_id="audit-source") is True
        admin.execute("DELETE FROM sova_change_observation.bindings WHERE tenant_id=%s", (event.tenant_id,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        writer.record(event, collector_id="audit-source")


def test_azure_activity_is_bound_and_deduplicated_in_the_native_ledger(observers, tmp_path, monkeypatch):
    import json
    from hashlib import sha256

    import httpx

    from sova.adapters.azure_arm_inventory import ARM_SCOPE
    from sova.interfaces import cloud_audit

    dsn, _, gcp_role, _, reader, event = observers
    subscription = "12345678-1234-4234-8234-123456789abc"
    resource = f"/subscriptions/{subscription}/resourceGroups/audit-test/providers/Microsoft.Compute/virtualMachines/peer"
    role = "azure_observer_" + uuid4().hex
    received = []
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(sql.Identifier(role)))
    try:
        with psycopg.connect(dsn, autocommit=True) as admin:
            schema.grant_external_change_observer(
                admin, role, tenant_id=event.tenant_id, application_id="orders", environment_id="azure-target",
                resource_uid="azure-peer", collector_id="azure-audit", provider="azure",
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        applied = {"provider": "azure", "subscription_id": subscription, "tenant_id": event.tenant_id,
                   "application_id": "orders", "collector_id": "azure-audit", "lookback_minutes": 10,
                   "resources": {resource: ["azure-target", "azure-peer"]}}
        token, config, db = (tmp_path / name for name in ("arm.json", "audit.json", "runtime.dsn"))
        timestamp = datetime.now(UTC) - timedelta(seconds=2)
        token.write_text(json.dumps({"scope": ARM_SCOPE, "token": "w" * 64, "expires_on": int(timestamp.timestamp()) + 180}))
        config.write_text(json.dumps(applied))
        db.write_text(psycopg.conninfo.make_conninfo(dsn, user=gcp_role))
        for path in (token, config, db):
            path.chmod(0o600)
        pin = sha256(config.read_bytes()).hexdigest()

        def azure(request):
            received.append(request.url.host)
            data = {"value": [{"eventDataId": "12345678-1234-4234-8234-000000000001",
                               "subscriptionId": subscription, "resourceId": resource,
                               "eventTimestamp": timestamp.isoformat(), "status": {"value": "Succeeded"},
                               "operationName": {"value": "Microsoft.Authorization/roleAssignments/write"},
                               "claims": {"fixture": "private ARM claims"}}]}
            return httpx.Response(200, stream=httpx.ByteStream(json.dumps(data).encode()))

        real_provider = cloud_audit.provider_collector
        monkeypatch.setattr(cloud_audit, "provider_collector", lambda config, profile, options:
                            real_provider(config, profile, {**options, "transport": httpx.MockTransport(azure)}))
        with pytest.raises(cloud_audit.AuditCollectionIncomplete) as wrong_scope:
            cloud_audit.collect(config, pin, db, azure_token_file=token)
        assert wrong_scope.value.stage == "database_binding" and not received
        db.write_text(psycopg.conninfo.make_conninfo(dsn, user=role))
        result = cloud_audit.collect(config, pin, db, azure_token_file=token)
        assert result == {"provider": "azure", "new_observations": 1, "counts_by_kind": {"policy": 1},
                          "coverage": "UNKNOWN", "observational_only": True, "authorizes_execution": False}
        assert cloud_audit.collect(config, pin, db, azure_token_file=token)["new_observations"] == 0
        entries = reader.events(application_id="orders", environments=("azure-target",), since=timestamp)
        assert len(entries) == 1 and entries[0].kind == ChangeKind.POLICY
        assert entries[0].subject == "azure-peer" and "private ARM claims" not in repr(entries)
        assert reader.watermarks(("azure-target",)) == ()
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute("DELETE FROM sova_change_observation.bindings WHERE role_id=(SELECT oid FROM pg_roles WHERE rolname=%s)", (role,))
        with pytest.raises(cloud_audit.AuditCollectionIncomplete) as revoked:
            cloud_audit.collect(config, pin, db, azure_token_file=token)
        assert revoked.value.stage == "database_binding" and len(received) == 2
    finally:
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute("DELETE FROM sova_change_observation.bindings WHERE role_id=(SELECT oid FROM pg_roles WHERE rolname=%s)", (role,))
            admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
