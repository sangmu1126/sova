"""Real browser/IdP -> native API -> PG ledger -> polling worker -> HTTP app.

Registry/evidence trust, change feeds and the file route are explicit local
fixtures. This is not AWS/VM, a deployment qualification or a continuity SLO.
"""

from datetime import timedelta
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import psycopg
import pytest
from contract_world import build_world
from qualification_fixture_clock import observed_database_time
from qualification_managed_peers import managed_workspace_business
from qualification_orders import observe
from qualification_runtime import RuntimeJourney, private_file
from qualification_worker import WorkerProcess
from qualification_workspace_cloud import read_workspace_cloud_peer, require_workspace_cloud_pair
from qualification_workspace_oidc import identity_provider
from qualification_workspace_orders import fenced_order_probe, wait_for_route_confirmation, write_gate_timing
from test_order_http_handoff import http_business as http_business  # noqa: F401
from test_order_intake import independent_business, intake_roles as intake_roles
from test_service_control_plane import request_of
from test_worker_process_journey import applied_copy_once, orders

from sova.adapters.postgres_compiled_plans import PostgresCompiledPlans
from sova.adapters.ed25519_evidence import Ed25519EvidenceSigner
from sova.adapters.postgres_plans import PostgresLifecycleRepository
from sova.adapters.postgres_verifier_registry import PostgresVerifierRegistry
from sova.adapters.registration import registry_codec as codecs
from sova.domain.placement import PLACEMENT_VERIFIER, placement_requirements
from sova.domain.plan_compiler import FAILBACK_STRATEGY
from sova.domain.signed_evidence import VerifierTrust
from sova.domain.verifier_registry import VerifierTrustChange
from sova.interfaces.placement_evidence import sign_placement
from sova.adapters.postgres_governance import PostgresSecurityHolds
from sova.adapters.postgres_logical_replication import replication_name
from sova.security.domain.governance import SecurityHold
from sova.qualification.requests import OrderIntent, reconcile
from sova.service.workspace import plan_detail

pytestmark = pytest.mark.postgres


def checkpoint(path, process, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return json.loads(path.read_text())
        if process.poll() is not None:
            raise AssertionError("Browser stopped before its checkpoint; inspect redacted artifact")
        time.sleep(0.05)
    raise AssertionError("Browser checkpoint timed out")


def confirm_cloud_app(client, edge, cloud, side, profile, report):
    probe = client.client.get(edge.origin + "/healthz")
    assert probe.status_code == 200 and probe.headers["x-sova-side"] == side
    assert probe.headers["x-sova-deployment"] == cloud["app_digest"]
    assert client.journal.scope["run_id"] == cloud["run"]
    report[f"run_owned_{cloud['provider']}_app_verified"] = True
    report[f"physical_{side}_profile"] = {
        "provider": profile.provider, "backend": profile.compute_backend, "architecture": profile.architecture,
    }


def confirm_cloud_writer_credential(business, app, opposite):
    database, role = app["database"], app["role"]
    with business["connect_as"](database, role) as conn:
        assert conn.execute("SELECT current_user").fetchone() == (role,)
    with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
        psycopg.connect(business["admin_dsns"][database], dbname=database, user=role,
                        password=opposite["password"]).close()


def confirm_managed_writer(business, active, fenced):
    database, previous = (business["names"][side] for side in (active, fenced))
    role = business["app"]
    with business["connect_as"](database, role) as conn:
        assert conn.execute("SELECT ssl AND current_user=%s FROM pg_stat_ssl WHERE pid=pg_backend_pid()",
                            (role,)).fetchone() == (True,)
    foreign_credential = business["database_role_passwords"][previous][role]
    with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
        psycopg.connect(business["admin_dsns"][database], dbname=database, user=role,
                        password=foreign_credential).close()


def observe_online_catchup(business, worker, route, client):
    original, destination = (business["names"][side] for side in ("src", "tgt"))
    name = replication_name(original, destination)
    worker.wait(worker.sync_ready.exists)
    assert route.get() == original
    assert not any(event.get("action") == "pause_admission" for event in worker.events())
    with business["connect"](original) as conn:
        assert conn.execute("""SELECT count(*) FROM pg_replication_slots s
            JOIN pg_stat_replication a ON a.pid=s.active_pid JOIN pg_stat_ssl t ON t.pid=a.pid
            WHERE s.slot_name=%s AND s.active AND a.usename=%s AND t.ssl""",
                            (name, business["replication_role"])).fetchone() == (1,)
    for index in range(1, 4):
        assert client.submit(OrderIntent(f"live-{index}", "cdc-customer", f"live-{index}", str(index))) == 200

    def current_orders():
        with business["connect"](destination) as conn:
            rows = conn.execute("SELECT idempotency_key, amount FROM orders WHERE customer=%s ORDER BY idempotency_key",
                                ("cdc-customer",)).fetchall()
        return rows == [(f"live-{index}", index) for index in range(1, 4)]

    assert worker.wait(current_orders, timeout=15)
    assert route.get() == original and not any(event.get("action") == "pause_admission" for event in worker.events())
    worker.sync_release.touch(mode=0o600)
    return {"writes_confirmed_while_syncing": 3, "read_back_before_fence": 3, "logical_stream_tls": True}


def confirm_replication_removed(business):
    source, target = (business["names"][side] for side in ("src", "tgt"))
    name = replication_name(source, target)
    with business["connect"](source) as conn:
        assert conn.execute("""SELECT EXISTS(SELECT 1 FROM pg_replication_slots WHERE slot_name=%s),
            EXISTS(SELECT 1 FROM pg_publication WHERE pubname=%s)""", (name, name)).fetchone() == (False, False)
    with business["connect"](target) as conn:
        assert conn.execute("SELECT EXISTS(SELECT 1 FROM pg_subscription WHERE subname=%s)", (name,)).fetchone() == (False,)


def verify_cloud_replication_reader(business):
    with psycopg.connect(business["replication_conninfo"](business["names"]["src"])) as conn:
        assert conn.execute("""SELECT rolreplication, rolcanlogin,
                rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls,
                EXISTS (SELECT 1 FROM pg_auth_members WHERE member=r.oid),
                has_database_privilege(r.oid, 'postgres', 'CONNECT'),
                (SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid())
            FROM pg_roles r WHERE rolname=current_user""").fetchone() == (True, True, False, False, False, True)
        assert conn.execute("SELECT count(*) FROM orders").fetchone() == (50,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute("DELETE FROM orders WHERE false")


def independent_fixture_publications(h, plan, revision, signer):
    at = observed_database_time(h.connect)
    detail = plan_detail(h.connect, PostgresLifecycleRepository(h.connect, tenant_id=h.tenant),
                         h.app, plan.plan_id)
    observations = []
    for rule in placement_requirements(revision).values():
        scope = {"category": rule["category"], "zone": rule["allowed_zones"][0],
                 "kind": "declared_local_placement_fixture", "operational_qualification": False}
        inventory = {"category": rule["category"], "coverage": "complete", "observed_at": at.isoformat(),
                     "assets": [{"asset_id": "local-fixture", "zone": scope["zone"],
                                 "observation_sha256": hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()}]}
        observations.append(sign_placement(detail, inventory, expect_plan_digest=plan.fingerprint,
                                           signer=signer, now=observed_database_time(h.connect), valid_minutes=5))
    return observations


@pytest.mark.parametrize("outcome", ("complete", "unknown", "failback"))
def test_browser_registers_compiles_independently_approves_and_observes_real_effects(
        postgres_database, tmp_path, outcome, intake_roles, telemetry_database, request):
    assert os.environ.get("SOVA_TEST_RECOVERY_BROWSER_TOOLS"), "Explicit browser driver required"
    separate_databases = os.environ.get("SOVA_TEST_INDEPENDENT_WORKSPACE_DATABASES") == "1"
    source_path = os.environ.get("SOVA_TEST_WORKSPACE_CLOUD_SOURCE")
    target_path = os.environ.get("SOVA_TEST_WORKSPACE_CLOUD_TARGET")
    managed_path = os.environ.get("SOVA_TEST_WORKSPACE_PRIVATE_MANAGED_PEERS")
    cloud = read_workspace_cloud_peer(source_path, "source") if source_path else None
    cloud_target = read_workspace_cloud_peer(target_path, "target") if target_path else None
    linux = os.environ.get("SOVA_TEST_WORKSPACE_LINUX_APP")
    placement = os.environ.get("SOVA_TEST_WORKSPACE_INDEPENDENT_PLACEMENT") == "1"
    cdc = os.environ.get("SOVA_TEST_WORKSPACE_ONLINE_CDC") == "1"
    if cdc:
        assert separate_databases and outcome in ("complete", "failback") and not any((managed_path, linux))
        assert cloud is None or (cloud["provider"] == "aws" and "replication_dsn" in cloud)
        assert cloud_target is None or (cloud_target["provider"] == "gcp" and "subscription_dsn" in cloud_target)
    if placement:
        assert outcome == "complete" and cloud is None and cloud_target is None
    if cloud:
        assert separate_databases and os.environ.get("SOVA_TEST_WORKSPACE_HAPROXY")
    if cloud_target:
        require_workspace_cloud_pair(cloud, cloud_target)
        assert not linux
    if managed_path:
        assert separate_databases and outcome == "failback" and os.environ.get("SOVA_TEST_WORKSPACE_HAPROXY")
        assert not any((cloud, cloud_target, linux, placement))
        business = managed_workspace_business(postgres_database[0], managed_path)
        request.addfinalizer(business["release"])
    else:
        business = (independent_business(postgres_database[0], cloud_source=cloud, cloud_target=cloud_target) if separate_databases
                    else request.getfixturevalue("http_business"))
    if cdc and cloud:
        verify_cloud_replication_reader(business)
    h = RuntimeJourney(postgres_database, business, tmp_path, tenant=cloud["tenant"] if cloud else None, forward_cdc=cdc)
    placement_signer = None
    if placement:
        placement_signer = Ed25519EvidenceSigner(Ed25519PrivateKey.generate(), issuer_id="workspace-placement",
                                                key_id="independent-operator")
        h.environment["SOVA_PLACEMENT_EVIDENCE_ISSUER"] = placement_signer.issuer_id
    h.case_name = "workspace-user-journey-" + outcome
    artifacts = Path(os.environ["SOVA_TEST_QUALIFICATION_ARTIFACTS"])
    visible = artifacts / ("workspace-browser-" + outcome)
    visible.mkdir(mode=0o700)
    worker = successor = returned_worker = browser = None
    forward_released_at = None
    browser_result = None
    browser_collected = False
    report = {"fixture_inventory_and_trust": True, "fixture_route": True,
              "operational_qualification": False,
              "independent_database_servers": separate_databases}
    if cdc and cloud:
        report["aws_scoped_cdc_reader_verified"] = True
    if managed_path:
        report["private_managed_store_direction"] = business["workspace_managed_providers"]
    try:
        imported = os.environ.get("SOVA_TEST_JOURNEY_IDENTITY_SETUP") == "realm-import"
        # Local identity startup is measured separately from user traffic and
        # the operation lease, which start only after an authenticated browser.
        with identity_provider(h, startup_seconds=600 if imported else 100) as idp:
            # Discover and sign the browser's inputs after the independent IdP
            # is ready. Its cold start must not consume their four-minute TTL.
            frozen = h.world
            w = build_world(h.clock() - timedelta(seconds=1), contract=frozen["contract"],
                            strategy="snapshot-cdc" if cdc else "offline-copy",
                            signing_authority=(frozen["signer"], frozen["trust"]))
            h.bind_database_versions(w)
            h.world = w
            observation = None
            if linux and outcome in ("complete", "unknown"):
                from qualification_workspace_observation import LINUX_ORDER_LABEL, LinuxWorkloadObservation

                observation = LinuxWorkloadObservation(h, w, json.loads(linux), telemetry_database)
            h.start_api()
            config = {"origin": h.origin, "idpOrigin": idp["origin"], "users": idp["users"],
                "application": h.app, "tenant": h.tenant, "plan": request_of(w).document,
                "registrations": [{"kind": codecs.kind_of(v), "subject": codecs.subject_of(v),
                    "document": codecs.encode(v)} for v in (w["contract"], w["snapshot"],
                        w["source"], w["target"], w["manifest"], w["qualification"])],
                "attestations": [w["sign"](v).document for v in
                    (w["contract"], w["snapshot"], w["qualification"])],
                "tools": os.environ["SOVA_TEST_RECOVERY_BROWSER_TOOLS"],
                "executable": os.environ["SOVA_TEST_RECOVERY_BROWSER_EXECUTABLE"],
                "directory": str(visible), "outcome": outcome, "physicalCloudSource": bool(cloud or managed_path),
                "independentPlacement": placement}
            if observation:
                config["linuxMap"] = {"node": LINUX_ORDER_LABEL, "observed": outcome == "complete"}
            if outcome == "failback":
                reverse = build_world(h.clock() - timedelta(seconds=1), contract=w["contract"],
                    strategy=FAILBACK_STRATEGY, reverse=True,
                    environment="synthetic-target", uid_prefix="target-uid-")
                h.bind_database_versions(reverse)
                reverse["snapshot"] = replace(reverse["snapshot"], snapshot_id=reverse["snapshot"].snapshot_id + "-return")
                reverse["qualification"] = replace(reverse["qualification"], record_id="test-record-return")
                config["reverse"] = {"plan": request_of(reverse).document,
                    "registrations": [{"kind": codecs.kind_of(v), "subject": codecs.subject_of(v),
                        "document": codecs.encode(v)} for v in
                            (reverse["snapshot"], reverse["manifest"], reverse["qualification"])],
                    "attestations": [w["sign"](v).document for v in
                        (reverse["snapshot"], reverse["qualification"])]}
            edge_binary = os.environ.get("SOVA_TEST_WORKSPACE_HAPROXY")
            with (orders(h, edge_binary=edge_binary) as (journal, client),
                  fenced_order_probe(h, journal, intake_roles, tmp_path, service_token=client.token) as durable):
                edge = getattr(h, "workspace_edge", None)
                if edge:
                    report["stable_haproxy_edge"] = {"tls": True, "verified_restarts": []}
                if linux:
                    assert edge is not None
                    report["linux_target_app_ready"] = True
                if cloud:
                    confirm_cloud_app(client, edge, cloud, "source", w["source"], report)
                assert client.submit(OrderIntent("before", "ui-customer", "before", "10")) == 200
                browser = subprocess.Popen([os.environ["SOVA_TEST_RECOVERY_BROWSER_NODE"],
                    str(Path(__file__).resolve().parents[1] / "qualification_workspace_browser.mjs")],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                browser.stdin.write(json.dumps(config))
                browser.stdin.close()
                browser.stdin = None
                compiled = checkpoint(visible / "compiled.json", browser)
                if placement:
                    lifecycle = PostgresLifecycleRepository(h.connect, tenant_id=h.tenant)
                    created = lifecycle.get_plan(h.app, compiled["plan_id"])
                    scopes = {o.scope for o in created.obligations if o.verifier_version == PLACEMENT_VERIFIER}
                    assert len(scopes) == 1
                    at = observed_database_time(h.connect)
                    PostgresVerifierRegistry(h.connect, tenant_id=h.tenant, application_id=h.app).publish(
                        VerifierTrustChange(h.tenant, h.app, 1, VerifierTrust(
                            placement_signer.issuer_id, placement_signer.key_id, placement_signer.public_key_hex,
                            tuple(scopes), (PLACEMENT_VERIFIER,), at - timedelta(seconds=5), at + timedelta(minutes=10)),
                            "placement-trust-requester", "placement-trust-approver", "Independent workspace proof", at,
                            at + timedelta(minutes=4)))
                plan = h.prepare_evidence(compiled)
                assert plan.created_by == idp["users"]["planner"]["subject"]
                private_file(visible / "bootstrap.ready", "{}")
                admitted = checkpoint(visible / "admitted.json", browser)
                revision = PostgresCompiledPlans(h.connect, tenant_id=h.tenant).load(compiled["compiled_digest"])
                canonical = json.loads(revision.canonical)
                assert admitted["unit_digest"] == canonical["unit"]["unit_digest"]
                if cdc:
                    assert canonical["strategy"]["strategy_id"] == "snapshot-cdc"
                    assert "start_sync" in {step["kind"] for step in canonical["operations"]}
                # The browser already enqueued the operation. This independent
                # process consumes the existing ledger rather than a UI shortcut.
                worker = WorkerProcess(h, label="workspace-worker", pause_after="apply_final_changes" if cdc else "copy_content",
                    stop_before_stabilization=outcome == "failback")
                if cdc:
                    report["online_sync"] = observe_online_catchup(business, worker, h.route, client)
                    if cloud_target:
                        source, target = (business["names"][side] for side in ("src", "tgt"))
                        with business["connect"](target) as connection:
                            registered, = connection.execute("SELECT subconninfo=%s FROM pg_subscription WHERE subname=%s",
                                (cloud_target["subscription_dsn"], replication_name(source, target))).fetchone()
                        assert registered is True
                        report["gcp_private_subscription_confirmed"] = True
                if placement:
                    worker.wait(lambda: any(e.get("event") == "drive_returned" and e.get("state") == "SOURCE_ACTIVE"
                                            for e in worker.events()))
                    assert h.route.get() == business["names"]["src"]
                    assert not any(e.get("action") == "pause_admission" for e in worker.events())
                    private_file(visible / "placement-input.json", json.dumps(
                        independent_fixture_publications(h, plan, revision, placement_signer)))
                    private_file(visible / "placement-input.ready", "{}")
                    status = checkpoint(visible / "placement-verified.json", browser)
                    assert status == {"published": 3, "visible": 3, "authorizes_execution": False}
                    report["independent_placement"] = {"waited_with_source_active": True, "published": 3,
                                                       "browser_visible": 3, "fixture_inventory": True}
                observer_budget = 45 if cloud or managed_path else 20
                copy_wait_started = time.monotonic()
                try:
                    worker.wait(worker.ready.exists, timeout=observer_budget)
                finally:
                    report["copy_checkpoint_wait_seconds"] = round(time.monotonic() - copy_wait_started, 3)
                batch = durable.accept_batch_while_fenced() if outcome == "complete" else None
                if batch:
                    report["durable_batch"] = {"accepted_http_status": 202, "first_attempt_accepted": len(batch[0])}
                else:
                    durable.accept_while_fenced()
                report["durable_order"] = {"accepted_http_status": 202, "deferred_during_fence": True}
                assert client.submit(OrderIntent("during", "ui-customer", "during", "20")) == 503
                if outcome in ("complete", "failback"):
                    forward_released_at = time.monotonic()
                    worker.release.touch(mode=0o600)
                    worker.wait(lambda: any(e["event"] == "apply_committed" and e.get("action") == "commit_route"
                                            and e["owner"] == worker.owner for e in worker.events()),
                                timeout=45 if cloud or managed_path else 20)
                    forward_route_confirmed = wait_for_route_confirmation(h.route, business["names"]["tgt"])
                    if outcome == "complete":
                        worker.wait(lambda: any(e["event"] == "drive_returned" and
                            e.get("state") == "HANDOFF_COMPLETE" for e in worker.events()),
                            timeout=45 if cloud or managed_path else 20)
                        report["forward_profile_stabilization_completed"] = True
                    else:
                        worker.wait(lambda: any(e["event"] == "fixture_stop_before_stabilization"
                            for e in worker.events()), timeout=45 if cloud else 20)
                        worker.process.wait(timeout=5)
                        report["forward_worker"] = worker.stop()
                    report["forward_worker_wait_seconds"] = round(time.monotonic() - forward_released_at, 3)
                    if edge:
                        edge.restart(business["names"]["tgt"])
                        report["stable_haproxy_edge"]["verified_restarts"].append("target")
                    if cloud_target:
                        confirm_cloud_app(client, edge, cloud_target, "target", w["target"], report)
                        confirm_cloud_writer_credential(business, cloud_target, cloud)
                        report["target_rejected_original_database_credentials"] = True
                    if managed_path:
                        confirm_managed_writer(business, "tgt", "src")
                        report["managed_target_verified_tls_and_rejected_source_credential"] = True
                    if cdc:
                        confirm_replication_removed(business)
                        report["online_sync"]["replication_objects_removed"] = True
                    if linux:
                        began = time.time_ns()
                        probe = client.client.get(edge.origin + "/healthz")
                        assert probe.status_code == 200 and probe.headers["x-sova-side"] == "target"
                        assert probe.headers["x-sova-deployment"] == json.loads(linux)["manifest_digest"]
                        if observation:
                            observation.record(probe, start_ns=began, end_ns=time.time_ns())
                        report["linux_target_app_verified"] = True
                    if batch:
                        report["durable_batch"] = durable.confirm_batch_on_target(*batch)
                    else:
                        durable.confirm_on("target")
                    report["durable_order"].update(state="confirmed", served_by="target", matching_rows=1)
                    assert client.submit(OrderIntent("during", "ui-customer", "during", "20")) == 200
                    assert client.submit(OrderIntent("after", "ui-customer", "after", "30")) == 200
                    expected_requests, expected_errors = 3, 1
                else:
                    worker.kill_after_apply()
                    report["killed_worker"] = worker.stop()
                    hold_scope = next(node.scope for node in w["snapshot"].graph.resources if node.node_id == "database")
                    PostgresSecurityHolds(h.connect, tenant_id=h.tenant).open_hold(SecurityHold(
                        "workspace-incident", hold_scope, "test-security-collector",
                        "Explicit local incident fixture after committed copy", observed_database_time(h.connect)))
                    # Same ledger, no quiescence proof: lease expiry cannot
                    # authorize replay or silently clear a security incident.
                    time.sleep(2.5)
                    successor = WorkerProcess(h, label="workspace-successor")
                    successor.wait(lambda: any(e["event"] == "drive_returned" and
                        e["owner"] == successor.owner and e.get("state") is None
                        for e in successor.events()))
                    report["successor"] = successor.stop()
                    if edge:
                        edge.restart(business["names"]["src"])
                        report["stable_haproxy_edge"]["verified_restarts"].append("source")
                    assert h.route.get() == business["names"]["src"]
                    assert client.submit(OrderIntent("during", "ui-customer", "during", "20")) == 503
                    assert durable.status()["state"] == "accepted"
                    assert durable.rows("src") == durable.rows("tgt") == []
                    report["durable_order"].update(state="accepted", matching_rows=0)
                    expected_requests, expected_errors = 1, 2
                if cdc:
                    events = worker.events()
                    applied_copy_once(events, "start_sync")
                    applied_copy_once(events, "apply_final_changes")
                    assert not any(event.get("action") == "copy_content" for event in events)
                else:
                    applied_copy_once(worker.events())
                private_file(visible / "execution.ready", "{}")
                if outcome == "failback":
                    returned = checkpoint(visible / "reverse-compiled.json", browser)
                    return_plan = h.prepare_evidence(returned)
                    assert return_plan.created_by == idp["users"]["planner"]["subject"]
                    assert return_plan.plan_id != plan.plan_id
                    private_file(visible / "reverse-bootstrap.ready", "{}")
                    reverse_admission = checkpoint(visible / "reverse-admitted.json", browser)
                    h.world = reverse
                    returned_worker = WorkerProcess(h, label="workspace-return-worker",
                                                    pause_after="apply_final_changes", reverse=True)
                    started = time.monotonic()
                    try:
                        returned_worker.wait(returned_worker.ready.exists, timeout=observer_budget)
                    finally:
                        report["return_checkpoint_wait_seconds"] = round(time.monotonic() - started, 3)
                    return_order = durable.next_order("accepted-during-failback", "31.08")
                    return_order.accept_while_fenced()
                    returned_worker.release.touch(mode=0o600)
                    # Browser and DB use a dedicated local fixture. This limit
                    # is below the browser's parent gate and is not an SLO.
                    returned_worker.wait(lambda: any(e["event"] == "apply_committed" and e.get("action") == "commit_route"
                        and e["owner"] == returned_worker.owner for e in returned_worker.events()), timeout=45)
                    returned_route_confirmed = wait_for_route_confirmation(h.route, business["names"]["src"])
                    returned_worker.wait(lambda: any(e["event"] == "drive_returned" and
                        e["owner"] == returned_worker.owner and e.get("state") == "HANDOFF_COMPLETE"
                        for e in returned_worker.events()), timeout=45)
                    report["return_worker_wait_seconds"] = round(time.monotonic() - started, 3)
                    if edge:
                        edge.restart(business["names"]["src"])
                        report["stable_haproxy_edge"]["verified_restarts"].append("source")
                    if cloud_target:
                        confirm_cloud_app(client, edge, cloud, "source", w["source"], report)
                        confirm_cloud_writer_credential(business, cloud, cloud_target)
                        report["original_cloud_app_verified_after_failback"] = True
                        report["original_rejected_target_database_credentials"] = True
                    if managed_path:
                        confirm_managed_writer(business, "src", "tgt")
                        report["managed_return_verified_tls_and_rejected_target_credential"] = True
                    assert client.submit(OrderIntent("returned", "ui-customer", "returned", "40")) == 200
                    assert client.lookup(OrderIntent("after", "ui-customer", "after", "30")) == 200
                    durable.assert_returned_order()
                    return_order.confirm_on("source")
                    report["durable_order"].update(visible_after_failback=True, failback_order={
                        "accepted_http_status": 202, "deferred_during_fence": True,
                        "state": "confirmed", "served_by": "source", "matching_rows": 1,
                    })
                    report.update(return_plan_id=return_plan.plan_id, return_admission=reverse_admission,
                        returned_worker=returned_worker.stop(), forward_route_confirmed=True,
                        forward_profile_stabilization_completed=False)
                    expected_requests = 4
                    private_file(visible / "execution-final.ready", "{}")
                observed = observe(business,
                    business["names"]["src" if outcome == "failback" else "tgt"], journal)
                measurement = reconcile(journal.snapshot(), observed)
                # A known 503 rejection is not data loss. This assertion does
                # not resolve the killed worker's ambiguous command result.
                assert measurement["data_integrity"] == "SATISFIED"
                if outcome == "unknown":
                    assert measurement["counts"]["not_committed_requests"] == 1
                assert measurement["counts"]["confirmed_requests"] == expected_requests + (3 if cdc else 0)
                assert measurement["counts"]["http_error_attempts"] == expected_errors
                stdout, stderr = browser.communicate(timeout=170 if outcome == "failback" else 45)
                browser_collected = True
                browser_result = {"exit_code": browser.returncode}
                if browser.returncode:
                    for user in config["users"].values():
                        stderr = stderr.replace(user["password"], "[redacted]")
                    private_file(visible / "browser-error.log", stderr[-8000:])
                    raise AssertionError("Browser user journey failed; inspect redacted artifact")
                report.update(browser=json.loads(stdout), client_journal=journal.snapshot(),
                    independent_observation=observed, measurement=measurement,
                    worker_trace=worker.events(), worker=worker.stop(), plan_id=plan.plan_id)
                if outcome != "unknown":
                    budget = w["contract"].document["spec"]["availability"]["max_write_admission_pause_ms"]
                    report["direct_write_pause"] = {
                        "forward": write_gate_timing(report["worker_trace"], worker.owner, budget,
                                                     route_confirmed_ns=forward_route_confirmed),
                    }
                    if returned_worker:
                        report["direct_write_pause"]["failback"] = write_gate_timing(
                            returned_worker.events(), returned_worker.owner, budget,
                            route_confirmed_ns=returned_route_confirmed,
                        )
                assert report["browser"]["independent_subjects"] is True
                assert report["browser"]["forward_plan_id"] == plan.plan_id
                if outcome == "failback":
                    assert report["browser"]["resumed_expired_plan"] is True
                for name in ("independent-approval", "execution-status", "mobile"):
                    report[name + "_sha256"] = hashlib.sha256((visible / (name + ".png")).read_bytes()).hexdigest()
    finally:
        if browser and not browser_collected:
            if browser.poll() is None:
                browser.kill()
            stdout, stderr = browser.communicate(timeout=10)
            if browser_result is None or browser.returncode:
                for user in config["users"].values():
                    stderr = stderr.replace(user["password"], "[redacted]")
                private_file(visible / "browser-error.log", stderr[-8000:])
        if worker:
            report["worker_cleanup"] = worker.stop()
            if "worker_trace" not in report:
                report["partial_worker_trace"] = [
                    {key: event[key] for key in ("event", "state", "reason", "action", "monotonic_ns") if key in event}
                    for event in worker.events() if event["owner"] == worker.owner
                ]
                if forward_released_at is not None:
                    report["forward_worker_wait_until_cleanup_seconds"] = round(time.monotonic() - forward_released_at, 3)
        if successor:
            report["successor_cleanup"] = successor.stop()
        if returned_worker:
            report["returned_worker_cleanup"] = returned_worker.stop()
            report["returned_worker_trace"] = [
                {key: event[key] for key in ("event", "state", "action", "monotonic_ns") if key in event}
                for event in returned_worker.events() if event["owner"] == returned_worker.owner
            ]
        edge = getattr(h, "workspace_edge", None)
        if edge:
            report["edge_diagnostics"] = edge.diagnostic_files()
        h.stop_api()
        report["api_starts"] = h.starts
        report["api_exits"] = h.exits
        private_file(artifacts / ("workspace-user-journey-" + outcome + ".json"), json.dumps(report, indent=2))
