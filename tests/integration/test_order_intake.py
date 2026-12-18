"""Prove durable order acceptance and recovery with real TLS and PostgreSQL."""

import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from math import ceil
import os
from pathlib import Path
from platform import python_version
from shutil import copyfile
import signal
import socket
import ssl
import subprocess
import sys
from threading import Event, Lock
import time
from uuid import UUID, uuid4

import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest
from fastapi.testclient import TestClient
from fastapi import FastAPI, Response

from handoff_drive import local_budgets
from handoff_support import admitted_handoff
from oidc_fixture import AUDIENCE, ISSUER, Issuer
from order_prometheus_scrape import queue_prometheus, record_queue_prometheus
from postgres_business import Route, prepare as prepare_business
from qualification_intake_client import MISSED_UPLOAD_SAMPLE_LIMIT, observe_intake, retain_missed_uploads
from qualification_linux_intake import (
    client_clock_offsets, client_command, clock_domains, linux_client_input, measured_clock_bounds, remove_owned_intake_load,
)
from qualification_orders import application, serve, serve_intake_gateway
from qualification_postgres import INTAKE_LOAD_PROFILES, certificates
from qualification_runtime import private_file
from test_order_http_handoff import http_business as http_business, migrate, prepare

from sova.adapters.postgres_connections import ReusedConnections
from sova.adapters.postgres_effects import read_handoff_admission_window, read_handoff_source_fence
from sova.adapters.postgres_plans import PostgresLifecycleRepository
from sova.adapters.sql_resources import migration_sql
from sova.application.service_contracts import example_service_contract
from sova.domain.contracts import ContractError
from sova.domain.handoff_authority import HandoffState
from sova.domain.migration_program import write_admission_pause_bound_ms
from sova.qualification.client_completion import read_fenced_admissions
from sova.qualification.order_gateway import order_gateway
from sova.qualification.order_intake import (
    IntakeLeaseLost, bind_order_intake_role, install_order_intake, open_intake,
)
from sova.qualification.order_intake_observer import open_observation
from sova.qualification.order_intake_worker import OrderIntakeDispatcher
from sova.qualification.postgres_orders import observe_order_snapshot
from sova.qualification.requests import OrderIntent, RequestJournal, reconcile
from sova.service.api import create_app
from sova.service.auth import BearerAuthenticator
from sova.service.control_plane import ControlPlane, Principal, Role
from sova.service.operational_reads import OperationalReadModels


pytestmark = [pytest.mark.postgres, pytest.mark.postgres_tls]


@pytest.fixture
def intake_roles(postgres_database, tmp_path):
    dsn, _ = postgres_database
    registered = []
    stores = []
    with psycopg.connect(dsn, autocommit=True) as admin:
        install_order_intake(admin)

    def create(tenant, run, *, dispatch=False, capacity=50, window=120, pool_connections=0,
               status_pool_connections=0, role_prefix="intake_", observe_only=False, metrics_only=False):
        role = role_prefix + uuid4().hex
        password = uuid4().hex
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password)))
            registered.append((role, tenant, run))
            bind_order_intake_role(admin, role, tenant=tenant, run=run, dispatch=dispatch,
                                   observe_only=observe_only, metrics_only=metrics_only)
        path = tmp_path / role
        path.touch(mode=0o600)
        parameters = conninfo_to_dict(dsn, user=role, password=password)
        parameters.pop("connect_timeout")
        path.write_text(make_conninfo(**parameters))
        store = open_intake({"dsn_file": str(path), "capacity": capacity, "window_seconds": window,
                             "pool_connections": pool_connections, "status_pool_connections": status_pool_connections},
                            tenant=tenant, run=run)
        stores.append(store)
        return store, role

    yield create
    for store in stores:
        store.close()
    with psycopg.connect(dsn, autocommit=True) as admin:
        for role, tenant, run in registered:
            admin.execute("DELETE FROM sova_order_intake.orders WHERE tenant_id=%s AND run_id=%s", (tenant, run))
            admin.execute("DELETE FROM sova_order_intake.run_roles WHERE role_name=%s", (role,))
            for command in ("DROP OWNED BY {}", "DROP ROLE {}"):
                admin.execute(sql.SQL(command).format(sql.Identifier(role)))


def test_pooled_intake_checks_revocation_on_the_existing_session(intake_roles, postgres_database):
    pytest.importorskip("psycopg_pool")
    run = uuid4().hex
    store, role = intake_roles("pool-security", run, pool_connections=1)
    store.pool.wait(5)
    first = store.accept(OrderIntent("test", "customer-a", "before-revocation", "17.00"))
    with store.connect() as conn:
        original, tls = conn.execute(
            "SELECT pg_backend_pid(),(SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid())"
        ).fetchone()
        assert tls
        conn.execute("SELECT set_config('sova.pool_probe', 'reset-me', false)")
    with store.connect() as conn:
        assert conn.execute("SELECT pg_backend_pid(),current_setting('sova.pool_probe', true)").fetchone() == (original, "")
    with psycopg.connect(postgres_database[0]) as admin:
        admin.execute("DELETE FROM sova_order_intake.run_roles WHERE role_name=%s", (role,))
    assert not store.admission_ready()
    assert store.status(UUID(hex=first["acceptance_id"]), "customer-a") is None
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        store.accept(OrderIntent("test", "customer-a", "after-revocation", "17.00"))
    with store.connect() as conn:
        assert conn.execute("SELECT pg_backend_pid()").fetchone()[0] == original


def test_gateway_readiness_and_orders_fail_closed_after_pooled_login_drift(intake_roles, postgres_database):
    pytest.importorskip("psycopg_pool")
    tenant, run = "intake-readiness", uuid4().hex
    store, role = intake_roles(tenant, run, pool_connections=1)
    app = order_gateway("https://active.example.test", ca_file=ssl.get_default_verify_paths().cafile,
                        bearer_token="a" * 32, tenant=tenant, run=run, intake=store, client_token="b" * 32)
    headers = {"authorization": "Bearer " + "b" * 32, "x-qualification-tenant": tenant,
               "x-qualification-run": run, "idempotency-key": "blocked"}
    order = {"customer": "buyer", "amount": "2.00"}
    with (
        TestClient(app) as client,
        psycopg.connect(postgres_database[0], autocommit=True) as admin,
    ):
        first = store.accept(OrderIntent("test", "buyer", "original", "1.00"))
        key = UUID(hex=first["acceptance_id"])
        with store.connect() as conn:
            backend, tls = conn.execute(
                "SELECT pg_backend_pid(),(SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid())"
            ).fetchone()
        assert tls
        ready = client.get("/readyz")
        assert (ready.status_code, ready.json(), ready.headers["cache-control"]) == (
            200, {"status": "ready"}, "no-store")
        for disable, restore in (
            ("VALID UNTIL '2000-01-01 UTC'", "VALID UNTIL 'infinity'"),
            ("BYPASSRLS", "NOBYPASSRLS"),
        ):
            # Commands are fixed test cases and the login is an SQL identifier.
            admin.execute(sql.SQL("ALTER ROLE {} " + disable).format(sql.Identifier(role)))
            try:
                assert client.get("/healthz").status_code == 200
                outage = client.get("/readyz")
                assert (outage.status_code, outage.json()) == (503, {"status": "unavailable"})
                assert store.status(key, "buyer") is None
                denied = client.post("/order-intake", json=order, headers=headers)
                assert (denied.status_code, denied.json()) == (503, {"error": "order acceptance unconfirmed"})
            finally:
                admin.execute(sql.SQL("ALTER ROLE {} " + restore).format(sql.Identifier(role)))
            assert client.get("/readyz").status_code == 200
            assert store.status(key, "buyer") == first
        with store.connect() as conn:
            assert conn.execute("SELECT pg_backend_pid()").fetchone()[0] == backend
        assert admin.execute(
            "SELECT idempotency_key FROM sova_order_intake.orders WHERE tenant_id=%s AND run_id=%s",
            (tenant, run)
        ).fetchall() == [("original",)]


def test_queue_observer_exports_only_current_bound_aggregates(intake_roles, postgres_database, tmp_path):
    tenant, run = "intake-observation", uuid4().hex
    intake, writer = intake_roles(tenant, run)
    dispatch, worker = intake_roles(tenant, run, dispatch=True)
    observer, observer_role = intake_roles(tenant, run, observe_only=True)
    foreign, _ = intake_roles(tenant, uuid4().hex)
    assert observer.queue_observation()[1:] == (0, 0, 0, 0)
    for key in ("confirmed", "review", "expired", "waiting"):
        intake.accept(OrderIntent("test", "sensitive-buyer", key, "14.00"))
    foreign.accept(OrderIntent("test", "other-buyer", "other-run", "15.00"))
    confirmed = dispatch.claim()
    assert confirmed.intent.idempotency_key == "confirmed"
    dispatch.settle(confirmed, served_by="source", receipt={"order_id": 1, "customer": "sensitive-buyer",
                    "idempotency_key": "confirmed", "amount": "14.00", "result": "confirmed"})
    review = dispatch.claim()
    assert review.intent.idempotency_key == "review"
    dispatch.settle(review, review_required=True)
    with psycopg.connect(postgres_database[0], autocommit=True) as admin:
        admin.execute("""UPDATE sova_order_intake.orders SET
            accepted_at=statement_timestamp()-interval '60 seconds',
            expires_at=statement_timestamp()-interval '10 seconds'
            WHERE tenant_id=%s AND run_id=%s AND idempotency_key='expired'""", (tenant, run))
        admin.execute("""UPDATE sova_order_intake.orders SET accepted_at=statement_timestamp()-interval '12 seconds'
            WHERE tenant_id=%s AND run_id=%s AND idempotency_key='waiting'""", (tenant, run))
        sampled_at, accepted, review_count, confirmed_count, oldest = observer.queue_observation()
        assert abs(sampled_at - Decimal(str(time.time()))) < 5
        assert (accepted, review_count, confirmed_count) == (1, 2, 1)
        assert 12 <= oldest < 18

        config = tmp_path / "observer.json"
        config.touch(mode=0o600)
        command = [sys.executable, "-m", "sova.qualification.order_intake_observer", "--config", str(config)]

        def exported(role, expected_run):
            config.write_text(json.dumps({"tenant": tenant, "run": expected_run, "intake": {
                "dsn_file": str(tmp_path / role), "capacity": 50, "window_seconds": 120,
            }}))
            return subprocess.run(command, capture_output=True, text=True, timeout=10, check=False)

        result = exported(observer_role, run)
        assert result.returncode == 0 and not result.stderr
        samples = {name: Decimal(value) for line in result.stdout.splitlines()
                   if not line.startswith("#") for name, value in [line.split()]}
        assert abs(samples.pop("sova_order_intake_observed_timestamp_seconds") - Decimal(str(time.time()))) < 5
        assert 12 <= samples.pop("sova_order_intake_oldest_accepted_seconds") < 18
        assert samples == {
            "sova_order_intake_accepted_orders": 1, "sova_order_intake_review_orders": 2,
            "sova_order_intake_confirmed_orders": 1,
        }
        assert "sensitive-buyer" not in result.stdout and tenant not in result.stdout and run not in result.stdout
        unavailable = (1, "", "Registered order queue observation unavailable\n")
        for denied in (exported(observer_role, uuid4().hex), exported(writer, run)):
            assert (denied.returncode, denied.stdout, denied.stderr) == unavailable
        admin.execute(sql.SQL("REVOKE INSERT (tenant_id,run_id,customer,idempotency_key,amount,expires_at) "
                             "ON sova_order_intake.orders FROM {}").format(sql.Identifier(writer)))
        admin.execute(sql.SQL("REVOKE UPDATE (state,attempts,lease_token,lease_until,ready_at,receipt,served_by) "
                             "ON sova_order_intake.orders FROM {}").format(sql.Identifier(worker)))
        for login in (writer, worker):
            denied = exported(login, run)
            assert (denied.returncode, denied.stdout, denied.stderr) == unavailable
        admin.execute(sql.SQL("GRANT INSERT (customer) ON sova_order_intake.orders TO {}").format(
            sql.Identifier(observer_role)))
        granted = exported(observer_role, run)
        assert (granted.returncode, granted.stdout, granted.stderr) == unavailable
        admin.execute(sql.SQL("REVOKE INSERT (customer) ON sova_order_intake.orders FROM {}").format(
            sql.Identifier(observer_role)))
        admin.execute("DELETE FROM sova_order_intake.run_roles WHERE role_name=%s", (observer_role,))
        revoked = exported(observer_role, run)
        assert (revoked.returncode, revoked.stdout, revoked.stderr) == unavailable


def test_queue_observer_projection_keeps_order_details_out_of_the_database_login(intake_roles, postgres_database):
    tenant, run = "intake-metrics", uuid4().hex
    intake, _ = intake_roles(tenant, run)
    metrics, metrics_role = intake_roles(tenant, run, metrics_only=True, pool_connections=1)
    observer, _ = intake_roles(tenant, run, observe_only=True)
    outside, _ = intake_roles(tenant, uuid4().hex)
    other_tenant, _ = intake_roles("other-intake-metrics", run)
    order = OrderIntent("original", "buyer", "local-first-key", "12.34")
    intake.accept(order)
    outside.accept(OrderIntent("outside", "other", "local-other-key", "17.34"))
    other_tenant.accept(OrderIntent("same-run", "other", "other-tenant-key", "18.00"))
    assert metrics.queue_observation(require_projection=True)[1:4] == (1, 0, 0)
    assert metrics.queue_observation_ready() and not observer.queue_observation_ready()
    with metrics.connect() as conn:
        assert conn.execute("SELECT tenant_id,run_id FROM sova_order_intake.orders").fetchall() == [(tenant, run)]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        observer.queue_observation(require_projection=True)
    for column in ("acceptance_id", "idempotency_key", "customer", "amount", "receipt"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), metrics.connect() as conn:
            conn.execute(sql.SQL("SELECT {} FROM sova_order_intake.orders").format(sql.Identifier(column)))

    with psycopg.connect(postgres_database[0], autocommit=True) as admin:
        with pytest.raises(ContractError, match="another scope or duty"):
            bind_order_intake_role(admin, metrics_role, tenant=tenant, run=run, dispatch=False, observe_only=True)
        identifier = sql.Identifier(metrics_role)
        admin.execute(sql.SQL("GRANT SELECT (amount) ON sova_order_intake.orders TO {}").format(identifier))
        assert not metrics.queue_observation_ready()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            metrics.queue_observation(require_projection=True)
        admin.execute(sql.SQL("REVOKE SELECT (amount) ON sova_order_intake.orders FROM {}").format(identifier))
        assert metrics.queue_observation_ready()
        assert metrics.queue_observation(require_projection=True)[1:4] == (1, 0, 0)
        admin.execute("DELETE FROM sova_order_intake.run_roles WHERE role_name=%s", (metrics_role,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            metrics.queue_observation(require_projection=True)


def test_queue_observer_https_scrapes_require_identity_and_current_database_access(intake_roles, postgres_database, tmp_path):
    tenant, run = "queue-scrape-" + uuid4().hex, uuid4().hex
    intake, _ = intake_roles(tenant, run)
    _, observer = intake_roles(tenant, run, metrics_only=True)
    foreign, _ = intake_roles(tenant, uuid4().hex)
    intake.accept(OrderIntent("test", "private-customer", "one-order", "19.00"))
    foreign.accept(OrderIntent("test", "another-customer", "separate-order", "20.00"))
    config = tmp_path / "scrape.json"
    config.touch(mode=0o600)
    observer_config = {"tenant": tenant, "run": run, "require_metrics_projection": True, "intake": {
        "dsn_file": str(tmp_path / observer), "capacity": 50, "window_seconds": 120,
        "pool_connections": 8, "status_pool_connections": 8,
    }}
    config.write_text(json.dumps(observer_config))
    with open_observation(observer_config) as store:
        assert store.pool is store.status_pool is None
        assert store.queue_observation_ready()
    certificate, unrelated = tmp_path / "scrape-tls", tmp_path / "unrelated-tls"
    for directory in (certificate, unrelated):
        directory.mkdir(mode=0o700)
        certificates(directory, peer_hostname="host.docker.internal")
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    origin = f"https://127.0.0.1:{port}"
    command = [sys.executable, "-m", "sova.qualification.order_intake_observer", "--config", str(config),
               "--serve", "--require-metrics-projection", "--port", str(port),
               "--cert-file", str(certificate / "server/server.pem"),
               "--key-file", str(certificate / "server/server-key.pem"),
               "--client-ca-file", str(certificate / "ca.pem")]
    log = tmp_path / "order-scrape.log"
    log.touch(mode=0o600)
    readiness = [sys.executable, "-m", "sova.qualification.order_intake_observer", "--config", str(config), "--check"]
    image = os.environ.get("SOVA_TEST_INTAKE_PROMETHEUS_IMAGE")
    scrape_evidence = None

    def client(identity=None):
        context = ssl.create_default_context(cafile=str(certificate / "ca.pem"))
        if identity is not None:
            context.load_cert_chain(identity / "client.pem", identity / "client-key.pem")
        return httpx.Client(verify=context, trust_env=False, timeout=6, headers={"Connection": "close"})

    with log.open("wb") as target:
        process = subprocess.Popen(command, stdout=target, stderr=subprocess.STDOUT)
        try:
            with client(certificate) as allowed, ExitStack() as resources:
                deadline = time.monotonic() + 10
                while True:
                    try:
                        response = allowed.get(origin + "/metrics")
                        break
                    except httpx.ConnectError:
                        if process.poll() is not None or time.monotonic() >= deadline:
                            pytest.fail("Queue observer listener did not start")
                        time.sleep(.04)
                assert response.status_code == 200
                subprocess.run(readiness, check=True, timeout=6)
                assert response.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
                assert response.headers["cache-control"] == "no-store"
                assert "sova_order_intake_accepted_orders 1.000000" in response.text
                assert not any(value in response.text for value in (tenant, run, "private-customer", "one-order"))
                assert allowed.get(origin + "/metrics?run=other").status_code == 400
                assert allowed.post(origin + "/metrics").status_code == 405
                assert allowed.get(origin + "/docs").status_code == 404
                for identity in (None, unrelated):
                    with client(identity) as refused, pytest.raises(httpx.TransportError):
                        refused.get(origin + "/metrics")
                if image:
                    document = example_service_contract().document
                    document["metadata"]["tenant_id"] = tenant
                    app = document["metadata"]["id"]
                    dsn, role = postgres_database
                    clock = lambda: datetime.now(UTC)  # noqa: E731
                    plane = ControlPlane(lambda: psycopg.connect(dsn, user=role), settings=None, clock=clock)
                    plane.register(Principal("queue-registrar", tenant, frozenset({Role.REGISTRAR})), "service_contract",
                                   app, document, expected_revision=0)
                    labels = {"sova_tenant_id": tenant, "sova_application_id": app,
                              "sova_environment_id": "local", "sova_order_run_id": run}
                    expect_sample, backend, scrape_evidence, stop_primary = resources.enter_context(
                        queue_prometheus(tmp_path, image, certificate, port, labels))
                    expect_sample("up", "1")
                    expect_sample("sova_order_intake_accepted_orders", "1")
                    secondary = tmp_path / "secondary-backend"
                    secondary.mkdir(mode=0o700)
                    expect_fallback, fallback, fallback_evidence, _ = resources.enter_context(
                        queue_prometheus(secondary, image, certificate, port, labels))
                    expect_fallback("up", "1")
                    expect_fallback("sova_order_intake_accepted_orders", "1")
                    scrape_evidence["registered_queue_scraped"] = True
                    scrape_evidence["fallback_configuration_sha256"] = fallback_evidence["configuration_sha256"]
                    registration = {"tenant_id": tenant, "application_id": app, "health": None, "cost": None,
                                    "prometheus_backend": backend | {"fallback": fallback}, "order_intake": {
                                        "environment_id": "local", "run_id": run, "max_age_seconds": 5,
                                        "valid_until": (datetime.now(UTC) + timedelta(seconds=120)).isoformat(),
                                    }}
                    models = OperationalReadModels([registration])
                    issuer = Issuer()
                    authenticator = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=issuer.jwks)
                    control = resources.enter_context(TestClient(create_app(plane, authenticator, operational_reads=models)))
                    route = f"/v1/tenants/{tenant}/applications/{app}/operational-observations"

                    def observe_queue():
                        response = control.get(route, headers=issuer.token(tenant, "auditor"))
                        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
                        return response.json()["order_intake"]

                    assert control.get(route, headers=issuer.token(tenant, "registrar")).status_code == 403
                    assert control.get(route, headers=issuer.token("foreign-tenant", "auditor")).status_code == 403
                    observed = observe_queue()
                    assert observed["state"] == "observed" and observed["accepted_orders"] == 1
                    assert observed["review_orders"] == observed["confirmed_orders"] == 0
                    assert not observed["authorizes_execution"] and run not in json.dumps(observed) and "query_route" not in observed
                    scrape_evidence["scoped_queue_readback"] = True
                with psycopg.connect(postgres_database[0], autocommit=True) as admin:
                    admin.execute("DELETE FROM sova_order_intake.run_roles WHERE role_name=%s", (observer,))
                lost = allowed.get(origin + "/metrics")
                assert lost.status_code == 503 and lost.content == b""
                assert lost.headers["cache-control"] == "no-store"
                unready = subprocess.run(readiness, capture_output=True, timeout=6)
                assert (unready.returncode, unready.stdout, unready.stderr) == (
                    1, b"", b"Registered order queue observation unavailable\n",
                )
                if scrape_evidence is not None:
                    expect_sample("up", "0")
                    expect_sample("sova_order_intake_accepted_orders", None)
                    revoked = observe_queue()
                    assert revoked == {"environment_id": "local", "state": "unavailable",
                                       "source": "prometheus_order_intake", "authorizes_execution": False}
                    scrape_evidence["revocation_marked_unavailable_and_old_samples_hidden"] = True
                with psycopg.connect(postgres_database[0], autocommit=True) as admin:
                    bind_order_intake_role(admin, observer, tenant=tenant, run=run, dispatch=False, metrics_only=True)
                assert allowed.get(origin + "/metrics").status_code == 200
                subprocess.run(readiness, check=True, timeout=6)
                if scrape_evidence is not None:
                    expect_sample("up", "1")
                    expect_sample("sova_order_intake_accepted_orders", "1")
                    assert observe_queue()["accepted_orders"] == 1
                    scrape_evidence["rebound_role_scraped"] = True
                    stop_primary()
                    failover = observe_queue()
                    assert failover["query_route"] == "fallback" and failover["accepted_orders"] == 1
                    scrape_evidence["registered_secondary_served_fresh_metrics_after_primary_stop"] = True
                    with psycopg.connect(postgres_database[0], autocommit=True) as admin:
                        admin.execute("DELETE FROM sova_order_intake.run_roles WHERE role_name=%s", (observer,))
                    expect_fallback("up", "0")
                    expect_fallback("sova_order_intake_accepted_orders", None)
                    assert observe_queue()["state"] == "unavailable"
                    scrape_evidence["fallback_did_not_mask_queue_authority_revocation"] = True
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
                pytest.fail("The owned queue observation process did not stop")
    assert process.returncode in (0, -signal.SIGTERM)
    if scrape_evidence is not None:
        record_queue_prometheus(scrape_evidence | {"observer_stopped": True, "container_removed": True})


def test_role_binding_preserves_the_case_of_registered_logins(intake_roles):
    tenant, run = "intake-case", uuid4().hex
    writer, _ = intake_roles(tenant, run, role_prefix="Intake_")
    dispatcher, _ = intake_roles(tenant, run, dispatch=True, role_prefix="Dispatch_")
    other, _ = intake_roles(tenant, uuid4().hex, role_prefix="Other_")
    with writer.connect() as conn:
        assert conn.execute("SELECT sova_order_intake.run_allowed(%s,%s,false)", (tenant, run)).fetchone() == (True,)

    accepted = writer.accept(OrderIntent("case", "buyer", "before", "12.00"))
    receipt = UUID(hex=accepted["acceptance_id"])
    assert writer.status(receipt, "buyer") == accepted
    assert other.status(receipt, "buyer") is None
    assert dispatcher.claim().acceptance_id == receipt


def test_status_pool_saturation_does_not_consume_an_admission_connection(intake_roles, postgres_database):
    pytest.importorskip("psycopg_pool")
    from psycopg_pool import PoolTimeout

    store, role = intake_roles("intake-separated", uuid4().hex, pool_connections=1, status_pool_connections=1)
    store.wait_ready()
    first = store.accept(OrderIntent("before", "customer-a", "before", "17.11"))
    accepted = UUID(hex=first["acceptance_id"])
    with store.status_pool.connection() as busy:
        status_backend = busy.execute("SELECT pg_backend_pid()").fetchone()[0]
        with pytest.raises(PoolTimeout):
            store.status(accepted, "customer-a")
        second = store.accept(OrderIntent("during", "customer-a", "during", "17.12"))
        assert second["state"] == "accepted"
        with store.connect() as writer:
            assert writer.execute("SELECT pg_backend_pid()").fetchone()[0] != status_backend
    assert store.status(accepted, "customer-a") == first
    with psycopg.connect(postgres_database[0]) as admin:
        admin.execute("DELETE FROM sova_order_intake.run_roles WHERE role_name=%s", (role,))
    assert store.status(accepted, "customer-a") is None


def test_scope_policy_upgrade_preserves_existing_registrations_and_enforces_role_boundaries(
        intake_roles, postgres_database):
    tenant, run = "intake-upgrade", uuid4().hex
    intake, writer = intake_roles(tenant, run, pool_connections=1)
    dispatch, worker = intake_roles(tenant, run, dispatch=True, pool_connections=1)
    observe, observer = intake_roles(tenant, run, observe_only=True, pool_connections=1)
    foreign, other = intake_roles(tenant, uuid4().hex)
    dsn, _ = postgres_database
    with psycopg.connect(dsn, autocommit=True) as admin:
        with admin.transaction():
            for policy in ("registered_read", "registered_intake", "registered_dispatch"):
                admin.execute(sql.SQL("DROP POLICY {} ON sova_order_intake.orders").format(sql.Identifier(policy)))
            admin.execute("DROP FUNCTION sova_order_intake.admission_allowed(text,text)")
            admin.execute("DROP FUNCTION sova_order_intake.metrics_projection_role(text,text)")
            admin.execute("ALTER TABLE sova_order_intake.run_roles DROP COLUMN metrics_only")
            admin.execute("ALTER TABLE sova_order_intake.run_roles DROP COLUMN can_accept")
            admin.execute("DROP TRIGGER order_intake_count_rows ON sova_order_intake.orders")
            admin.execute(migration_sql("postgres_order_intake_v1.sql"))
            admin.execute("ALTER TABLE sova_order_intake.orders ALTER COLUMN admission_xid DROP DEFAULT")
            for login in (writer, worker, observer, other):
                admin.execute(sql.SQL("REVOKE EXECUTE ON FUNCTION sova_order_intake.admitted_scope(boolean) FROM {}")
                              .format(sql.Identifier(login)))
        earlier = OrderIntent("upgrade", "buyer", "before", "12.00")
        with intake.connect() as conn:
            old_backend, table_oid = conn.execute(
                "SELECT pg_backend_pid(), 'sova_order_intake.orders'::regclass::oid").fetchone()
            previous_id = conn.execute("""INSERT INTO sova_order_intake.orders
                (tenant_id,run_id,customer,idempotency_key,amount,expires_at) VALUES
                (%s,%s,%s,%s,%s,clock_timestamp()+interval '2 minutes') RETURNING acceptance_id""",
                (tenant, run, earlier.customer, earlier.idempotency_key, earlier.amount)).fetchone()[0]
        accepted = intake.status(previous_id, earlier.customer)
        assert accepted["state"] == "accepted"
        with dispatch.connect() as conn:
            old_dispatch_backend = conn.execute("SELECT pg_backend_pid()").fetchone()[0]

        install_order_intake(admin)
        assert intake.admission_ready() and dispatch.dispatch_ready() and not observe.admission_ready()
        assert observe.status(previous_id, earlier.customer) == accepted
        with pytest.raises(ContractError, match="another scope or duty"):
            bind_order_intake_role(admin, observer, tenant=tenant, run=run, dispatch=False)
        assert intake.accept(earlier) == accepted
        assert admin.execute("SELECT total FROM sova_order_intake.run_totals WHERE tenant_id=%s AND run_id=%s",
                             (tenant, run)).fetchone() == (1,)
        assert foreign.status(UUID(hex=accepted["acceptance_id"]), "buyer") is None
        assert intake.accept(OrderIntent("upgrade", "buyer", "after", "13.00"))["state"] == "accepted"
        assert admin.execute("""SELECT idempotency_key,admission_xid IS NOT NULL FROM sova_order_intake.orders
            WHERE tenant_id=%s AND run_id=%s ORDER BY idempotency_key""", (tenant, run)).fetchall() == [
                ("after", True), ("before", False),
            ]
        assert dispatch.claim().acceptance_id == UUID(hex=accepted["acceptance_id"])

        with intake.connect() as conn:
            assert conn.execute("SELECT pg_backend_pid(), 'sova_order_intake.orders'::regclass::oid").fetchone() == (
                old_backend, table_oid)
            assert conn.execute("SELECT * FROM sova_order_intake.admitted_scope(true)").fetchall() == []
        with dispatch.connect() as conn:
            assert conn.execute("SELECT pg_backend_pid()").fetchone()[0] == old_dispatch_backend
        assert admin.execute("SELECT relforcerowsecurity FROM pg_class "
                             "WHERE oid='sova_order_intake.orders'::regclass").fetchone() == (True,)
        admin.execute("DELETE FROM sova_order_intake.run_roles WHERE role_name=%s", (worker,))
        assert dispatch.claim() is None
        assert intake.status(UUID(hex=accepted["acceptance_id"]), "buyer") is not None


def test_role_bound_durable_intake_rereads_the_fenced_snapshot_during_concurrent_writes(intake_roles, postgres_database):
    scope = "fenced-observer", uuid4().hex
    intake, _ = intake_roles(*scope)
    dispatcher, _ = intake_roles(*scope, dispatch=True)
    observer, _ = intake_roles(*scope, observe_only=True)
    with observer.connect() as conn:
        fenced_at = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    visible = intake.accept(OrderIntent("early", "buyer", "early", "12.34"))["acceptance_id"]

    with observer.connect() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        snapshot = conn.execute("SELECT pg_current_snapshot()::text").fetchone()[0]
        late = intake.accept(OrderIntent("late", "buyer", "late", "34.56"))["acceptance_id"]
        observed_at = conn.execute("SELECT statement_timestamp()").fetchone()[0]
        observed = read_fenced_admissions(conn, scope, fenced_at, observed_at, snapshot=snapshot)
    assert [row["acceptance_id"] for row in observed] == [visible]

    assert dispatcher.claim().acceptance_id.hex == visible
    with observer.connect() as conn:
        assert read_fenced_admissions(conn, scope, fenced_at, observed_at, snapshot=snapshot) == observed
        legacy = read_fenced_admissions(conn, scope, fenced_at, observed_at)
        assert [row["acceptance_id"] for row in legacy] == [visible, late]
    for store, privilege in ((intake, "INSERT"), (dispatcher, "UPDATE")):
        with store.connect() as conn:
            assert conn.execute("SELECT has_column_privilege('sova_order_intake.orders','admission_xid',%s)",
                                (privilege,)).fetchone() == (False,)

    with psycopg.connect(postgres_database[0]) as admin:
        admin.execute("""UPDATE sova_order_intake.orders SET admission_xid=NULL
            WHERE tenant_id=%s AND run_id=%s AND acceptance_id=%s""", (*scope, UUID(hex=visible)))
    with observer.connect() as conn:
        with pytest.raises(ContractError, match="recorded transaction identity"):
            read_fenced_admissions(conn, scope, fenced_at, observed_at, snapshot=snapshot)
    with observer.connect() as conn:
        assert read_fenced_admissions(conn, scope, fenced_at, observed_at) == legacy


def test_role_bound_durable_intake_is_idempotent_and_capacity_limited(intake_roles, postgres_database):
    run = uuid4().hex
    intake, intake_role = intake_roles("orders", run, capacity=1)
    dispatch, _ = intake_roles("orders", run, dispatch=True)
    observer, _ = intake_roles("orders", run, observe_only=True)
    foreign, _ = intake_roles("other", run)
    intent = OrderIntent("test", "customer-a", "batch-a", "18.23")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(intake.accept, (intent, intent)))
    assert results[0] == results[1]
    acceptance_id = UUID(hex=results[0]["acceptance_id"])
    assert results[0]["state"] == "accepted"
    assert foreign.status(acceptance_id, intent.customer) is None
    assert intake.status(acceptance_id, "other-customer") is None
    assert observer.status(acceptance_id, intent.customer) == results[0]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        observer.accept(intent)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        dispatch.accept(OrderIntent("test", "customer-b", "new", "2"))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        intake.claim()
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="durability"):
        with intake.connect() as conn:
            conn.execute("SET LOCAL synchronous_commit=off")
            conn.execute("""INSERT INTO sova_order_intake.orders (tenant_id,run_id,customer,idempotency_key,amount,expires_at)
                            VALUES (%s,%s,'test','unflushed',10,clock_timestamp()+interval '1 minute')""", ("orders", run))
    with pytest.raises(ContractError, match="different amount"):
        intake.accept(OrderIntent("test", "customer-a", "batch-a", "5"))
    with pytest.raises(ContractError, match="capacity"):
        intake.accept(OrderIntent("test", "customer-a", "batch-b", "5"))
    with psycopg.connect(postgres_database[0], autocommit=True) as admin:
        with pytest.raises(ContractError, match="another scope"):
            bind_order_intake_role(admin, intake_role, tenant="other", run=run, dispatch=False)
    assert dispatch.claim() is not None


def test_role_bound_durable_intake_counts_only_committed_rows_under_the_storage_bound(intake_roles, postgres_database):
    tenant, run = "counted-intake", uuid4().hex
    intake, role = intake_roles(tenant, run, capacity=4096)
    foreign, _ = intake_roles(tenant, uuid4().hex)
    parameters = (tenant, run)
    write = """INSERT INTO sova_order_intake.orders (tenant_id,run_id,customer,idempotency_key,amount,expires_at)
               SELECT %s,%s,'buyer','order-'||n,1,clock_timestamp()+interval '1 minute'
                 FROM generate_series(%s::integer,%s::integer) AS offered(n)"""
    with intake.connect() as conn:
        conn.execute(write, (*parameters, 1, 4095))
        conn.execute(write + " ON CONFLICT DO NOTHING", (*parameters, 1, 1))
        assert conn.execute("SELECT sova_order_intake.registered_total(%s,%s)", parameters).fetchone() == (4095,)

    with pytest.raises(psycopg.errors.ProgramLimitExceeded, match="storage limit"):
        with intake.connect() as conn:
            conn.execute(write, (*parameters, 4096, 4097))

    confirm = intake.accept(OrderIntent("bounded", "buyer", "order-4096", "1.00"))
    assert confirm["state"] == "accepted"
    assert intake.accept(OrderIntent("bounded", "buyer", "order-4096", "1.00")) == confirm
    with pytest.raises(ContractError, match="capacity"):
        intake.accept(OrderIntent("bounded", "buyer", "order-4097", "1.00"))

    with foreign.connect() as conn:
        assert conn.execute("SELECT sova_order_intake.registered_total(%s,%s)", parameters).fetchone() == (None,)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with intake.connect() as conn:
            conn.execute("DELETE FROM sova_order_intake.run_totals")

    with psycopg.connect(postgres_database[0]) as admin:
        assert admin.execute("SELECT total FROM sova_order_intake.run_totals WHERE tenant_id=%s AND run_id=%s",
                             parameters).fetchone() == (4096,)
        with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="different intake scope"), admin.transaction():
            admin.execute("UPDATE sova_order_intake.orders SET run_id='changed' WHERE tenant_id=%s AND run_id=%s",
                          parameters)
        admin.execute("DELETE FROM sova_order_intake.orders WHERE tenant_id=%s AND run_id=%s AND idempotency_key=%s",
                      (*parameters, "order-2"))
    assert intake.accept(OrderIntent("bounded", "buyer", "order-4097", "1.00"))["state"] == "accepted"
    with psycopg.connect(postgres_database[0]) as admin:
        admin.execute("DELETE FROM sova_order_intake.run_roles WHERE role_name=%s", (role,))
    with intake.connect() as conn:
        assert conn.execute("SELECT sova_order_intake.registered_total(%s,%s)", parameters).fetchone() == (None,)


def test_registered_intake_duty_cannot_change_or_be_overridden_by_an_insert_grant(intake_roles, postgres_database):
    tenant, run = "intake-duties", uuid4().hex
    intake, intake_role = intake_roles(tenant, run)
    observer, observer_role = intake_roles(tenant, run, observe_only=True)
    dispatcher, dispatcher_role = intake_roles(tenant, run, dispatch=True)
    with psycopg.connect(postgres_database[0], autocommit=True) as admin:
        for role, dispatch, observe_only in ((intake_role, False, False), (observer_role, False, True),
                                             (dispatcher_role, True, False)):
            bind_order_intake_role(admin, role, tenant=tenant, run=run, dispatch=dispatch, observe_only=observe_only)
        for role, dispatch, observe_only in ((intake_role, False, True), (observer_role, False, False),
                                             (dispatcher_role, False, False)):
            with pytest.raises(ContractError, match="another scope or duty"):
                bind_order_intake_role(admin, role, tenant=tenant, run=run, dispatch=dispatch, observe_only=observe_only)
        admin.execute(sql.SQL("GRANT INSERT (tenant_id,run_id,customer,idempotency_key,amount,expires_at) "
                              "ON sova_order_intake.orders TO {}").format(sql.Identifier(observer_role)))

    assert intake.admission_ready()
    assert dispatcher.dispatch_ready()
    assert not observer.admission_ready()
    receipt = intake.accept(OrderIntent("test", "buyer", "original", "2.00"))
    assert observer.status(UUID(hex=receipt["acceptance_id"]), "buyer") == receipt
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        observer.accept(OrderIntent("test", "buyer", "overridden", "2.00"))
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="row-level security"), observer.connect() as conn:
        conn.execute("""INSERT INTO sova_order_intake.orders (tenant_id,run_id,customer,idempotency_key,amount,expires_at)
                        VALUES (%s,%s,'buyer','direct',2,clock_timestamp()+interval '1 minute')""", (tenant, run))


def test_role_bound_durable_intake_claim_skips_deferred_and_expired_orders(intake_roles, postgres_database):
    tenant, run = "claim-readiness", uuid4().hex
    intake, _ = intake_roles(tenant, run)
    dispatch, _ = intake_roles(tenant, run, dispatch=True)
    peer, _ = intake_roles(tenant, run, dispatch=True)
    ids = {
        key: UUID(intake.accept(OrderIntent("test", "buyer", key, "1.00"))["acceptance_id"])
        for key in ("retry-first", "expired", "deferred")
    }
    original = dispatch.claim()
    assert original.acceptance_id == ids["retry-first"]
    with psycopg.connect(postgres_database[0], autocommit=True) as admin:
        admin.execute("""UPDATE sova_order_intake.orders SET ready_at=clock_timestamp()+interval '1 hour'
                         WHERE tenant_id=%s AND run_id=%s AND acceptance_id=%s""", (tenant, run, ids["deferred"]))
        admin.execute("""UPDATE sova_order_intake.orders SET accepted_at=clock_timestamp()-interval '5 minutes',
                             expires_at=clock_timestamp()-interval '1 minute'
                         WHERE tenant_id=%s AND run_id=%s AND acceptance_id=%s""", (tenant, run, ids["expired"]))
        assert peer.claim() is None
        admin.execute("""UPDATE sova_order_intake.orders SET lease_until=clock_timestamp()-interval '1 minute'
                         WHERE tenant_id=%s AND run_id=%s AND acceptance_id=%s""", (tenant, run, ids["retry-first"]))
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda store: store.claim(), (dispatch, peer)))
    replacement, = [lease for lease in claims if lease is not None]
    assert replacement.acceptance_id == original.acceptance_id
    assert replacement.attempt == 2
    assert replacement.token != original.token
    assert not dispatch.allows_submission(original)
    with pytest.raises(IntakeLeaseLost):
        dispatch.settle(original, review_required=True)
    assert peer.allows_submission(replacement)
    peer.settle(replacement, review_required=True)
    assert dispatch.claim() is None


def test_role_bound_durable_intake_rejects_new_orders_with_disabled_counter(intake_roles, postgres_database):
    intake, _ = intake_roles("orders", uuid4().hex)
    existing = OrderIntent("existing", "buyer", "before-disable", "1.00")
    receipt = intake.accept(existing)
    assert intake.admission_ready()
    with psycopg.connect(postgres_database[0], autocommit=True) as admin:
        admin.execute("ALTER TABLE sova_order_intake.orders DISABLE TRIGGER order_intake_count_rows")
        try:
            assert not intake.admission_ready()
            assert intake.accept(existing) == receipt
            with pytest.raises(ContractError, match="capacity"):
                intake.accept(OrderIntent("blocked", "buyer", "disabled-counter", "1.00"))
        finally:
            admin.execute("ALTER TABLE sova_order_intake.orders ENABLE TRIGGER order_intake_count_rows")
    assert intake.admission_ready()
    assert intake.accept(OrderIntent("restored", "buyer", "after-restoration", "1.00"))["state"] == "accepted"


def test_status_batch_returns_only_scoped_orders_and_observes_revocation(intake_roles, postgres_database):
    run = uuid4().hex
    store, role = intake_roles("orders", run, pool_connections=1, status_pool_connections=1)
    foreign, _ = intake_roles("foreign", run)
    first = store.accept(OrderIntent("test", "buyer", "first", "1"))
    second = store.accept(OrderIntent("test", "buyer", "second", "2"))
    other_customer = store.accept(OrderIntent("test", "other", "third", "3"))
    other_tenant = foreign.accept(OrderIntent("test", "buyer", "fourth", "4"))
    token = "a" * 32
    app = order_gateway(
        "https://active.example.test", ca_file=ssl.get_default_verify_paths().cafile, bearer_token="b" * 32,
        tenant="orders", run=run, intake=store, client_token=token, client_customer="buyer",
    )
    headers = {"authorization": "Bearer " + token, "x-qualification-tenant": "orders",
               "x-qualification-run": run, "x-order-customer": "buyer"}
    keys = [row["acceptance_id"] for row in (second, other_customer, other_tenant, first)] + [uuid4().hex]
    body = {"acceptance_ids": keys}
    endpoint = "/order-intake/status"
    with TestClient(app) as client:
        response = client.post(endpoint, json=body, headers=headers)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert response.headers["retry-after"] == "1"
        assert response.json() == {"orders": [second, first]}
        assert client.get("/order-intake/" + keys[2], headers=headers).status_code == 404
        for invalid in ([], [keys[0], keys[0]], [None], [keys[0].upper()], [uuid4().hex for _ in range(33)]):
            assert client.post(endpoint, json={"acceptance_ids": invalid}, headers=headers).status_code == 422
        assert client.post(endpoint, json=body, headers=headers | {"authorization": "Bearer " + "b" * 32}
                           ).status_code == 401
        assert client.post(endpoint, json=body, headers=headers | {"x-qualification-run": "other"}).status_code == 403
        assert client.post(endpoint, json=body, headers=list(headers.items()) + [("x-order-customer", "other")]
                           ).status_code == 422
        other_headers = headers | {"x-order-customer": "other"}
        assert client.post(endpoint, json=body, headers=other_headers).status_code == 403
        assert client.get("/order-intake/" + keys[1], headers=other_headers).status_code == 403
        assert client.post("/order-intake", json={"customer": "other", "amount": "5"},
                           headers=headers | {"idempotency-key": "forbidden"}).status_code == 403
        assert client.get("/orders", params={"customer": "other", "idempotency_key": "third"},
                          headers=headers).status_code == 403
        with psycopg.connect(postgres_database[0]) as admin:
            admin.execute("DELETE FROM sova_order_intake.run_roles WHERE role_name=%s", (role,))
        assert client.post(endpoint, json=body, headers=headers).json() == {"orders": []}


def test_intake_and_dispatch_preserve_transaction_contract_with_conflicting_role_defaults(
        intake_roles, postgres_database):
    run = uuid4().hex
    intake, writer = intake_roles("order-database-defaults", run)
    dispatch, worker = intake_roles("order-database-defaults", run, dispatch=True)
    with psycopg.connect(postgres_database[0], autocommit=True) as admin:
        for role in (writer, worker):
            for config in ("default_transaction_isolation='repeatable read'", "default_transaction_read_only=on",
                           "synchronous_commit=off"):
                admin.execute(sql.SQL("ALTER ROLE {} SET " + config).format(sql.Identifier(role)))

    with intake.connect() as conn:
        assert conn.execute("""SELECT current_setting('transaction_isolation'),
            current_setting('transaction_read_only'),current_setting('synchronous_commit')""").fetchone() == (
            "repeatable read", "on", "off",
        )

    order = OrderIntent("test", "buyer", "unique", "17.43")
    with ThreadPoolExecutor(max_workers=4) as pool:
        admissions = list(pool.map(intake.accept, (order,) * 4))
    assert len({row["acceptance_id"] for row in admissions}) == 1
    assert admissions == [admissions[0]] * 4
    lease = dispatch.claim()
    assert lease is not None and dispatch.allows_submission(lease)
    dispatch.settle(lease, review_required=True)
    assert intake.status(lease.acceptance_id, order.customer)["state"] == "review"
    assert dispatch.claim() is None


def stop_dispatcher(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=6)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=6)


def tls_material(tmp_path, *, peer_hostname=None):
    certificates(tmp_path, peer_hostname=peer_hostname)
    ca = str(tmp_path / "ca.pem")
    cert, key = (tmp_path / "server" / name for name in ("server.pem", "server-key.pem"))
    return ca, cert, key


def test_http_accepts_while_postgres_source_is_fenced_and_finishes_on_target(
        postgres_database, http_business, intake_roles, tmp_path, request):
    b = http_business
    handoff, journal, route = prepare(postgres_database, b, tmp_path)
    request.addfinalizer(journal.close)
    tenant, run = journal.scope["tenant_id"], journal.scope["run_id"]
    intake, _ = intake_roles(tenant, run)
    dispatch, _ = intake_roles(tenant, run, dispatch=True)
    ca, cert, key = tls_material(tmp_path)
    upstream_token, client_token = uuid4().hex, uuid4().hex
    headers = {"authorization": "Bearer " + client_token, "x-qualification-tenant": tenant,
               "x-qualification-run": run, "idempotency-key": "during", "x-order-customer": "intake-test"}
    base = {"customer": "intake-test", "amount": "26.01"}
    states = {b["names"]["src"]: "source", b["names"]["tgt"]: "target"}

    async def tick(origin):
        async with httpx.AsyncClient(verify=ssl.create_default_context(cafile=ca), trust_env=False) as client:
            return await OrderIntakeDispatcher(dispatch, origin, bearer_token=upstream_token, client=client).tick()

    with serve(application(b, route, journal.scope, upstream_token, database_sides=states),
               certificate=cert, key=key) as origin:
        app = order_gateway(origin, ca_file=ca, bearer_token=upstream_token, tenant=tenant, run=run,
                            client_token=client_token, intake=intake)
        with serve(app, certificate=cert, key=key, lifespan=True) as entry:
            with httpx.Client(verify=ssl.create_default_context(cafile=ca), trust_env=False) as client:
                locations = []

                def while_fenced(kind):
                    if kind != "copy_content":
                        return
                    assert client.post(entry + "/order-intake", headers={**headers, "x-qualification-run": "wrong"},
                                       json=base).status_code == 403
                    assert client.post(entry + "/order-intake", headers={**headers, "authorization": "Bearer " + upstream_token},
                                       json=base).status_code == 401
                    accepted = client.post(entry + "/order-intake", headers=headers, json=base)
                    assert accepted.status_code == 202 and "receipt" not in accepted.json()
                    locations.append(accepted.headers["location"])
                    assert asyncio.run(tick(origin)) == "deferred"
                    assert client.get(entry + locations[-1], headers=headers).json()["state"] == "accepted"

                migrate(postgres_database, handoff, b, route, before=while_fenced)
                assert len(locations) == 1
                deadline = time.monotonic() + 20
                outcomes = []
                while time.monotonic() < deadline:
                    outcomes.append(asyncio.run(tick(origin)))
                    if outcomes[-1] in ("confirmed", "review"):
                        break
                    time.sleep(.1)
                final = client.get(entry + locations[0], headers=headers).json()
                assert final["state"] == "confirmed" and final["served_by"] == "target", (outcomes, final["state"])
                assert final["receipt"]["amount"] == "26.01"
                retry = client.post(entry + "/order-intake", headers=headers, json=base)
                assert retry.status_code == 200 and retry.json() == final
    with b["connect"](b["names"]["tgt"]) as db:
        assert db.execute("SELECT count(*) FROM orders WHERE customer='intake-test' AND idempotency_key='during'").fetchone() == (1,)


def test_restart_recovers_the_actual_order_without_repeating_the_post(
        http_business, intake_roles, tmp_path):
    b = http_business
    tenant, run = "orders", uuid4().hex
    intake, _ = intake_roles(tenant, run)
    dispatch, _ = intake_roles(tenant, run, dispatch=True)
    token = uuid4().hex
    src = b["names"]["src"]
    ca, cert, key = tls_material(tmp_path)
    first = intake.accept(OrderIntent("test", "restart", "paid", "18.29"))
    claimed = dispatch.claim(lease_seconds=1)
    assert not dispatch.allows_submission(claimed)
    scope = {"tenant_id": tenant, "run_id": run}
    writes = []
    app = application(b, Route(src), scope, token, database_sides={src: "source"}, after_commit=writes.append)
    headers = {"authorization": "Bearer " + token, "x-qualification-tenant": tenant,
               "x-qualification-run": run, "idempotency-key": "paid"}

    async def recover(origin):
        async with httpx.AsyncClient(verify=ssl.create_default_context(cafile=ca), trust_env=False) as client:
            return await OrderIntakeDispatcher(dispatch, origin, bearer_token=token, client=client).tick()

    with serve(app, certificate=cert, key=key) as origin:
        with httpx.Client(verify=ssl.create_default_context(cafile=ca), trust_env=False) as client:
            response = client.post(origin + "/orders", headers=headers, json={"customer": "restart", "amount": "18.29"})
            assert response.status_code == 200
        time.sleep(1.05)  # The process died after the POST and left the claim unacknowledged.
        with pytest.raises(IntakeLeaseLost):
            dispatch.settle(claimed, receipt=response.json(), served_by="source")
        assert asyncio.run(recover(origin)) == "confirmed"
    result = intake.status(UUID(hex=first["acceptance_id"]), "restart")
    assert result["receipt"] == response.json() and result["served_by"] == "source"
    assert len(writes) == 1


@pytest.mark.parametrize("window, dispatch_outcome, stored_state", [
    (8, "review", "review"), (120, "deferred", "accepted"),
])
def test_retry_near_intake_deadline_reports_the_committed_state(
        intake_roles, tmp_path, window, dispatch_outcome, stored_state):
    tenant, run = "orders", uuid4().hex
    intake, _ = intake_roles(tenant, run, window=window)
    dispatch, _ = intake_roles(tenant, run, window=window, dispatch=True)
    accepted = intake.accept(OrderIntent("deadline", "buyer", "one", "18.29"))
    calls = []
    app = FastAPI()

    @app.get("/orders")
    async def deferred():
        calls.append("lookup")
        return Response(status_code=503, headers={"retry-after": "10"})

    ca, certificate, key = tls_material(tmp_path)
    with serve(app, certificate=certificate, key=key) as origin:
        async def check():
            async with httpx.AsyncClient(verify=ssl.create_default_context(cafile=ca), trust_env=False) as client:
                return await OrderIntakeDispatcher(dispatch, origin, bearer_token=uuid4().hex, client=client).tick()

        assert asyncio.run(check()) == dispatch_outcome
    assert calls == ["lookup"]
    assert intake.status(UUID(hex=accepted["acceptance_id"]), "buyer")["state"] == stored_state


def committed_orders(business, customer):
    with business["connect"](business["names"]["tgt"]) as db:
        rows = db.execute("""SELECT o.idempotency_key, o.id, o.amount, w.state, r.result FROM orders o
            LEFT JOIN work_items w ON o.id=w.order_id LEFT JOIN idempotency_results r USING (customer,idempotency_key)
            WHERE o.customer=%s""", (customer,)).fetchall()
        results = db.execute("SELECT idempotency_key FROM idempotency_results WHERE customer=%s", (customer,)).fetchall()
    assert len(rows) == len(results) == len({key for key, *_ in rows})
    assert {key for key, *_ in rows} == {key for (key,) in results}
    assert all(state == "done" and result == "confirmed" for _, _, _, state, result in rows)
    return {key: (order_id, amount) for key, order_id, amount, _, _ in rows}


def partitioned_client_evidence(events_dir, *, scope, business, partitions, count):
    journal = {"scope": scope, "requests": [], "attempts": [], "outcomes": [], "offers": [], "uploads": []}
    for shard in range(partitions):
        with closing(RequestJournal(events_dir / f"client-{shard}.sqlite")) as part:
            snapshot = part.snapshot()
        expected = {f"cutover-{index:03d}" for index in range(shard, count, partitions)}
        assert snapshot["scope"] == scope and {row["request_id"] for row in snapshot["requests"]} == expected
        for field in ("requests", "attempts", "outcomes", "offers", "uploads"):
            journal[field].extend(snapshot[field])
    assert len(journal["requests"]) == count

    destination = business["names"]["tgt"]
    role = "intake_evidence_" + uuid4().hex
    login = sql.Identifier(role)
    password = uuid4().hex + uuid4().hex
    with business["connect"](destination) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(login, sql.Literal(password)))
        admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(destination), login))
        admin.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(login))
        admin.execute(sql.SQL("GRANT SELECT ON orders,work_items,idempotency_results TO {}").format(login))
    try:
        def connect_reader():
            return psycopg.connect(business["admin_dsns"][destination], dbname=destination,
                                   user=role, password=password)

        database = observe_order_snapshot(journal, connect_reader)
    finally:
        with business["connect"](destination) as admin:
            admin.execute(sql.SQL("DROP OWNED BY {}").format(login))
            admin.execute(sql.SQL("DROP ROLE {}").format(login))
    report = reconcile(journal, database)
    return journal, database, report


@pytest.mark.parametrize("independent", [False, True], ids=["offline-single-server", "logical-independent-servers"])
def test_fixed_rate_admission_and_completion_across_one_planned_cutover(
        postgres_database, intake_roles, tmp_path, request, independent):
    program_gate = os.environ.get("SOVA_TEST_INTAKE_PROGRAM_GATE") == "1"
    cloud_source = cloud_target = None
    if cloud_pair := os.environ.get("SOVA_TEST_INTAKE_CLOUD_PAIR"):
        from qualification_workspace_cloud import read_workspace_cloud_peer, require_workspace_cloud_pair

        assert cloud_pair == "1" and independent and program_gate
        cloud_source = read_workspace_cloud_peer(os.environ["SOVA_TEST_WORKSPACE_CLOUD_SOURCE"], "source")
        cloud_target = read_workspace_cloud_peer(os.environ["SOVA_TEST_WORKSPACE_CLOUD_TARGET"], "target")
        require_workspace_cloud_pair(cloud_source, cloud_target)
        assert "replication_dsn" in cloud_source and "subscription_dsn" in cloud_target
    b = (independent_business(postgres_database[0], cloud_source=cloud_source, cloud_target=cloud_target)
         if independent else request.getfixturevalue("http_business"))
    strategy = "snapshot-cdc" if independent else "offline-copy"
    use_admin_pool = independent and os.environ.get("SOVA_TEST_INTAKE_ADMIN_POOL") == "1"
    admin_pool = ReusedConnections(b["connect"]) if use_admin_pool else None
    admin_lock = Lock()
    admin_leases = 0

    def lease_admin(database):
        nonlocal admin_leases
        with admin_lock:
            admin_leases += 1
        return admin_pool(database)

    if admin_pool is not None:
        request.addfinalizer(admin_pool.close)
    # Match the deployed administrative factory. Writer, verifier and publisher
    # connections continue to use their original separate identities.
    worker_business = b | {"connect": lease_admin} if admin_pool is not None else b
    use_control_pool = independent and not program_gate and os.environ.get("SOVA_TEST_INTAKE_CONTROL_POOL") == "1"
    connect = None
    if use_control_pool:
        control_dsn, control_role = postgres_database
        control = ReusedConnections(lambda _: psycopg.connect(control_dsn, user=control_role))
        request.addfinalizer(control.close)
        def connect():
            return control("control")
    profile = os.environ.get("SOVA_TEST_INTAKE_LOAD_PROFILE", "baseline")
    count, interval = INTAKE_LOAD_PROFILES[profile]
    capture_client = os.environ.get("SOVA_TEST_CAPTURE_INTAKE_CLIENT_EVIDENCE") == "1"
    offload_journal = os.environ.get("SOVA_TEST_OFFLOAD_INTAKE_JOURNAL") == "1"
    offer_dispatch = os.environ.get("SOVA_TEST_INTAKE_OFFER_DISPATCH") or None
    measure_journal_worker = os.environ.get("SOVA_TEST_MEASURE_INTAKE_JOURNAL_WORKER") == "1"
    exclusive_wal = os.environ.get("SOVA_TEST_EXCLUSIVE_INTAKE_WAL") == "1"
    page_bytes = os.environ.get("SOVA_TEST_INTAKE_WAL_PAGE_BYTES")
    wal_page_bytes = int(page_bytes) if page_bytes else None
    defer_wal_checkpoint = os.environ.get("SOVA_TEST_DEFER_INTAKE_WAL_CHECKPOINT") == "1"
    batch_status = os.environ.get("SOVA_TEST_BATCH_INTAKE_STATUS") == "1"
    status_start_delay_ms = int(os.environ.get("SOVA_TEST_INTAKE_STATUS_START_DELAY_MS", "0"))
    status_batch_wait = os.environ.get("SOVA_TEST_INTAKE_STATUS_BATCH_WAIT_MS")
    status_batch_wait_ms = int(status_batch_wait) if status_batch_wait else None
    use_intake_pool = independent and os.environ.get("SOVA_TEST_INTAKE_STORE_POOL") == "1"
    split_status = use_intake_pool and os.environ.get("SOVA_TEST_SPLIT_STATUS_POOL") == "1"
    separate_gateway = independent and os.environ.get("SOVA_TEST_INDEPENDENT_INTAKE_GATEWAY") == "1"
    separate_dispatchers = independent and os.environ.get("SOVA_TEST_INDEPENDENT_DISPATCHERS") == "1"
    separate_client = separate_dispatchers and os.environ.get("SOVA_TEST_INDEPENDENT_INTAKE_CLIENT") == "1"
    prewarm_writers = separate_client and os.environ.get("SOVA_TEST_PREWARM_INTAKE_WRITERS") == "1"
    prewarm_writer_pool = os.environ.get("SOVA_TEST_PREWARM_INTAKE_WRITER_POOL") == "1"
    writer_keepalive = int(os.environ.get("SOVA_TEST_INTAKE_WRITER_KEEPALIVE_SECONDS", "5"))
    assert writer_keepalive == 5 or (separate_gateway and prewarm_writer_pool and 6 <= writer_keepalive <= 60)
    gateway_keepalive = writer_keepalive + 5 if writer_keepalive != 5 else 5
    single_writer_connection = os.environ.get("SOVA_TEST_SINGLE_INTAKE_WRITER_CONNECTION") == "1"
    slots = os.environ.get("SOVA_TEST_INTAKE_WRITER_SLOTS")
    writer_slots = int(slots) if slots else None
    clients = os.environ.get("SOVA_TEST_INTAKE_CLIENT_PROCESSES")
    if clients is None:
        clients = "2" if os.environ.get("SOVA_TEST_PARALLEL_INTAKE_CLIENTS") == "1" else "1"
    if clients not in ("1", "2", "4"):
        pytest.fail("An exact bound on independent client processes is required")
    client_count = int(clients) if separate_client else 1
    assert separate_client or not single_writer_connection
    assert writer_slots is None or (separate_client and capture_client and not single_writer_connection
                                    and 1 <= writer_slots <= 16 // client_count)
    writer_connection_limit = writer_slots or (1 if single_writer_connection else 16 // client_count)
    edge_protocol = os.environ.get("SOVA_TEST_INTAKE_EDGE_PROTOCOL") or None
    if edge_protocol is not None:
        assert separate_gateway and capture_client and prewarm_writers and not prewarm_writer_pool and writer_slots
        writer_connection_limit = 1
    assert not prewarm_writer_pool or (capture_client and prewarm_writers and writer_connection_limit > 1)
    linux_image = os.environ.get("SOVA_TEST_INTAKE_LINUX_IMAGE") if independent else None
    reserved_cpus = os.environ.get("SOVA_TEST_INTAKE_RESERVED_CLIENT_CPUS")
    journal_reservation = os.environ.get("SOVA_TEST_INTAKE_RESERVED_JOURNAL_CPU")
    journal_cpu = int(journal_reservation) if journal_reservation is not None else None
    pin_journal_to_client = os.environ.get("SOVA_TEST_INTAKE_PIN_JOURNAL_TO_CLIENT") == "1"
    assert journal_cpu is None or (reserved_cpus is not None and offload_journal)
    assert not pin_journal_to_client or (journal_cpu is None and reserved_cpus is not None and offload_journal)
    native_cpus = []
    registered_affinity = None
    if reserved_cpus is not None:
        assert separate_client and sys.platform == "linux" and not linux_image
        native_cpus = [int(cpu) for cpu in reserved_cpus.split(",")]
        assert native_cpus == sorted(set(native_cpus)) and 1 <= len(native_cpus) <= client_count
        registered_affinity = {"server": sorted(os.sched_getaffinity(0)),
                               "clients": [[native_cpus[shard % len(native_cpus)]] for shard in range(client_count)]}
        if offload_journal:
            if journal_cpu is not None:
                assert journal_cpu >= 0 and journal_cpu not in (*native_cpus, *registered_affinity["server"])
            if pin_journal_to_client:
                assert len(native_cpus) == client_count
                registered_affinity["journal_workers"] = registered_affinity["clients"]
            else:
                registered_affinity["journal_workers"] = [registered_affinity["server"] if journal_cpu is None
                                                          else [journal_cpu]] * client_count
    if capture_client and (not separate_client or linux_image or not independent):
        pytest.fail("Intake client evidence requires native independent clients and databases")
    if offload_journal and not capture_client:
        pytest.fail("Intake journal worker requires captured client evidence")
    if offer_dispatch is not None and (
            offer_dispatch not in ("queued", "eager") or sys.version_info < (3, 14) or not offload_journal
            or not program_gate or cloud_pair):
        pytest.fail("Explicit offer dispatch requires signed local intake with Python 3.14 and a journal worker")
    dispatch_profile = ({"offer_dispatch": offer_dispatch, "client_python_version": python_version()}
                        if offer_dispatch is not None else {})
    assert not measure_journal_worker or (offload_journal and sys.platform == "linux")
    if defer_wal_checkpoint and not exclusive_wal:
        pytest.fail("Deferred checkpointing requires a dedicated WAL journal")
    workload = {"profile": profile, "requests": count, "interval_ns": round(interval * 1_000_000_000),
                "customer": "load-test", "amount": "12.34"}
    client_journal_modes, client_wal_states = [], []
    if capture_client:
        workload["execution"] = {**dispatch_profile, "client_processes": client_count, "prewarm_writers": prewarm_writers,
                                 "batch_status": batch_status, "status_start_delay_ms": status_start_delay_ms,
                                 "split_status_pool": split_status, "independent_gateway": separate_gateway,
                                 "native_cpu_affinity": registered_affinity}
        if single_writer_connection or prewarm_writer_pool or writer_slots is not None:
            workload["execution"]["writer_connection_limit"] = writer_connection_limit
        if writer_slots is not None:
            workload["execution"]["writer_slots"] = writer_slots
        if edge_protocol is not None:
            workload["execution"]["writer_edge_protocol"] = edge_protocol
            workload["execution"]["edge_sha256"] = os.environ["SOVA_TEST_INTAKE_EDGE_SHA256"]
            workload["execution"]["edge_http2_requirements_sha256"] = os.environ["SOVA_TEST_INTAKE_EDGE_HTTP2_REQUIREMENTS_SHA256"]
        if prewarm_writer_pool:
            workload["execution"]["prewarm_writer_pool"] = True
        if writer_keepalive != 5:
            workload["execution"]["writer_keepalive_seconds"] = writer_keepalive
            workload["execution"]["gateway_keepalive_seconds"] = gateway_keepalive
        if status_batch_wait_ms is not None:
            workload["execution"]["status_batch_wait_ms"] = status_batch_wait_ms
        if offload_journal:
            workload["execution"]["offload_journal"] = True
        if measure_journal_worker:
            workload["execution"]["measure_journal_worker"] = True
        if defer_wal_checkpoint:
            workload["execution"]["defer_wal_checkpoint"] = True
    if exclusive_wal:
        assert capture_client
        workload["journal_mode"] = "exclusive-wal"
    if wal_page_bytes is not None:
        assert exclusive_wal
        workload["journal_wal_page_bytes"] = wal_page_bytes
    workload_digest = sha256(json.dumps(workload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    budgets = example_service_contract().document["spec"]["availability"]
    if program_gate:
        from qualification_intake_program import prepare_intake_program

        assert capture_client and independent
        interval_us, remainder_ns = divmod(workload["interval_ns"], 1000)
        assert remainder_ns == 0
        contract_profile = {"sha256": workload_digest, "scheduled_requests": count,
                            "max_first_upload_delay_us": interval_us,
                            "offer_schedule": {"interval_us": interval_us, "client_processes": client_count}}
        handoff = prepare_intake_program(postgres_database, worker_business, tmp_path, contract_profile, budgets)
        handoff["business_admin_pool"] = admin_pool
        operation, route = handoff["plan"].plan_id, handoff["route"]
        reference = handoff["program_gate"][2]
        run = reference.run_id
        lifecycle = PostgresLifecycleRepository(handoff["connect"], tenant_id=handoff["tenant"])
    else:
        handoff = admitted_handoff(postgres_database, datetime.now(UTC) - timedelta(seconds=1),
                                   adjust=local_budgets, strategy=strategy, connection_factory=connect)
        operation, route = "fixed-rate-order-handoff", Route(b["names"]["src"])
        run = uuid4().hex
        lifecycle = handoff["lifecycle"]
    tenant = handoff["tenant"]
    scope = {"tenant_id": tenant, "run_id": run}
    capacity, completion_window = count + 40, 240
    writer_connections = 4 if split_status else 8
    intake, intake_role = intake_roles(tenant, run, capacity=capacity, window=completion_window,
                            pool_connections=writer_connections if use_intake_pool and not separate_gateway else 0,
                            status_pool_connections=4 if split_status and not separate_gateway else 0)
    dispatch, dispatch_role = intake_roles(tenant, run, dispatch=True, capacity=capacity, window=completion_window)
    if program_gate:
        from qualification_intake_cli import prepare_receipt_registration
        from qualification_intake_program import allow_intake_witness

        _, role = intake_roles(tenant, run, observe_only=True, capacity=capacity, window=completion_window)
        allow_intake_witness(postgres_database[0], role)
        registration = prepare_receipt_registration(tmp_path, request, postgres_database, b, handoff, role)
    ca, cert, key = tls_material(tmp_path, peer_hostname="host.docker.internal" if linux_image else None)
    browser_token, service_token = uuid4().hex, uuid4().hex
    headers = {"authorization": "Bearer " + browser_token, "x-qualification-tenant": tenant,
               "x-qualification-run": run, "x-order-customer": "load-test"}
    states = {b["names"]["src"]: "source", b["names"]["tgt"]: "target"}
    tls = ssl.create_default_context(cafile=ca)
    before_cutover, fenced, accepted_under_fence = Event(), Event(), Event()
    events_dir = tmp_path / "offered-load"
    linux_owner = os.environ.get("SOVA_TEST_INTAKE_LINUX_OWNER") if linux_image else None
    if linux_image and (not separate_client or not linux_owner):
        pytest.fail("Owned Linux intake requires the independent client harness and owner binding")
    if separate_client:
        events_dir.mkdir(mode=0o700)
    if linux_image:
        copyfile(ca, events_dir / "intake-ca.pem")
    linux_clock_evidence = None
    linux_cpu_evidence = []
    native_affinity = None

    def wait_for_fenced_order():
        fenced.set()
        if separate_client:
            (events_dir / "fenced").touch()
        assert accepted_under_fence.wait(12), "No independent durable receipt while the old writer was fenced"

    def while_fenced(step):
        if step == ("apply_final_changes" if independent else "copy_content"):
            wait_for_fenced_order()

    def cutover():
        assert before_cutover.wait(20), "No source order completed before the cutover"
        if program_gate:
            from qualification_intake_program import route_intake_program

            return route_intake_program(handoff, registration, wait_for_fenced_order=wait_for_fenced_order)
        return migrate(postgres_database, handoff, worker_business, route, before=while_fenced,
                       cdc=independent, operation=operation)

    async def observe_users(entry, origin):
        async with httpx.AsyncClient(verify=tls, trust_env=False, timeout=2) as upstream:
            dispatcher = OrderIntakeDispatcher(dispatch, origin, bearer_token=service_token, client=upstream)

            async def dispatch_orders():
                while True:
                    result = await dispatcher.tick()
                    if result == "confirmed":
                        before_cutover.set()
                    if result in (None, "lease_lost"):
                        await asyncio.sleep(.2)

            def accepted():
                if fenced.is_set() and route.get() == b["names"]["src"]:
                    accepted_under_fence.set()

            def confirmed(report):
                if separate_dispatchers and report.get("served_by") == "source":
                    before_cutover.set()

            running = None if separate_dispatchers else asyncio.create_task(dispatch_orders())
            try:
                return await observe_intake(entry, tls=tls, headers=headers, count=count, interval=interval,
                                            accepted=accepted, confirmed=confirmed, batch_status=batch_status,
                                            status_start_delay_ms=status_start_delay_ms, status_batch_wait_ms=status_batch_wait_ms)
            finally:
                if running is not None:
                    running.cancel()
                    try:
                        await running
                    except asyncio.CancelledError:
                        pass

    def observe_independent_client(entry, cutover_future):
        nonlocal linux_clock_evidence, native_affinity
        body = {"entry": entry, "ca_file": ca, "headers": headers, "count": count,
                "interval": interval, "events_directory": str(events_dir), "batch_status": batch_status,
                "prewarm_writer": prewarm_writers, "single_writer_connection": single_writer_connection,
                "status_start_delay_ms": status_start_delay_ms}
        if status_batch_wait_ms is not None:
            body["status_batch_wait_ms"] = status_batch_wait_ms
        if writer_slots is not None:
            body["writer_slots"] = writer_slots
        if edge_protocol is not None:
            body["edge_protocol"] = edge_protocol
        if offer_dispatch is not None:
            body["offer_dispatch"] = offer_dispatch
        if prewarm_writer_pool:
            body["prewarm_writer_pool"] = True
        if writer_keepalive != 5:
            body["writer_keepalive_seconds"] = writer_keepalive
        if capture_client:
            body["journal_profile_digest"] = workload_digest
            body["exclusive_journal_wal"] = exclusive_wal
            if wal_page_bytes is not None:
                body["journal_wal_page_bytes"] = wal_page_bytes
            if defer_wal_checkpoint:
                body["defer_wal_checkpoint"] = True
            if offload_journal:
                body["offload_journal"] = True
            if measure_journal_worker:
                body["measure_journal_worker"] = True
        root = Path(__file__).resolve().parents[2]
        local_command = [sys.executable, str(root / "tests/qualification_intake_client.py")]
        if linux_image:
            body = linux_client_input(body)
            security = Path(os.environ["SOVA_TEST_INTAKE_LINUX_SECURITY_SOURCE"])
        children = []
        with ExitStack() as clients:
            if linux_image:
                clients.callback(remove_owned_intake_load, linux_owner)
            for shard in range(client_count):
                output_file = events_dir / f"client-{shard}.json"
                output = clients.enter_context(output_file.open("w"))
                log = clients.enter_context((events_dir / f"client-{shard}.log").open("w"))
                command = (client_command(owner=linux_owner, image=linux_image, shard=shard,
                                          directory=events_dir, repo=root, security=security)
                           if linux_image else local_command)
                proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=output, stderr=log, text=True)
                clients.callback(stop_dispatcher, proc)
                children.append((proc, output_file))
                request = body | {"shard": shard, "client_count": client_count}
                if native_cpus:
                    request["reserved_native_cpu"] = native_cpus[shard % len(native_cpus)]
                if pin_journal_to_client:
                    request["reserved_journal_cpu"] = request["reserved_native_cpu"]
                elif journal_cpu is not None:
                    request["reserved_journal_cpu"] = journal_cpu
                proc.stdin.write(json.dumps(request))
                proc.stdin.close()
            readiness = time.monotonic() + (12 if linux_image else 8)
            ready_files = [events_dir / f"client-{shard}.ready" for shard in range(client_count)]
            while not all(ready.exists() for ready in ready_files):
                if time.monotonic() >= readiness or any(proc.poll() is not None for proc, _ in children):
                    raise RuntimeError("An independent intake client did not become ready")
                time.sleep(.025)
            def release(name, start):
                staged = events_dir / (name + ".tmp")
                staged.write_text(str(start))
                staged.replace(events_dir / name)

            if linux_image:
                domains = clock_domains(ready_files)
                before_offsets = client_clock_offsets(events_dir, client_count, "before")
                host_start = time.monotonic_ns() + 1_000_000_000
                for shard, (low, high) in enumerate(before_offsets):
                    release(f"start-{shard}.monotonic", (host_start + (low + high) // 2) / 1e9)
            else:
                if native_cpus:
                    native_affinity = {"server": sorted(os.sched_getaffinity(0)), "clients": [
                        json.loads(ready.read_text()) for ready in ready_files
                    ]}
                release("start.monotonic", time.monotonic() + .25)
            deadline = time.monotonic() + interval * count + 122
            while any(proc.poll() is None for proc, _ in children):
                if cutover_future.done():
                    cutover_future.result()
                if (events_dir / "source-confirmed").exists():
                    before_cutover.set()
                if (events_dir / "accepted-while-fenced").exists() and route.get() == b["names"]["src"]:
                    accepted_under_fence.set()
                if linux_image and linux_clock_evidence is None and all(
                        (events_dir / f"client-{shard}.work-complete").exists() for shard in range(client_count)):
                    after_offsets = client_clock_offsets(events_dir, client_count, "after")
                    linux_clock_evidence = measured_clock_bounds(before_offsets, after_offsets, domains=domains)
                    (events_dir / "clock-finished").touch(exist_ok=False)
                if time.monotonic() >= deadline:
                    raise TimeoutError("An independent intake client exceeded its deadline")
                time.sleep(.025)
            timings, final = {}, {}
            journal_workers = []
            for shard, (proc, output_file) in enumerate(children):
                if proc.returncode != 0:
                    raise RuntimeError("An independent intake client failed")
                shard_timings, shard_final = json.loads(output_file.read_text())
                expected = {f"cutover-{number:03d}" for number in range(shard, count, client_count)}
                if set(shard_timings) != expected or not set(shard_final) <= expected:
                    raise RuntimeError("An intake client did not submit its exact assigned requests")
                if linux_image or sys.platform == "linux":
                    linux_cpu_evidence.append(json.loads((events_dir / f"client-{shard}.cpu-counters").read_text()))
                if capture_client:
                    client_journal_modes.append((events_dir / f"client-{shard}.journal-mode").read_text())
                    if exclusive_wal:
                        client_wal_states.append(json.loads((events_dir / f"client-{shard}.journal-wal").read_text()))
                    journal_readback = events_dir / f"client-{shard}.journal-worker"
                    if journal_readback.is_file() != offload_journal:
                        raise RuntimeError("The intake client did not prove its registered journal execution mode")
                    if offload_journal:
                        journal_workers.append(json.loads(journal_readback.read_text()))
                timings.update(shard_timings)
                final.update(shard_final)
            if offload_journal and native_affinity is not None:
                native_affinity["journal_workers"] = journal_workers
                if native_affinity != registered_affinity:
                    raise RuntimeError("The journal worker placement does not match the registered CPU assignment")
            return timings, final

    app = application(b, route, scope, service_token, database_sides=states)
    processes = []
    worker_logs = []
    gateway_process = None
    with ExitStack() as stack:
        origin = stack.enter_context(serve(app, certificate=cert, key=key))
        if separate_gateway:
            entry, gateway_process = stack.enter_context(serve_intake_gateway(
                tmp_path, origin=origin, ca=ca, certificate=cert, key=key, tls=tls,
                service_token=service_token, client_token=browser_token, tenant=tenant, run=run, customer="load-test",
                intake={"dsn_file": str(tmp_path / intake_role), "capacity": capacity,
                        "window_seconds": completion_window, "pool_connections": writer_connections if use_intake_pool else 0,
                        "status_pool_connections": 4 if split_status else 0},
                keepalive_seconds=gateway_keepalive,
            ))
        else:
            gateway = order_gateway(origin, ca_file=ca, bearer_token=service_token, tenant=tenant, run=run,
                                    client_token=browser_token, intake=intake, client_customer="load-test")
            entry = stack.enter_context(serve(gateway, certificate=cert, key=key, lifespan=True))
        if edge_protocol is not None:
            from qualification_intake_edge import serve_intake_edge

            entry = stack.enter_context(serve_intake_edge(
                tmp_path / "edge", entry, ca=ca, certificate=cert, key=key,
                protocol=edge_protocol, binary=Path(os.environ["SOVA_TEST_INTAKE_EDGE_BINARY"]),
                binary_sha256=os.environ["SOVA_TEST_INTAKE_EDGE_SHA256"],
            ))
        if separate_dispatchers:
            token_path = tmp_path / "dispatch.token"
            token_path.touch(mode=0o600)
            token_path.write_text(service_token)
            _, second_role = intake_roles(tenant, run, dispatch=True, capacity=capacity, window=completion_window)
            for number, worker_role in enumerate((dispatch_role, second_role)):
                config_path = tmp_path / f"dispatch-{number}.json"
                config_path.touch(mode=0o600)
                config_path.write_text(json.dumps({
                    "origin": origin, "ca_file": ca, "token_file": str(token_path), "tenant": tenant, "run": run,
                    "intake": {"dsn_file": str(tmp_path / worker_role), "capacity": capacity,
                               "window_seconds": completion_window, "pool_connections": 1 if use_intake_pool else 0},
                }))
                worker_log = tmp_path / f"worker-{number}.log"
                worker_logs.append(worker_log)
                log = stack.enter_context(worker_log.open("w"))
                proc = subprocess.Popen(
                    [sys.executable, "-m", "sova.qualification.order_intake_worker", "--config", str(config_path)],
                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                )
                processes.append(proc)
                stack.callback(stop_dispatcher, proc)
        with ThreadPoolExecutor(max_workers=1) as pool:
            changed = pool.submit(cutover)
            if separate_client:
                timings, final = observe_independent_client(entry, changed)
            else:
                timings, final = asyncio.run(observe_users(entry, origin))
            cutover_result = changed.result(timeout=20)
        assert all(proc.poll() is None for proc in processes)
        assert gateway_process is None or gateway_process.poll() is None
    assert all(proc.poll() is not None for proc in processes)
    assert gateway_process is None or gateway_process.poll() is not None
    rows = committed_orders(b, "load-test")
    settled = {key: item["receipt"]["order_id"] for key, item in final.items() if item["state"] == "confirmed"}
    if program_gate:
        final_state, observed = None, {}
        assert route.get() == b["names"]["tgt"]
    else:
        final_state, observed = cutover_result
    actual_activation = observed.get("activate_target")
    paused = observed.get("pause_admission")
    adapter_pause_ms = (actual_activation - paused).total_seconds() * 1000 if actual_activation and paused else None
    with lifecycle.transaction() as conn:
        assert conn.execute("SELECT current_user").fetchone() == (postgres_database[1],)
        with pytest.raises(ContractError, match="timestamps are incomplete"):
            read_handoff_admission_window(conn, handoff["plan"], operation_id="other-order-handoff")
        window = read_handoff_admission_window(conn, handoff["plan"], operation_id=operation)
        if capture_client:
            source_fenced = read_handoff_source_fence(conn, handoff["plan"], operation_id=operation)
    pause_dispatched_at, route_confirmed_at = window
    write_pause_ms = write_admission_pause_bound_ms(window)
    waits = [timings[key]["completion_wait_ms"] for key in settled]
    first_valid = sum(item["attempt_statuses"][0] in (200, 202) for item in timings.values())
    max_launch_delay = max((item["launch_delay_ms"] for item in timings.values()), default=None)
    uploads = [item["first_upload_delay_ms"] for item in timings.values() if item["first_upload_delay_ms"] is not None]
    max_upload_delay = max(uploads, default=None)
    interval_ms = workload["interval_ns"] / 1_000_000
    on_time_uploads = sum(delay <= interval_ms for delay in uploads)
    rejected_attempts = Counter(str(code) if code is not None else "transport"
                                for item in timings.values() for code in item["attempt_statuses"] if code not in (200, 202))
    pooled_workers = sum(
        any(line.startswith("{") and json.loads(line).get("pooled_confirmation") is True
            for line in path.read_text().splitlines()) for path in worker_logs
    )
    intake_stats = intake.pool.get_stats() if intake.pool is not None else {}
    stages = {}
    for name, field, keys in (
        ("scheduled_to_launch", "launch_delay_ms", timings),
        ("scheduled_to_wake", "scheduler_wake_delay_ms", timings),
        ("wake_to_launch", "wake_to_launch_ms", timings),
        ("launch_to_first_upload", "first_upload_from_launch_ms", timings),
        ("initial_journal_commit", "first_journal_commit_ms", timings),
        ("initial_journal_thread_cpu", "first_journal_thread_cpu_ms", timings),
        ("initial_journal_wake_to_enqueue", "first_journal_wake_to_enqueue_ms", timings),
        ("initial_journal_queue", "first_journal_queue_ms", timings),
        ("initial_journal_transaction_wall", "first_journal_transaction_wall_ms", timings),
        ("initial_journal_before_commit", "first_journal_before_commit_ms", timings),
        ("initial_journal_sqlite_commit", "first_journal_sqlite_commit_ms", timings),
        ("initial_journal_commit_thread_cpu", "first_journal_commit_thread_cpu_ms", timings),
        ("initial_journal_runnable_wait", "first_journal_runnable_wait_ms", timings),
        ("initial_journal_worker_gc", "first_journal_worker_gc_ms", timings),
        ("initial_journal_resume", "first_journal_resume_ms", timings),
        ("journal_worker_after_commit", "journal_worker_after_commit_ms", timings),
        ("journal_worker_to_loop", "journal_worker_to_loop_ms", timings),
        ("journal_loop_to_task", "journal_loop_to_task_ms", timings),
        ("launch_to_transport", "first_upload_launch_to_transport_ms", timings),
        ("launch_to_http_client", "first_upload_launch_to_client_call_ms", timings),
        ("http_client_to_transport", "first_upload_client_call_to_transport_ms", timings),
        ("writer_slot_wait", "first_upload_writer_slot_wait_ms", timings),
        ("writer_slot_to_transport", "first_upload_writer_slot_to_transport_ms", timings),
        ("writer_slot_to_transport_entry", "first_upload_writer_slot_to_transport_entry_ms", timings),
        ("transport_entry_to_wire_start", "first_upload_transport_entry_to_wire_start_ms", timings),
        ("writer_initial_holder_overlap", "first_upload_writer_initial_holder_overlap_ms", timings),
        ("tcp_connect", "first_upload_tcp_ms", timings),
        ("tls_handshake", "first_upload_tls_ms", timings),
        ("http_headers_start_to_body_sent", "first_upload_http_send_ms", timings),
        ("http_header_send", "first_upload_http_headers_ms", timings),
        ("http_header_complete_to_body_start", "first_upload_http_body_gap_ms", timings),
        ("http_body_send", "first_upload_http_body_ms", timings),
        ("http_response_headers", "first_response_headers_ms", timings),
        ("launch_to_acceptance", "elapsed_ms", timings),
        ("acceptance_to_confirmation", "completion_after_ack_ms", settled),
        ("scheduled_to_confirmation", "completion_from_offer_ms", settled),
    ):
        points = sorted(timings[key][field] for key in keys if timings[key].get(field) is not None)
        stages[name] = {
            "samples": len(points),
            "p95_ms": round(points[ceil(len(points) * .95) - 1], 2) if points else None,
            "max_ms": round(points[-1], 2) if points else None,
        }
    transport = Counter()
    overlapping_writer_calls = Counter()
    for timing in timings.values():
        delay = timing["first_upload_delay_ms"]
        connection = "new_tcp_observed" if timing["first_upload_tcp_started"] else "no_new_tcp_observed"
        outcome = "unobserved" if delay is None else "late" if delay > interval_ms else "in_interval"
        transport[f"{connection}_{outcome}"] += 1
        if timing["other_writer_calls_at_first_post"] > 0:
            overlapping_writer_calls[outcome] += 1
    missed_uploads = []
    for timing in retain_missed_uploads(timings.values(), interval_ms):
        outcome = "unobserved" if timing["first_upload_delay_ms"] is None else "late"
        missed_uploads.append({field: timing[field] for field in (
            "offered_slot", "launch_delay_ms", "first_upload_delay_ms", "first_upload_from_launch_ms",
            "scheduler_wake_delay_ms", "wake_to_launch_ms",
            "first_journal_commit_ms", "first_journal_wake_to_enqueue_ms", "first_journal_queue_ms",
            "first_journal_transaction_wall_ms",
            "first_journal_before_commit_ms", "first_journal_sqlite_commit_ms", "first_journal_commit_thread_cpu_ms",
            "first_journal_runnable_wait_ms", "first_journal_worker_gc_ms",
            "first_journal_resume_ms", "journal_worker_after_commit_ms", "journal_worker_to_loop_ms",
            "journal_loop_to_task_ms",
            "first_upload_tcp_started", "first_upload_launch_to_transport_ms", "first_upload_tcp_ms",
            "first_upload_launch_to_client_call_ms", "first_upload_client_call_to_transport_ms",
            "first_upload_writer_slot_wait_ms", "first_upload_writer_slot_to_transport_ms",
            "first_upload_writer_slot_to_transport_entry_ms", "first_upload_transport_entry_to_wire_start_ms",
            "first_upload_writer_initial_slot_holders", "first_upload_writer_initial_holder_overlap_ms",
            "first_upload_tls_ms", "first_upload_http_send_ms", "first_upload_http_headers_ms",
            "first_upload_http_body_gap_ms", "first_upload_http_body_ms",
            "other_writer_calls_at_first_post", "first_response_headers_ms",
        )} | {"first_status": timing["attempt_statuses"][0], "outcome": outcome,
              "first_journal_thread_cpu_ms": timing.get("first_journal_thread_cpu_ms"),
              "event_loop_gc_before_launch_ms": timing.get("event_loop_gc_before_launch_ms"),
              "event_loop_gc_after_launch_ms": timing.get("event_loop_gc_after_launch_ms")})
    assert len(missed_uploads) == min(MISSED_UPLOAD_SAMPLE_LIMIT, len(timings) - on_time_uploads)
    if (max_upload_delay is not None and max_upload_delay > interval_ms
            and len(timings) - len(uploads) < MISSED_UPLOAD_SAMPLE_LIMIT):
        longest = next(sample for sample in missed_uploads if sample["outcome"] == "late")
        assert longest["first_upload_delay_ms"] == max_upload_delay
    assert {timing["writer_connection_limit"] for timing in timings.values()} == {writer_connection_limit}
    assert {timing["writer_keepalive_seconds"] for timing in timings.values()} == {writer_keepalive}
    if measure_journal_worker:
        for timing in timings.values():
            stages_after_commit = (timing["journal_worker_after_commit_ms"], timing["journal_worker_to_loop_ms"],
                                   timing["journal_loop_to_task_ms"])
            assert all(stage is not None and stage >= 0 for stage in stages_after_commit)
            assert abs(timing["first_journal_resume_ms"] - sum(stages_after_commit)) < 0.001
    if writer_slots is not None:
        for timing in timings.values():
            wait = timing["first_upload_writer_slot_wait_ms"]
            ready = timing["first_upload_writer_slot_to_transport_ms"]
            total = timing["first_upload_client_call_to_transport_ms"]
            holders = timing["first_upload_writer_initial_slot_holders"]
            overlap = timing["first_upload_writer_initial_holder_overlap_ms"]
            assert wait is not None and wait >= 0
            assert 0 <= holders <= writer_slots and 0 <= overlap <= wait
            assert holders > 0 or overlap == 0
            if total is not None:
                assert ready is not None and ready >= 0 and abs(total - (wait + ready)) < 0.001
    assert all(all(timing.get(key) == expected for key, expected in dispatch_profile.items())
               for timing in timings.values()), "Observed client dispatch must match the registered workload"
    summary = {**dispatch_profile, "scheduled": count, "accepted": sum(item["accepted"] for item in timings.values()),
               "load_profile": profile, "offered_interval_ms": interval_ms,
               "separate_client_process": separate_client,
               "client_processes": client_count if separate_client else 0,
               "client_journal_modes": client_journal_modes,
               "client_wal_states": client_wal_states,
               "client_runtime": "linux-containers" if linux_image else "native-processes" if separate_client else "same-process",
               "linux_client_image": linux_image,
               "linux_client_clock_boundaries": linux_clock_evidence,
               "linux_client_cpu_counters": linux_cpu_evidence,
               "native_linux_cpu_affinity": native_affinity,
               "writer_health_reads_before_offers": (writer_connection_limit if prewarm_writer_pool else 1) * client_count
               if prewarm_writers else 0,
               "writer_connection_limit": writer_connection_limit,
               "writer_edge_protocol": edge_protocol,
               "writer_keepalive_seconds": writer_keepalive,
               "gateway_keepalive_seconds": gateway_keepalive if separate_gateway else None,
               "maximum_schedule_delay_ms": max_launch_delay,
               "first_attempt_uploads_observed": len(uploads),
               "first_attempt_uploads_within_interval": on_time_uploads,
               "maximum_first_upload_delay_ms": max_upload_delay,
               "client_stage_latency": stages,
               "first_upload_transport_counts": dict(transport),
               "first_uploads_with_overlapping_writer_calls": dict(overlapping_writer_calls),
               "missed_first_upload_samples": missed_uploads,
               "missed_first_upload_samples_truncated": count - on_time_uploads > len(missed_uploads),
               "offered_schedule_met": (len(timings) == on_time_uploads == count
                                        and max_launch_delay <= interval_ms),
               "intake_db_connections_opened": intake_stats.get("connections_num"),
               "intake_db_pool_requests": intake_stats.get("requests_num"),
               "separate_status_pool": split_status,
               "status_db_pool_requests": (intake.status_pool.get_stats().get("requests_num")
                                           if intake.status_pool is not None else None),
               "independent_intake_gateway": gateway_process is not None,
               "intake_gateway_cleaned_up": gateway_process is not None and gateway_process.poll() is not None,
               "pooled_dispatch_processes": pooled_workers,
               "confirmed": len(settled), "independent_database_rows": len(rows),
               "matching_receipt_ids": settled == {key: order_id for key, (order_id, _) in rows.items()},
               "matching_committed_amounts": all(amount == Decimal("12.34") for _, amount in rows.values()),
               "independent_business_servers": independent, "strategy": strategy,
               "handoff_admin_pool": use_admin_pool, "handoff_control_pool": use_control_pool,
               "handoff_admin_connections_opened": admin_pool.opened if admin_pool is not None else None,
               "handoff_admin_connection_leases": admin_leases if admin_pool is not None else None,
               "independent_dispatch_processes": len(processes), "dispatcher_processes_cleaned_up": bool(processes),
               "both_sides": sorted({item.get("served_by", "unverified") for item in final.values()}),
               "accepted_while_old_writer_fenced": accepted_under_fence.is_set(),
               "handoff_state": str(final_state.state) if final_state is not None else None,
               "handoff_steps": {name: stamp.isoformat() for name, stamp in observed.items() if isinstance(stamp, datetime)},
               "acknowledgment_latency_ms": [item["elapsed_ms"] for item in timings.values() if item["accepted"]],
               "first_attempt_accepted": first_valid,
               "submission_refusals_by_status": dict(rejected_attempts),
               "submission_refusals_by_reason": dict(Counter(reason for item in timings.values() for reason in item["refusals"])),
               "order_submission_retries": sum(len(item["attempt_statuses"]) - 1 for item in timings.values()),
               "unavailable_status_polls": sum(item.get("unavailable_status_polls", 0) for item in timings.values()),
               "status_http_requests": sum(item.get("status_http_requests", 0) for item in timings.values()),
               "status_http_requested_ids": sum(item.get("status_http_requested_ids", 0) for item in timings.values()),
               "status_http_multi_order_requests": sum(item.get("status_http_multi_order_requests", 0) for item in timings.values()),
               "batch_status": batch_status,
               "status_batch_wait_ms": (status_batch_wait_ms or 25) if batch_status else None,
               "status_start_delay_ms": status_start_delay_ms,
               "client_completion_wait_ms": waits,
               "pause_to_activation_ms": round(adapter_pause_ms, 2) if adapter_pause_ms is not None else None,
               "write_admission_pause_upper_bound_ms": write_pause_ms,
               "write_admission_pause_events": {"pause_dispatched_at": pause_dispatched_at.isoformat(),
                                                "route_confirmed_at": route_confirmed_at.isoformat()},
               "example_contract": {
                   "write_pause_budget_ms": budgets["max_write_admission_pause_ms"],
                   "client_completion_budget_ms": budgets["max_client_completion_wait_ms"],
                   "write_pause_budget_met": write_pause_ms <= budgets["max_write_admission_pause_ms"],
                   "all_client_completions_within_budget": len(waits) == count
                       and max(waits) <= budgets["max_client_completion_wait_ms"],
               },
               "recorded_at": datetime.now(UTC).isoformat(), "qualification_issued": False}
    if capture_client:
        journal_scope = {**scope, "version": 2, "profile_digest": workload_digest}
        journal, database, receipt_report = partitioned_client_evidence(
            events_dir, scope=journal_scope, business=b, partitions=client_count, count=count)
        assert receipt_report["data_integrity"] == "SATISFIED"
        assert receipt_report["counts"]["confirmed_requests"] == count and len(journal["uploads"]) == count
        assert pause_dispatched_at <= source_fenced < route_confirmed_at
        evidence = {"version": 1, "workload": workload, "journal": journal, "database_readback": database,
                    "plan_sha256": handoff["plan"].fingerprint, "operation_id": operation,
                    "write_admission_pause_events": summary["write_admission_pause_events"],
                    "source_fenced_at": source_fenced.isoformat(), "receipt_reconciliation": receipt_report}
        raw = json.dumps(evidence, sort_keys=True, separators=(",", ":"), allow_nan=False)
        summary["client_evidence"] = {"sha256": sha256(raw.encode()).hexdigest(),
                                      "plan_sha256": handoff["plan"].fingerprint,
                                      "profile_sha256": workload_digest, "receipts_reconciled": count}
        artifact_dir = Path(os.environ["SOVA_TEST_QUALIFICATION_ARTIFACTS"])
        private_file(artifact_dir / "intake-client-evidence.json", raw)
        if program_gate:
            from qualification_intake_program import sign_intake_program

            summary["postgres_final_changes_phases"] = handoff["final_changes_timings"]
            summary["control_operation_timings"] = handoff["control_operation_timings"]
            journals = tuple(events_dir / f"client-{shard}.sqlite" for shard in range(client_count))
            try:
                signed = sign_intake_program(handoff, cutover_result, registration=registration, journals=journals,
                                             directory=artifact_dir, ca=ca, certificate=cert, key=key)
            except AssertionError:
                diagnosis = summary | {"program_run_verification": "unavailable"}
                private_file(artifact_dir / "intake-program-unavailable.json",
                             json.dumps(diagnosis, sort_keys=True, allow_nan=False))
                raise
            summary["program_run_verification"] = signed["status"]
            if signed["status"] == "verified":
                summary["handoff_state"] = str(HandoffState.HANDOFF_COMPLETE)
    if cloud_pair:
        summary["cloud_databases"] = {"source": cloud_source["provider"], "target": cloud_target["provider"]}
    if directory := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS"):
        filename = "durable-order-independent-arrivals.json" if independent else "durable-order-arrivals.json"
        path = Path(directory) / filename
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            json.dump(summary, file, indent=2)
    assert summary["accepted"] == summary["confirmed"] == count, summary
    assert summary["matching_receipt_ids"] and summary["matching_committed_amounts"]
    assert summary["both_sides"] == ["source", "target"] and summary["accepted_while_old_writer_fenced"]
    assert stages["scheduled_to_launch"]["samples"] == stages["launch_to_acceptance"]["samples"] == count
    assert stages["acceptance_to_confirmation"]["samples"] == stages["scheduled_to_confirmation"]["samples"] == count
    assert stages["launch_to_first_upload"]["samples"] == len(uploads)
    if capture_client:
        assert all(
            abs(timing["launch_delay_ms"] + timing["first_upload_from_launch_ms"]
                - timing["first_upload_delay_ms"]) <= .001
            for timing in timings.values() if timing["first_upload_delay_ms"] is not None
        ), "First upload timing must reconcile with the journal within one microsecond"
    assert stages["initial_journal_commit"]["samples"] == (count if capture_client else 0)
    assert stages["initial_journal_thread_cpu"]["samples"] == (count if capture_client else 0)
    journal_sample_count = count if measure_journal_worker else 0
    assert stages["initial_journal_runnable_wait"]["samples"] == stages["initial_journal_worker_gc"]["samples"] == journal_sample_count
    assert stages["initial_journal_wake_to_enqueue"]["samples"] == (count if offload_journal else 0)
    assert client_journal_modes == (["wal" if exclusive_wal else "delete"] * client_count if capture_client else [])
    if wal_page_bytes is not None:
        assert len(client_wal_states) == client_count
        assert all(state["page_bytes"] == wal_page_bytes and state["synchronous"] == 2 for state in client_wal_states)
    assert stages["http_headers_start_to_body_sent"]["samples"] == len(uploads)
    for timing in timings.values():
        if timing["first_upload_delay_ms"] is not None:
            segments = ("first_upload_http_headers_ms", "first_upload_http_body_gap_ms", "first_upload_http_body_ms")
            assert all(timing[segment] is not None for segment in segments)
            assert abs(sum(timing[segment] for segment in segments) - timing["first_upload_http_send_ms"]) <= .001
            if edge_protocol is not None:
                before = timing["first_upload_writer_slot_to_transport_entry_ms"]
                inside = timing["first_upload_transport_entry_to_wire_start_ms"]
                assert before is not None and inside is not None
                assert abs(before + inside - timing["first_upload_writer_slot_to_transport_ms"]) <= .001
    tls_handshakes = stages["tls_handshake"]["samples"]
    assert tls_handshakes <= stages["tcp_connect"]["samples"]
    assert tls_handshakes or prewarm_writers


def independent_business(control_dsn, *, cloud_source=None, cloud_target=None):
    databases = {side: os.environ.get(f"SOVA_TEST_ORDER_INDEPENDENT_{side.upper()}_DSN")
                 for side in ("source", "target")}
    if not all(databases.values()):
        pytest.skip("Explicit run-owned independent business servers required")
    identities = []
    for side, dsn in (("control", control_dsn), *databases.items()):
        deadline = time.monotonic() + 45
        while True:
            try:
                with psycopg.connect(dsn) as conn:
                    identity, tls = conn.execute("SELECT system_identifier::text,(SELECT ssl FROM pg_stat_ssl "
                                                 "WHERE pid=pg_backend_pid()) FROM pg_control_system()").fetchone()
                    assert tls, side
                    identities.append(identity)
                    break
            except psycopg.OperationalError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.2)
    assert len(set(identities)) == 3
    suffix = uuid4().hex[:10]
    names = {kind: f"{kind}_orders_{suffix}" for kind in ("src", "tgt", "scratch", "other")}
    if cloud_source:
        names["src"] = cloud_source["database"]
    if cloud_target:
        names["tgt"] = cloud_target["database"]
    hosts = {names["src"]: databases["source"]} | {name: databases["target"] for key, name in names.items() if key != "src"}
    cloud_peers = {"source": cloud_source, "target": cloud_target}
    app, batch, reader = (f"intake_{role}_{suffix}" for role in ("app", "batch", "replication"))
    if cloud_source:
        app = cloud_source["role"]
    passwords = {role: uuid4().hex + uuid4().hex for role in (app, batch)}
    if cloud_source:
        passwords[app] = cloud_source["password"]
    peer_passwords = {"source": passwords, "target": passwords}
    if cloud_target:
        peer_passwords["target"] = {app: cloud_target["password"], batch: uuid4().hex + uuid4().hex}
    for side, dsn in databases.items():
        with psycopg.connect(dsn, autocommit=True) as conn:
            for role, password in peer_passwords[side].items():
                if cloud_peers[side] and role == app:
                    continue
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)))
    precreated = {peer["database"] for peer in cloud_peers.values() if peer}
    for name, dsn in hosts.items():
        with psycopg.connect(dsn, autocommit=True) as conn:
            if name not in precreated:
                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            if name == names["other"]:
                conn.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))
            else:
                conn.execute(sql.SQL("COMMENT ON DATABASE {} IS 'approved-zone-a'").format(sql.Identifier(name)))
                if name == names["scratch"] and cloud_target:
                    conn.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))

    def connect(database):
        return psycopg.connect(hosts[database], dbname=database)

    database_passwords = {
        name: peer_passwords["target"] for key, name in names.items() if cloud_target and key != "src"
    }

    def connect_as(database, role):
        password = database_passwords.get(database, passwords)[role]
        return psycopg.connect(hosts[database], dbname=database, user=role, password=password)

    for database in precreated:
        with connect(database) as conn:
            if conn.execute("SELECT count(*) FROM orders").fetchone() != (0,):
                raise RuntimeError("Expected a fresh run-owned cloud order database")
    if cloud_target:
        with connect(names["tgt"]) as conn:
            boundary = conn.execute(
                "SELECT rolcanlogin, has_database_privilege(oid,current_database(),'CONNECT') "
                "FROM pg_roles WHERE rolname=%s", (app,),
            ).fetchone()
            if boundary != (True, False):
                raise RuntimeError("The private target writer must remain closed before approval")
        with pytest.raises(psycopg.OperationalError, match="permission denied for database"):
            connect_as(names["tgt"], app).close()
    prepare_business(names, app, batch, connect, connect_as, schema_on=(names["src"], names["tgt"], names["scratch"]))
    with connect(names["src"]) as conn:
        conn.execute("SELECT setval('public.order_number_seq',(SELECT max(id)+1 FROM orders),false)")
        if not cloud_source:
            for command in ("CREATE ROLE {} LOGIN REPLICATION", "GRANT USAGE ON SCHEMA public TO {}",
                            "GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}",
                            "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {}"):
                conn.execute(sql.SQL(command).format(sql.Identifier(reader)))
            conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(names["src"]), sql.Identifier(reader),
            ))

    def replication(database):
        assert database == names["src"]
        if cloud_source:
            return cloud_source["replication_dsn"]
        return make_conninfo(os.environ["SOVA_TEST_POSTGRES_REPLICATION_CONNINFO"], dbname=database, user=reader)

    def subscription(database):
        assert database == names["src"]
        return cloud_target["subscription_dsn"] if cloud_target else replication(database)

    replication_role = ("sova_trial_replica" if "replication_dsn" in cloud_source else None) if cloud_source else reader
    return {"names": names, "app": app, "batch": batch, "connect": connect, "connect_as": connect_as,
            "admin_dsns": hosts, "role_passwords": passwords, "database_role_passwords": database_passwords,
            "workspace_cloud_source": cloud_source, "workspace_cloud_target": cloud_target,
            "replication_conninfo": replication, "subscription_conninfo": subscription, "replication_role": replication_role}


def test_independent_intake_survives_a_tls_logical_handoff_and_source_shutdown(
        postgres_database, intake_roles, tmp_path):
    b = independent_business(postgres_database[0])
    handoff = admitted_handoff(postgres_database, datetime.now(UTC) - timedelta(seconds=1),
                               adjust=local_budgets, strategy="snapshot-cdc")
    tenant, run = handoff["tenant"], uuid4().hex
    intake, _ = intake_roles(tenant, run)
    dispatch, _ = intake_roles(tenant, run, dispatch=True)
    ca, cert, key = tls_material(tmp_path)
    tls = ssl.create_default_context(cafile=ca)
    scope = {"tenant_id": tenant, "run_id": run}
    state = {b["names"]["src"]: "source", b["names"]["tgt"]: "target"}
    route = Route(b["names"]["src"])
    token, visit = uuid4().hex, uuid4().hex
    headers = {"authorization": "Bearer " + visit, "x-qualification-tenant": tenant,
               "x-qualification-run": run, "x-order-customer": "relocation"}
    endpoints, planned, settled, logical_tls = {}, {}, {}, []

    async def drain(origin, stage, expected):
        async with httpx.AsyncClient(verify=tls, trust_env=False, timeout=3) as client:
            worker = OrderIntakeDispatcher(dispatch, origin, bearer_token=token, client=client)
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                await worker.tick()
                withhold = []
                for order in stage:
                    response = await client.get(endpoints["gateway"] + planned[order], headers=headers)
                    status = response.json()
                    if status["state"] != "confirmed":
                        assert status["state"] == "accepted", status["state"]
                        withhold.append(order)
                    else:
                        assert status["served_by"] == expected
                        settled[order] = status["receipt"]["order_id"]
                stage = tuple(withhold)
                if not stage:
                    return
                await asyncio.sleep(.25)
            pytest.fail("Accepted order did not get a business receipt within the test deadline")

    def accept(key):
        with httpx.Client(verify=tls, trust_env=False, timeout=4) as client:
            response = client.post(endpoints["gateway"] + "/order-intake", headers=headers | {"idempotency-key": key},
                                   json={"customer": "relocation", "amount": "12.50"})
        assert response.status_code == 202
        planned[key] = response.headers["location"]

    def while_fenced(step):
        if step == "pause_admission":
            with b["connect"](b["names"]["src"]) as conn:
                logical_tls.extend(row[0] for row in conn.execute(
                    "SELECT tls.ssl FROM pg_stat_replication r JOIN pg_stat_ssl tls USING(pid) "
                    "WHERE r.usename=%s", (b["replication_role"],)))
        if step == "apply_final_changes":
            for key in ("queued-one", "queued-two", "queued-three"):
                accept(key)

    application_server = application(b, route, scope, token, database_sides=state)
    with serve(application_server, certificate=cert, key=key) as origin:
        gateway = order_gateway(origin, ca_file=ca, bearer_token=token, tenant=tenant, run=run, client_token=visit, intake=intake)
        with serve(gateway, certificate=cert, key=key, lifespan=True) as endpoint:
            endpoints["gateway"] = endpoint
            accept("before")
            asyncio.run(drain(origin, ("before",), "source"))
            cutover, _ = migrate(postgres_database, handoff, b, route, before=while_fenced, cdc=True)
            asyncio.run(drain(origin, ("queued-one", "queued-two", "queued-three"), "target"))
            owned = os.environ["SOVA_TEST_ORDER_INDEPENDENT_SOURCE_CONTAINER"]
            owner = os.environ["SOVA_TEST_ORDER_INDEPENDENT_RUN"]
            label = subprocess.check_output(["docker", "inspect", "--format", '{{index .Config.Labels "sova.qualification"}}',
                                             owned], text=True, timeout=15).strip()
            assert owned == "sova-" + owner + "-business-source" and owner.startswith("order-intake-") and label == owner
            subprocess.run(["docker", "stop", "--time", "8", owned], capture_output=True, check=True, timeout=20)
            with pytest.raises(psycopg.OperationalError):
                b["connect"](b["names"]["src"])
            accept("without-source")
            asyncio.run(drain(origin, ("without-source",), "target"))
    written = committed_orders(b, "relocation")
    result = {"three_distinct_servers": True, "logical_replication_tls": bool(logical_tls) and all(logical_tls),
              "source_unavailable": True, "post_source_stop_confirmed": True,
              "independent_order_readback": set(written) == set(planned)
              and settled == {key: order_id for key, (order_id, _) in written.items()}
              and all(amount == Decimal("12.50") for _, amount in written.values()), "business_orders_observed": len(written),
              "cutover_state": str(cutover.state), "qualification_issued": False}
    (Path(os.environ["SOVA_TEST_QUALIFICATION_ARTIFACTS"]) / "durable-order-independent.json").write_text(
        json.dumps(result, indent=2) + "\n")
    assert result["logical_replication_tls"] and result["independent_order_readback"]
