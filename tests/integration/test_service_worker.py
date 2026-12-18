"""Workers run admitted handoffs on real PostgreSQL data: the adapter through
the effect ledger, every obligation measured by a probe and signed, the
authority advanced only by the coordinator. One worker holds a handoff at a
time; one that dies during a step is replaced only on proof it is gone."""

from dataclasses import replace
from hashlib import sha256
import json
import os
import asyncio
import ssl
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from contract_world import build_world, profiles
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from handoff_drive import without_transport_control
import httpx
from qualification_fixture_placement import FixturePlacement
from qualification_fixture_clock import observed_database_time
from postgres_business import PROBE_INSERT, SCHEMA, TABLES, Route
import psycopg
from psycopg import sql
import pytest
from sova_security.domain.protection_parity import Availability, ProtectionEndpoint, ProtectionPolicy, ProtectionRequirement
from sova_security.domain.protection_profiles import production_protection_profile
from test_order_http_handoff import http_business as http_business
from test_order_intake import intake_roles as intake_roles
from test_service_control_plane import feeds_complete, register_everything, request_of

from sova.adapters.ed25519_evidence import Ed25519EvidenceSigner
from sova.adapters.postgres_compiled_plans import PostgresCompiledPlans
from sova.adapters.postgres_evidence_observations import observation_text
from sova.adapters.postgres_effects import PostgresEffectJournal
from sova.adapters.postgres_execution import PostgresExecutionOwnership
from sova.adapters.postgres_governance import PostgresSecurityHolds
from sova.adapters.postgres_handoff_probes import PostgresHandoffProbes
from sova.adapters.postgres_migration_programs import PostgresMigrationProgramRepository
from sova.adapters.postgres_plans import PostgresLifecycleRepository
from sova.adapters.postgres_registrations import PostgresRegistrations
from sova.adapters.postgres_verifier_registry import PostgresVerifierRegistry
from sova.adapters.registration.registry_codec import encode
from sova.application.handoff_coordinator import ProtectionBlocked
from sova.application.service_contracts import example_service_contract
from sova.domain import audit_continuity, post_change_slo, retained_restore, telemetry_window
from sova.domain.contracts import ContractError, ResourceScope
from sova.domain.change_impact import PlanReevaluationRequired
from sova.domain.evidence import EvidenceRecord, Gate, RevisionSet, VerificationObligation, VerificationResult
from sova.domain.execution import pending_digest
from sova.domain.migration_program import (CLIENT_COMPLETION_VERIFIER, MigrationArea, MigrationProgramReference,
                                           ProgramRequirement, bind_program_observation, program_run_digest, six_area_program)
from sova.domain.signed_evidence import VerifierTrust
from sova.domain.governance import HoldRelease, SecurityHold
from sova.domain.handoff_authority import HandoffState
from sova.domain.placement import PLACEMENT_ARTIFACT, PLACEMENT_VERIFIER
from sova.domain.service_contracts import ServiceContract
from sova.domain.verifier_registry import VerifierTrustChange
from sova.ports.plans import RepositoryConflict
from sova.service.api import create_app
from sova.service.control_plane import ControlPlane, Principal, Role, Settings
from sova.service.operational_reads import OperationalReadModels
from sova.service.postgres_execution import postgres_factory
from sova.service.program_observation import require_handoff_program_gate
from sova.service.quiescence import KubernetesWorkerQuiescence
from sova.service.worker import AdapterCatalog, Execution, HandoffWorker

pytestmark = pytest.mark.postgres
CHILD = Path(__file__).resolve().parents[1] / "worker_crash_child.py"


def protection_for(tenant, app, now):
    baseline = production_protection_profile()
    source, target = profiles()

    def endpoint(environment, objective):
        return ProtectionEndpoint(
            ResourceScope(tenant, app, environment.profile_id,
                          f"{environment.profile_id}.{objective.objective_id}"),
            str(environment.provider), "test-observation", Availability.AVAILABLE,
            Availability.AVAILABLE, "a" * 64, "b" * 64, environment.fingerprint,
            objective.accepted_verifiers[0],
        )

    requirements = tuple(ProtectionRequirement(
        o.objective_id, o.family, o.objective_id, endpoint(source, o), endpoint(target, o),
    ) for o in baseline.objectives)
    return ProtectionPolicy(tenant, app, 1, requirements, now - timedelta(seconds=1),
                            now + timedelta(minutes=5), baseline.fingerprint)


def admitted(postgres_database, now, business, *, witness_dir, protected=False, pause_budget_ms=None,
             program_gate=False, service_level_policy=None, telemetry_window_policy=None,
             independent_placement=False, client_workload_profile=None, client_completion_budget_ms=None,
             strategy="offline-copy", valid_for=timedelta(minutes=4), tenant_id=None, restore_policy=None, audit_policy=None,
             final_changes_timing=None):
    """A handoff admitted through the service, its evidence producer trusted."""
    dsn, role = postgres_database
    tenant = tenant_id or ("tenant-" + uuid4().hex)
    data = example_service_contract().document
    data["metadata"]["tenant_id"] = tenant
    without_transport_control(data)  # the local reference server has no TLS
    if program_gate:
        data["spec"]["security"]["program_gate_required"] = True
        data["spec"]["availability"]["max_write_admission_pause_ms"] = 60000
        data["spec"]["availability"]["max_client_completion_wait_ms"] = 60000
        data["spec"]["availability"]["min_fenced_intake_receipts"] = 1
    if pause_budget_ms is not None:
        data["spec"]["availability"]["max_write_admission_pause_ms"] = pause_budget_ms
    if client_workload_profile is not None:
        data["spec"]["availability"]["client_workload_profile"] = client_workload_profile
    if client_completion_budget_ms is not None:
        data["spec"]["availability"]["max_client_completion_wait_ms"] = client_completion_budget_ms
    if service_level_policy is not None:
        data["spec"]["availability"]["post_change_slo"] = service_level_policy
    if telemetry_window_policy is not None:
        data["spec"]["availability"][telemetry_window.POLICY_FIELD] = telemetry_window_policy
    if restore_policy is not None:
        data["spec"]["operations"][retained_restore.POLICY_FIELD] = restore_policy
    if audit_policy is not None:
        data["spec"]["operations"][audit_continuity.POLICY_FIELD] = audit_policy
    policy = None
    if protected:
        app = ServiceContract.from_document(data).service_id
        policy = protection_for(tenant, app, now)
        source, target = profiles()
        data["spec"]["security"]["protection_policies"] = [{
            "source_environment": source.profile_id, "target_environment": target.profile_id,
            "policy_sha256": policy.fingerprint,
        }]
    world = build_world(now, contract=ServiceContract.from_document(data), strategy=strategy, valid_for=valid_for)

    def connect():
        return psycopg.connect(dsn, user=role)

    clock = lambda: datetime.now(UTC)  # noqa: E731
    app = world["contract"].service_id
    approved = datetime.now(UTC) - timedelta(seconds=1)
    registry = PostgresVerifierRegistry(connect, tenant_id=tenant, application_id=app)
    registry.publish(VerifierTrustChange(tenant, app, 1, world["trust"], "security-requester",
                                         "security-approver", "Registry attestor", approved,
                                         approved + timedelta(minutes=1)))
    from sova.adapters.file_authority_witness import FileAuthorityWitness

    settings = Settings(registry_verifier_version="registry-attestor-1",
                        evidence_verifier="handoff-verifier-1",
                        evidence_issuer="handoff-producer",
                        protection_evidence_issuer="protection-fixture" if protected else None,
                        placement_evidence_issuer="placement-producer" if independent_placement else None,
                        witness_for=lambda t: FileAuthorityWitness(witness_dir / f"{t}.log",
                                                                   tenant_id=t))
    plane = ControlPlane(connect, settings=settings, clock=clock)
    people = {r: Principal(f"{r.value}-person", tenant, frozenset({r})) for r in Role}
    s = {"plane": plane, "world": world, "people": people, "tenant": tenant,
         "connect": connect, "app": app}
    register_everything(s)
    if policy is not None:
        plane.publish_protection_policy(people[Role.PROTECTION_PUBLISHER], app,
                                        policy.document, expected_revision=0)
    request = request_of(world)
    deadline = now + max(valid_for, timedelta(minutes=6))
    programs = prepare_program(s, registry, request, now, deadline=deadline) if program_gate else None
    if programs:
        request = replace(request, program_reference=programs[2])
    compiled = plane.compile(people[Role.PLANNER], request)
    assert compiled["status"] == "COMPILED", compiled["blockers"]
    plane.approve(people[Role.APPROVER], app, compiled["plan_id"], "approval-1")
    feeds_complete(s, compiled)
    plan = PostgresLifecycleRepository(connect, tenant_id=tenant).get_plan(
        app, compiled["plan_id"])
    key = Ed25519PrivateKey.generate()
    signer = Ed25519EvidenceSigner(key, issuer_id="handoff-producer", key_id="k1")
    scopes = tuple(sorted({o.scope for o in plan.obligations if o.verifier_version == settings.evidence_verifier},
                          key=lambda x: (x.environment_id, x.resource_id)))
    approved = datetime.now(UTC) - timedelta(seconds=1)
    registry.publish(VerifierTrustChange(
        tenant, app, 1, VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex,
                                      scopes, ("handoff-verifier-1",),
                                      approved - timedelta(minutes=1),
                                      approved + timedelta(hours=1)),
        "security-requester", "security-approver", "Worker evidence producer", approved,
        approved + timedelta(minutes=1)))
    unit = plane.admit(people[Role.OPERATOR], app, "approval-1")["unit_digest"]
    names = business["names"]
    route = Route(names["src"])

    def resolve(tenant_id, application_id):
        resources = {"connect": business["connect"], "connect_as": business["connect_as"],
                "source_db": names["src"], "target_db": names["tgt"],
                "scratch_db": names["scratch"], "other_db": names["other"],
                "app_role": business["app"], "writer_roles": (business["app"],
                                                              business["batch"]),
                "tables": TABLES, "schema_sql": SCHEMA, "probe_insert": PROBE_INSERT,
                "route": route, "placement": FixturePlacement(tenant_id, application_id, control_connect=connect)}
        if strategy == "snapshot-cdc":
            resources["source_conninfo"] = business["subscription_conninfo"](names["src"])
            resources["verify_subscription_source"] = business.get("workspace_cloud_source") is not None
            resources["final_changes_timing"] = final_changes_timing
        return resources

    adapter_id = world["manifest"].adapter_id
    catalog = AdapterCatalog({adapter_id: postgres_factory(adapter_id, resolve, cdc=strategy == "snapshot-cdc")})
    return {**s, "settings": settings, "catalog": catalog, "signer": signer, "key": key,
            "unit": unit, "plan": plan, "route": route, "clock": clock, "dsn": dsn,
            "role": role, "policy": policy, "program_gate": programs, "compiled": compiled}


def prepare_program(service, registry, request, now, *, deadline):
    plane, people, world = service["plane"], service["people"], service["world"]
    blocked = plane.compile(people[Role.PLANNER], request)
    assert blocked["status"] == "NEEDS_EVIDENCE"
    missing = next(row for row in blocked["blockers"] if row["code"] == "QUALIFICATION_PROGRAM_REQUIRED")
    run = {key: missing[key] for key in ("cutover_operation_id", "postcheck_operation_id")} | {"run_id": "program-run"}
    source = ResourceScope(service["tenant"], service["app"], world["source"].profile_id, "orders")
    target = replace(source, environment_id=world["target"].profile_id)
    revisions = RevisionSet(*(world[key].fingerprint for key in ("contract", "manifest", "qualification", "snapshot")))
    audited = audit_continuity.POLICY_FIELD in world["contract"].document["spec"]["operations"]
    # The audit baseline has already closed. The new program must be issued before the candidate capture.
    issued_at = now if audited else now - timedelta(seconds=1)
    program = six_area_program(source, target, revisions, issued_at=issued_at, valid_until=deadline)
    client_evidence = VerificationObligation("migration:client-receipts", target, Gate.POSTFLIGHT, CLIENT_COMPLETION_VERIFIER)
    requirements = program.requirements + (ProgramRequirement(MigrationArea.MIGRATION, client_evidence, "Independent client receipts"),)
    if audited:
        audit_evidence = VerificationObligation(audit_continuity.OBLIGATION, target, Gate.PROTECTION, audit_continuity.VERIFIER)
        requirements += (ProgramRequirement(MigrationArea.DESTINATION, audit_evidence, "Independent audit comparison"),)
    service["program_signing_key"] = Ed25519PrivateKey.generate()
    signer = Ed25519EvidenceSigner(service["program_signing_key"], issuer_id="program-verifier", key_id="program-key")
    issuers = {item.obligation.verifier_version: signer.issuer_id for item in requirements}
    if "post_change_slo" in world["contract"].document["spec"]["availability"]:
        slo_key = Ed25519PrivateKey.generate()
        slo_signer = Ed25519EvidenceSigner(slo_key, issuer_id="service-level-observer", key_id="service-level-key")
        issuers[post_change_slo.VERIFIER] = slo_signer.issuer_id
        service["slo_verifier"] = slo_signer, slo_key
        slo_trust = VerifierTrust(slo_signer.issuer_id, slo_signer.key_id, slo_signer.public_key_hex, (target,),
                                  (post_change_slo.VERIFIER,), now - timedelta(seconds=2), deadline)
        registry.publish(VerifierTrustChange(service["tenant"], service["app"], 1, slo_trust, "security-requester",
                                             "security-approver", "Independent HTTPS measurement verifier", now, deadline))
    if telemetry_window.POLICY_FIELD in world["contract"].document["spec"]["availability"]:
        metrics_key = Ed25519PrivateKey.generate()
        metrics = Ed25519EvidenceSigner(metrics_key, issuer_id="metrics-observer", key_id="metrics-key")
        issuers[telemetry_window.VERIFIER] = metrics.issuer_id
        service["telemetry_verifier"] = metrics, metrics_key
        metrics_trust = VerifierTrust(metrics.issuer_id, metrics.key_id, metrics.public_key_hex, (target,),
                                      (telemetry_window.VERIFIER,), now - timedelta(seconds=2), deadline)
        registry.publish(VerifierTrustChange(service["tenant"], service["app"], 1, metrics_trust, "security-requester",
                                             "security-approver", "Independent Prometheus verifier", now, deadline))
    if retained_restore.POLICY_FIELD in world["contract"].document["spec"]["operations"]:
        restore_key = Ed25519PrivateKey.generate()
        restore_signer = Ed25519EvidenceSigner(restore_key, issuer_id="recovery-observer", key_id="recovery-key")
        issuers[retained_restore.VERIFIER] = restore_signer.issuer_id
        service["restore_verifier"] = restore_signer, restore_key
        restore_trust = VerifierTrust(restore_signer.issuer_id, restore_signer.key_id, restore_signer.public_key_hex,
                                      (target,), (retained_restore.VERIFIER,), now - timedelta(seconds=2), deadline)
        registry.publish(VerifierTrustChange(service["tenant"], service["app"], 1, restore_trust, "security-requester",
                                             "security-approver", "Independent retained restore verifier", now, deadline))
    if audited:
        audit_key = Ed25519PrivateKey.generate()
        audit_signer = Ed25519EvidenceSigner(audit_key, issuer_id="audit-observer", key_id="audit-key")
        issuers[audit_continuity.VERIFIER] = audit_signer.issuer_id
        service["audit_verifier"] = audit_signer, audit_key
        audit_trust = VerifierTrust(audit_signer.issuer_id, audit_signer.key_id, audit_signer.public_key_hex,
                                    (target,), (audit_continuity.VERIFIER,), issued_at, deadline)
        registry.publish(VerifierTrustChange(service["tenant"], service["app"], 1, audit_trust, "security-requester",
                                             "security-approver", "Independent recovered audit verifier", now, deadline))
    program = replace(program, requirements=requirements, run_digest=program_run_digest(run),
                      verifier_issuers=tuple(sorted(issuers.items())), service_contract_digest=world["contract"].fingerprint)
    trust = VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex, (target,),
                          tuple(version for version, issuer in issuers.items() if issuer == signer.issuer_id),
                          now - timedelta(seconds=2), deadline)
    registry.publish(VerifierTrustChange(service["tenant"], service["app"], 1, trust, "security-requester",
                                         "security-approver", "Independent program verifier", now, deadline))
    reference = MigrationProgramReference(program.fingerprint, **run)
    plane.register_migration_program(people[Role.REGISTRAR], service["app"], program.fingerprint,
                                     {"program": program.document})
    unbound = replace(reference, postcheck_operation_id="another-postcheck")
    invalid = plane.compile(people[Role.PLANNER], replace(request, program_reference=unbound))
    assert invalid["status"] == "NEEDS_EVIDENCE"
    return program, signer, reference


def publish_program_proofs(h, *, include, client_observation=None, service_level=None, observed_at=None):
    program, signer, reference = h["program_gate"]
    profile = OperationalReadModels([{"tenant_id": h["tenant"], "application_id": h["app"],
                                      "health": None, "cost": None, "migration_program": {
                                          "program_sha256": program.fingerprint, "run": reference.run,
                                          "issuers": dict(program.verifier_issuers),
                                          "contract_sha256": program.service_contract_digest,
                                      }}])
    at = observed_at if observed_at is not None else datetime.now(UTC) - timedelta(milliseconds=1)
    for requirement in program.requirements:
        ob = requirement.obligation
        if not include(ob):
            continue
        summary = {"report_sha256": "a" * 64}
        result = VerificationResult.PASS
        if ob.verifier_version == CLIENT_COMPLETION_VERIFIER:
            assert client_observation is not None
            summary, result = client_observation
        if ob.obligation_id == post_change_slo.OBLIGATION and "post_change_slo" in h["world"]["contract"].document["spec"]["availability"]:
            assert service_level is not None
            summary, result = service_level
        artifact = bind_program_observation(program, program.service_contract_digest, ob.obligation_id, summary, run=reference.run)
        record = EvidenceRecord("fixture-" + uuid4().hex, ob.obligation_id, ob.scope, program.revisions,
                                ob.verifier_version, at, program.valid_until, result, "qualification-observation",
                                sha256(observation_text(artifact).encode()).hexdigest())
        producer = h["slo_verifier"][0] if ob.obligation_id == post_change_slo.OBLIGATION and "slo_verifier" in h else signer
        envelope = producer.sign(record, issued_at=at)
        h["plane"].publish_migration_observation(h["people"][Role.ATTESTOR], h["app"], profile,
                                                {"envelope": envelope.document, "artifact": artifact})
    return profile


def worker(h, owner, **extra):
    return HandoffWorker(h["connect"], settings=h["settings"], catalog=h["catalog"],
                         signer=h["signer"], clock=h["clock"], owner_id=owner, **extra)


def test_a_worker_takes_an_admitted_handoff_to_completion(postgres_database, now, business,
                                                          tmp_path, monkeypatch):
    h = admitted(postgres_database, now, business, witness_dir=tmp_path)
    timings = []
    compared_tables = []
    compare_contents_and_order_effects = PostgresHandoffProbes.compare_contents_and_order_effects

    def compare(probes, tables):
        tables = tuple(tables)
        compared_tables.append(tables)
        return compare_contents_and_order_effects(probes, tables)

    monkeypatch.setattr(PostgresHandoffProbes, "compare_contents_and_order_effects", compare)

    def observe(action, phase, start, elapsed):
        timings.append((action, phase, start, elapsed))
        if phase == "settle_effect":
            raise RuntimeError("The diagnostic receiver is unavailable")

    w = worker(h, "worker-a", operation_timing=observe)
    assert (h["app"], h["unit"]) in w.open_units(h["tenant"])
    record = w.drive(h["tenant"], h["app"], h["unit"])
    assert record.state == HandoffState.HANDOFF_COMPLETE, (record.reason, record.held_from)
    assert h["route"].get() == business["names"]["tgt"]
    assert (h["app"], h["unit"]) not in w.open_units(h["tenant"])  # done: nothing to take
    assert [phase for action, phase, _, _ in timings
            if action == "verify_final_state" and phase != "measure_and_publish_step_evidence"] == [
        "renew_lease", "issue_command", "authorize_reservation", "reserve_effect", "claim_effect",
        "authorize_dispatch", "apply_adapter", "read_adapter", "settle_effect", "advance_authority",
    ]
    assert all(start > 0 and elapsed > 0 for _, _, start, elapsed in timings)
    assert compared_tables == [("idempotency_results", "orders", "work_items")]


def test_failed_order_effects_in_equal_data_block_target_activation(postgres_database, now, business, tmp_path):
    with business["connect"](business["names"]["src"]) as source:
        deleted = source.execute(
            "DELETE FROM public.idempotency_results WHERE (customer, idempotency_key) = "
            "(SELECT customer, idempotency_key FROM public.orders ORDER BY id LIMIT 1)"
        )
        assert deleted.rowcount == 1
    h = admitted(postgres_database, now, business, witness_dir=tmp_path)
    record = worker(h, "worker-with-missing-order-receipt").drive(h["tenant"], h["app"], h["unit"])
    assert record.state == HandoffState.SAFE_HOLD and record.reason == "CONTRACT_BREACH"
    assert record.owner_environment == record.source_environment and not record.activation_possible
    assert h["route"].get() == business["names"]["src"]
    report = h["plane"].plan_worker_evidence(h["people"][Role.AUDITOR], h["app"], h["plan"].plan_id)
    checks = {item["obligation_id"]: item for item in report["checks"]}
    orders = checks["business.ORDER-01"]
    assert orders["state"] == "fail"
    assert checks["data.orders"]["state"] == "pass"
    assert checks["data.idempotency_results"]["state"] == "pass"
    assert orders["artifact_digest"] != checks["data.orders"]["artifact_digest"]
    lifecycle = PostgresLifecycleRepository(h["connect"], tenant_id=h["tenant"])
    with lifecycle.transaction() as conn:
        assert conn.execute("""SELECT count(*) FROM sova_control.effects
            WHERE application_id=%s AND command_document->>'action' IN ('activate_target','commit_route')""",
            (h["app"],)).fetchone() == (0,)


@pytest.mark.parametrize("scenario", ["approved", "outside", "revoked"])
def test_independent_placement_evidence_gates_the_real_worker(postgres_database, now, business, tmp_path, scenario):
    from oidc_fixture import AUDIENCE, ISSUER, Issuer
    from sova.service.auth import BearerAuthenticator

    h = admitted(postgres_database, now, business, witness_dir=tmp_path, independent_placement=True)
    plane, p, app, tenant, plan = (h[key] for key in ("plane", "people", "app", "tenant", "plan"))
    w = worker(h, "worker-a")
    requirements = {o.obligation_id: o for o in plan.obligations if o.verifier_version == PLACEMENT_VERIFIER}
    assert set(requirements) == {"residency.business_data", "residency.backups", "residency.audit"}
    signer = Ed25519EvidenceSigner(Ed25519PrivateKey.generate(), issuer_id="placement-producer", key_id="placement-key")
    registry = PostgresVerifierRegistry(h["connect"], tenant_id=tenant, application_id=app)
    approved = datetime.now(UTC) - timedelta(seconds=1)
    trust = VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex,
                          tuple(sorted({o.scope for o in requirements.values()}, key=lambda o: o.resource_id)),
                          (PLACEMENT_VERIFIER,), approved - timedelta(minutes=1), approved + timedelta(hours=1))
    registry.publish(VerifierTrustChange(tenant, app, 1, trust, "security-requester", "security-approver",
                                         "Independent placement observer", approved, approved + timedelta(minutes=1)))
    copied_key = Ed25519EvidenceSigner(h["key"], issuer_id=signer.issuer_id, key_id="copied-worker-key")
    registry.publish(VerifierTrustChange(tenant, app, 1, replace(trust, key_id=copied_key.key_id,
                            public_key_hex=copied_key.public_key_hex), "security-requester", "security-approver",
                            "Fixture emulates two channels reusing one actual key", approved, approved + timedelta(minutes=1)))

    def body(obligation_id, *, coverage="complete", zone="approved-zone-a", result=VerificationResult.PASS,
             producer=signer, wrong_plan=False, expired=False):
        ob = requirements[obligation_id]
        at = datetime.now(UTC) - (timedelta(seconds=2) if expired else timedelta(milliseconds=1))
        artifact = {"schema": PLACEMENT_ARTIFACT, "plan_digest": "e" * 64 if wrong_plan else plan.fingerprint,
                    "compiled_digest": plan.origin_plan_digest, "category": obligation_id.split(".", 1)[1],
                    "coverage": coverage, "assets": [{"asset_id": "private-resource", "zone": zone,
                                                       "observation_sha256": "a" * 64}]}
        record = EvidenceRecord("placement-" + uuid4().hex, obligation_id, ob.scope, plan.revisions,
                                PLACEMENT_VERIFIER, at, at + (timedelta(seconds=1) if expired else timedelta(minutes=3)),
                                result, PLACEMENT_ARTIFACT, sha256(observation_text(artifact).encode()).hexdigest())
        return {"envelope": producer.sign(record, issued_at=at).document, "artifact": artifact}

    waiting = w.drive(tenant, app, h["unit"])
    assert waiting.next_operation == 0 and waiting.state == HandoffState.SOURCE_ACTIVE
    assert h["route"].get() == business["names"]["src"]
    assert not any(row["obligation_id"].startswith("residency.") for row in plane.evidence(p[Role.AUDITOR], app)["evidence"])

    oid = Issuer()
    authenticator = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=oid.jwks)
    path = f"/v1/tenants/{tenant}/applications/{app}/plans/{plan.plan_id}/placement-observations"
    audit_headers, attest_headers = oid.token(tenant, "auditor"), oid.token(tenant, "attestor")
    with TestClient(create_app(plane, authenticator)) as client:
        def report():
            response = client.get(path, headers=audit_headers)
            assert response.status_code == 200
            assert response.json()["authorizes_execution"] is False
            return {row["obligation_id"]: row["observation_result"] for row in response.json()["requirements"]}

        audit = "residency.audit"
        assert report() == dict.fromkeys(requirements, "unknown")
        assert client.post(path, headers=audit_headers, json=body(audit)).status_code == 403
        assert client.post(path, headers=oid.token("wrong-tenant", "attestor"), json=body(audit)).status_code == 403
        for invalid in (body(audit, producer=h["signer"]), body(audit, wrong_plan=True),
                        body(audit, expired=True), body(audit, coverage="incomplete"),
                        body(audit, zone="forbidden-zone")):
            rejected = client.post(path, headers=attest_headers, json=invalid)
            assert rejected.status_code == 422, rejected.json()
        common_key = client.post(path, headers=attest_headers, json=body(audit, producer=copied_key))
        assert common_key.status_code == 422 and "separate signing key material" in common_key.json()["error"]
        forged = body(audit)
        forged["artifact"]["assets"][0]["observation_sha256"] = "b" * 64
        assert client.post(path, headers=attest_headers, json=forged).status_code == 422
        with pytest.raises(ContractError, match="plan inventory"):
            plane.attest(p[Role.ATTESTOR], body(audit)["envelope"])

        unknown = body(audit, coverage="incomplete", result=VerificationResult.UNKNOWN)
        assert client.post(path, headers=attest_headers, json=unknown).status_code == 201
        assert w.drive(tenant, app, h["unit"]).next_operation == waiting.next_operation
        for ob in requirements:
            wrong_zone = scenario == "outside" and ob == audit
            from sova.interfaces.placement_evidence import sign_placement

            inventory = {"category": ob.split(".", 1)[1], "coverage": "complete",
                         "observed_at": (datetime.now(UTC) - timedelta(milliseconds=1)).isoformat(),
                         "assets": [{"asset_id": "private-resource", "observation_sha256": "a" * 64,
                                     "zone": "forbidden-zone" if wrong_zone else "approved-zone-a"}]}
            detail = plane.plan_detail(p[Role.AUDITOR], app, plan.plan_id)
            with pytest.raises(ContractError, match="frozen digests"):
                sign_placement(detail, inventory, expect_plan_digest="f" * 64, signer=signer,
                               now=datetime.now(UTC), valid_minutes=5)
            payload = sign_placement(detail, inventory, expect_plan_digest=plan.fingerprint, signer=signer,
                                     now=datetime.now(UTC), valid_minutes=5)
            receipt = client.post(path, headers=attest_headers, json=payload)
            assert receipt.status_code == 201, receipt.text
            assert client.post(path, headers=attest_headers, json=payload).json() == receipt.json()
        assert report() == {ob: "fail" if scenario == "outside" and ob == audit else "pass" for ob in requirements}
        if scenario == "revoked":
            rotated_at = datetime.now(UTC) - timedelta(milliseconds=1)
            registry.publish(VerifierTrustChange(tenant, app, 2, replace(trust, revoked=True), "security-requester",
                                                 "security-approver", "Revoke the placement key", rotated_at,
                                                 rotated_at + timedelta(minutes=1)))
            assert report() == dict.fromkeys(requirements, "unknown")

    if scenario == "revoked":
        with pytest.raises(PlanReevaluationRequired):
            w.drive(tenant, app, h["unit"])
        assert plane.status(p[Role.AUDITOR], app, h["unit"])["state"] == HandoffState.SOURCE_ACTIVE
    else:
        result = w.drive(tenant, app, h["unit"])
        assert result.state == (HandoffState.HANDOFF_COMPLETE if scenario == "approved" else HandoffState.SAFE_HOLD)
    assert h["route"].get() == business["names"]["tgt" if scenario == "approved" else "src"]


def test_opted_in_worker_requires_current_and_causal_program_evidence(
        postgres_database, now, tmp_path, request, intake_roles, capsys, monkeypatch):
    from contextlib import ExitStack
    from qualification_orders import application as order_app, observe as read_orders, serve
    from qualification_postgres import certificates
    from qualification_runtime import private_file
    from sova.adapters.postgres_effects import PostgresEffectJournal, read_handoff_admission_window
    from sova.domain.migration_program import write_admission_pause_bound_ms
    from sova.qualification.__main__ import main as qualification_cli
    from sova.qualification.client_completion import build_completion_report, read_fenced_intake_witness
    from sova.qualification.http_orders import OrderHttpClient
    from sova.qualification.order_gateway import order_gateway
    from sova.qualification.order_intake_worker import OrderIntakeDispatcher
    from sova.qualification.requests import OrderIntent, RequestJournal, receipt_matches
    from sova.qualification.service_level import measure_parallel_window, service_level_observation

    independent = os.environ.get("SOVA_TEST_PROGRAM_INDEPENDENT") == "1"
    if independent:
        from test_order_intake import independent_business

        business = independent_business(postgres_database[0])
    else:
        business = request.getfixturevalue("http_business")
    policy = {"probe_sha256": sha256(b"TLS GET /orders exact previously committed receipt").hexdigest(),
              "window_seconds": 10, "minimum_requests": 8, "latency_ms": 500,
              "maximum_error_ppm": 0, "minimum_within_latency_ppm": 950_000, "maximum_traffic_drop_ppm": 0,
              "maximum_concurrency": 2}
    workload = sha256(b"one order before cutover and one durably admitted during the write pause").hexdigest()
    workload_profile = {"sha256": workload, "scheduled_requests": 2, "max_first_upload_delay_ms": 1000}
    stack = ExitStack()
    request.addfinalizer(stack.close)
    metrics_image = os.environ.get("SOVA_TEST_PROGRAM_TELEMETRY_IMAGE")
    metrics_policy = None
    restore_drill = None
    fixture_exclusions = set()
    if metrics_image and os.environ.get("SOVA_TEST_RETAINED_HANDOFF_TOOLS"):
        from test_retained_restore_handoff import (
            RehearsalAudit, capture_rehearsal, plan_restore_drill, publish_audit, publish_restore,
        )

        restore_drill = plan_restore_drill(tmp_path)
        fixture_exclusions.update((retained_restore.OBLIGATION, audit_continuity.OBLIGATION))
    if metrics_image:
        from test_telemetry_window_live import scraped_canaries, telemetry_commands

        assert independent, "Same-run telemetry requires independent TLS business databases"
        fixture_exclusions.add(telemetry_window.OBLIGATION)
        metric_scopes = {}
        revisions = {"source": "a" * 64, "target": "b" * 64}
        policy_file, _, _, changes, _, _, gap, _, wait_target_scrapes = stack.enter_context(
            scraped_canaries(tmp_path, metrics_image, metric_scopes, revisions))
        metrics_policy = {
            "backend_sha256": sha256(policy_file.read_bytes()).hexdigest(),
            "window_seconds": 3, "minimum_successes": 1, "require_success_only": True,
            "maximum_sample_gap_ms": 2100,
            "environments": {
                environment.profile_id: {"deployment_digest": revisions[side], "health_route": "/health"}
                for side, environment in zip(revisions, profiles(), strict=True)
            },
        }
    def admit_case(audit_policy=None):
        return admitted(postgres_database, datetime.now(UTC) if audit_policy else now, business,
                        witness_dir=tmp_path, program_gate=True, service_level_policy=policy,
                        client_workload_profile=workload_profile, telemetry_window_policy=metrics_policy,
                        tenant_id=restore_drill[0]["tenant_id"] if restore_drill else None,
                        restore_policy=restore_drill[2] if restore_drill else None, audit_policy=audit_policy)

    if restore_drill:
        scope, bucket, archive_policy = restore_drill
        audit = RehearsalAudit(admit_case)
        rehearsal = capture_rehearsal(tmp_path, scope, bucket, audit=audit)
        h = audit.plan
    else:
        h = admit_case()
    lifecycle = PostgresLifecycleRepository(h["connect"], tenant_id=h["tenant"])
    holds = PostgresSecurityHolds(h["connect"], tenant_id=h["tenant"])
    program, _, reference = h["program_gate"]

    def publish_fixtures(*, include, **kwargs):
        return publish_program_proofs(
            h, include=lambda item: include(item) and item.obligation_id not in fixture_exclusions, **kwargs)

    if metrics_image:
        with changes:
            metric_scopes.update(source=program.source_scope, target=program.target_scope)
        wait_target_scrapes(present=True)
        collect_window = telemetry_commands(tmp_path / "program-telemetry", h, policy_file, capsys)
        metrics_model = publish_fixtures(include=lambda _: False)

        def publish_live_window(label, *, result="pass"):
            signed, _ = collect_window(label, result=result)
            assert signed["artifact"]["run"] == reference.run
            published = h["plane"].publish_migration_observation(
                h["people"][Role.ATTESTOR], h["app"], metrics_model, signed)
            assert published["authorizes_execution"] is False
            return signed

    def open_hold(hold_id):
        with lifecycle.transaction() as conn:
            raised_at, = conn.execute("SELECT clock_timestamp()").fetchone()
        hold = SecurityHold(hold_id, program.target_scope, "security", "Controlled review hold", raised_at)
        holds.open_hold(hold)
        return hold

    def release_hold(hold):
        holds.release_hold(h["app"], HoldRelease(
            hold.hold_id, hold.scope, program.revisions, 1, "incident-owner", "release-approver",
            "Incident reviewed", "release-proof", "e" * 64, hold.raised_at, hold.raised_at + timedelta(minutes=5),
        ))

    client_journal = RequestJournal.create(tmp_path / "program-client.sqlite", run_id=reference.run_id,
                                          tenant_id=h["tenant"], profile_digest=workload, capture_uploads=True)
    stack.callback(client_journal.close)
    client_token = uuid4().hex
    tls = tmp_path / "program-https"
    tls.mkdir(mode=0o700)
    certificates(tls)
    sides = {business["names"][side]: label for side, label in (("src", "source"), ("tgt", "target"))}
    origin = stack.enter_context(serve(order_app(business, h["route"], client_journal.scope, client_token,
                                               database_sides=sides),
        certificate=tls / "server/server.pem", key=tls / "server/server-key.pem"))
    with httpx.Client(timeout=5, trust_env=False) as untrusted:
        with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
            untrusted.get(origin + "/healthz")
    secure = stack.enter_context(httpx.Client(timeout=5, follow_redirects=False, trust_env=False,
        verify=ssl.create_default_context(cafile=str(tls / "ca.pem"))))
    client = OrderHttpClient(origin, bearer_token=client_token, journal=client_journal, client=secure)
    intake, _ = intake_roles(h["tenant"], reference.run_id)
    dispatch, _ = intake_roles(h["tenant"], reference.run_id, dispatch=True)
    observer, observer_role = intake_roles(h["tenant"], reference.run_id, observe_only=True)
    with psycopg.connect(postgres_database[0], autocommit=True) as admin:
        who = sql.Identifier(observer_role)
        for grant in (
            "GRANT USAGE ON SCHEMA sova_control TO {}",
            "GRANT SELECT(tenant_id,application_id,plan_digest,document) ON sova_control.handoff_authority TO {}",
            "GRANT SELECT(tenant_id,application_id,idempotency_key,operation_id,command_document,fingerprint,status,revision,observation_document) ON sova_control.effects TO {}",
            "GRANT SELECT(tenant_id,application_id,idempotency_key,recorded_at,status,revision,observation_document) ON sova_control.effect_events TO {}",
        ):
            admin.execute(sql.SQL(grant).format(who))
    edge_token = uuid4().hex
    gateway = order_gateway(origin, ca_file=str(tls / "ca.pem"), bearer_token=client_token,
                            tenant=h["tenant"], run=reference.run_id, client_token=edge_token, intake=intake)
    admission_origin = stack.enter_context(serve(gateway, certificate=tls / "server/server.pem",
                                              key=tls / "server/server-key.pem", lifespan=True))
    durable = OrderHttpClient(admission_origin, bearer_token=edge_token, journal=client_journal,
                              client=secure, durable_intake=True)
    first = OrderIntent("before", "verification-client", "before", "31.01")
    client_journal.record_offer(first, offered_ns=time.monotonic_ns())
    assert client.submit(first) == 200

    def measure(side, scope):
        async def with_verified_tls():
            async with httpx.AsyncClient(timeout=4, verify=ssl.create_default_context(cafile=str(tls / "ca.pem")),
                                        trust_env=False, follow_redirects=False) as transport:
                async def probe():
                    response = await transport.get(origin + "/orders", headers={"authorization": "Bearer " + client_token,
                        "x-qualification-tenant": h["tenant"], "x-qualification-run": reference.run_id},
                        params={"customer": first.customer, "idempotency_key": first.idempotency_key})
                    return (response.status_code == 200 and response.headers.get("x-sova-side") == side
                            and receipt_matches(response.json(), {"customer": first.customer,
                                                    "idempotency_key": first.idempotency_key, "amount": first.amount}))
                return await measure_parallel_window(reference, scope, policy, requests=10, probe=probe)
        return asyncio.run(with_verified_tls())

    before_slo, before_raw = measure("source", program.source_scope)
    programs = PostgresMigrationProgramRepository(lifecycle)
    other_plan = replace(h["plan"], plan_id="other-handoff")
    with pytest.raises(RepositoryConflict, match="already bound"):
        with lifecycle.transaction() as conn:
            lifecycle._save_plan(conn, other_plan)
            programs._bind_handoff(conn, other_plan, h["program_gate"][0].fingerprint)
    with lifecycle.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM sova_control.plans WHERE plan_id='other-handoff'").fetchone() == (0,)
    w = worker(h, "program-worker")
    drive = lambda: w.drive(h["tenant"], h["app"], h["unit"])  # noqa: E731
    with pytest.raises(ProtectionBlocked, match="observations are incomplete"):
        drive()
    assert h["route"].get() == business["names"]["src"]
    publish_fixtures(include=lambda ob: ob.due_gate <= Gate.PREFLIGHT)
    if restore_drill:
        with pytest.raises(ProtectionBlocked, match="observations are incomplete"):
            drive()
        assert h["route"].get() == business["names"]["src"]
        with business["connect_as"](business["names"]["src"], business["app"]) as source_db:
            assert source_db.execute(
                "SELECT has_table_privilege(current_user,'public.orders','INSERT')").fetchone() == (True,)
        signed_restore, restore_summary = publish_restore(tmp_path, h, metrics_model, rehearsal, archive_policy, capsys)
        with pytest.raises(ProtectionBlocked, match="observations are incomplete"):
            drive()
        assert h["route"].get() == business["names"]["src"]
        with business["connect_as"](business["names"]["src"], business["app"]) as source_db:
            assert source_db.execute(
                "SELECT has_table_privilege(current_user,'public.orders','INSERT')").fetchone() == (True,)
        signed_audit = publish_audit(tmp_path, h, metrics_model, audit, capsys)
        assert signed_audit["envelope"]["issuer_id"] != signed_restore["envelope"]["issuer_id"]
    if metrics_image:
        publish_live_window("before-fence")
    with pytest.raises(ProtectionBlocked, match="predates its required handoff step"):
        drive()
    assert h["route"].get() == business["names"]["src"]
    if not restore_drill:
        release_hold(open_hold("preflight-review"))
        denied = ("observations are incomplete" if metrics_image else "collected after the latest security hold release")
        with pytest.raises(ProtectionBlocked, match=denied):
            drive()
        assert h["route"].get() == business["names"]["src"]
    with lifecycle.transaction() as conn:
        with pytest.raises(ContractError, match="timestamps are incomplete"):
            read_handoff_admission_window(conn, h["plan"])
        fenced = conn.execute("""SELECT status FROM sova_control.effects
            WHERE tenant_id=%s AND application_id=%s AND operation_id=%s
              AND command_document->>'action'='fence_source_writes'""",
            (h["tenant"], h["app"], h["plan"].plan_id)).fetchall()
    assert fenced == [("confirmed_applied",)]
    during = OrderIntent("during", "verification-client", "during", "29.03")
    client_journal.record_offer(during, offered_ns=time.monotonic_ns())
    assert durable.submit(during) == 202
    assert durable.lookup(during) == 200
    assert client_journal.snapshot()["outcomes"][-1]["receipt"]["state"] == "accepted"
    with pytest.raises(ContractError, match="independent read-only intake role"):
        read_fenced_intake_witness(intake.connect, reference=reference, plan=h["plan"])
    with psycopg.connect(postgres_database[0], autocommit=True) as admin:
        for privilege in (
            "UPDATE(can_dispatch) ON sova_order_intake.run_roles",
            "UPDATE(document) ON sova_control.handoff_authority",
            "DELETE ON sova_control.effects",
            "TRUNCATE ON sova_control.effect_events",
            "CREATE ON SCHEMA sova_control",
        ):
            acl = sql.SQL(privilege)
            admin.execute(sql.SQL("GRANT {} TO {}").format(acl, who))
            try:
                with pytest.raises(ContractError, match="independent read-only intake role"):
                    read_fenced_intake_witness(observer.connect, reference=reference, plan=h["plan"])
            finally:
                admin.execute(sql.SQL("REVOKE {} FROM {}").format(acl, who))
    fenced_intake = read_fenced_intake_witness(observer.connect, reference=reference, plan=h["plan"])
    assert len(fenced_intake["admissions"]) == 1
    assert fenced_intake["admissions"][0]["idempotency_key"] == during.idempotency_key
    if independent:
        from qualification_intake_cli import capture_receipt_program

        cli_intake = capture_receipt_program(tmp_path, request, capsys, postgres_database, business, h, observer_role)
    publish_fixtures(include=lambda ob: ob.due_gate <= Gate.PREFLIGHT)
    if metrics_image:
        activation_window = publish_live_window("before-activation")
    with pytest.raises(ProtectionBlocked, match="observations are incomplete"):
        drive()
    assert h["route"].get() == business["names"]["tgt"]
    with pytest.raises(ContractError, match="before destination activation"):
        read_fenced_intake_witness(observer.connect, reference=reference, plan=h["plan"])

    async def dispatch_order():
        async with httpx.AsyncClient(verify=ssl.create_default_context(cafile=str(tls / "ca.pem")), trust_env=False) as transport:
            return await OrderIntakeDispatcher(dispatch, origin, bearer_token=client_token, client=transport).tick()

    assert asyncio.run(dispatch_order()) == "confirmed"
    assert durable.lookup(during) == 200
    assert client_journal.snapshot()["outcomes"][-1]["receipt"]["state"] == "confirmed"
    assert client.lookup(first) == 200
    final_readback = read_orders(business, business["names"]["tgt"], client_journal)
    plan = h["plan"]
    roles = ("pause_admission", "activate_target", "commit_route")
    with lifecycle.transaction() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        rows = conn.execute("""SELECT fingerprint,command_document,status,revision,observation_document
            FROM sova_control.effects WHERE tenant_id=%s AND application_id=%s AND operation_id=%s
                AND command_document->>'action'=ANY(%s::text[]) AND status='confirmed_applied'""",
                            (h["tenant"], h["app"], plan.plan_id, list(roles))).fetchall()
        admission_window = read_handoff_admission_window(conn, plan)
    assert len(rows) == 3 and {row[1]["action"] for row in rows} == set(roles)
    by_action = {row[1]["action"]: PostgresEffectJournal._decode(row) for row in rows}
    receipts = dict(reference=reference, plan=plan, workload_profile_digest=workload, scheduled=2,
                    journal=client_journal.snapshot(), database_readback=final_readback,
                    authority_effects=tuple(by_action[role] for role in roles),
                    admission_window=admission_window, fenced_intake=fenced_intake,
                    availability=h["world"]["contract"].document["spec"]["availability"])
    real_receipt, verdict, private_report = build_completion_report(**receipts)
    assert verdict == VerificationResult.PASS and real_receipt["scheduled"] == 2
    assert real_receipt["workload_profile_sha256"] == workload
    assert json.loads(private_report)["required_workload_profile"] == workload_profile
    upload_delay = real_receipt["maximum_first_upload_delay_ms"]
    assert 1 <= upload_delay <= workload_profile["max_first_upload_delay_ms"]
    missing_upload = receipts["journal"] | {"uploads": []}
    _, verdict, _ = build_completion_report(**(receipts | {"journal": missing_upload}))
    assert verdict == VerificationResult.UNKNOWN
    missing_order = final_readback | {
        "orders": [row for row in final_readback["orders"] if row["idempotency_key"] != during.idempotency_key],
    }
    for complete, expected in ((True, VerificationResult.FAIL), (False, VerificationResult.UNKNOWN)):
        result, verdict, private = build_completion_report(**(receipts | {
            "database_readback": missing_order | {"complete": complete},
        }))
        assert verdict == expected and result == {"report_sha256": sha256(private).hexdigest()}
    prior_offer, remaining_offer = receipts["journal"]["offers"]
    delayed = receipts["journal"] | {"offers": [prior_offer | {"offered_ns": prior_offer["offered_ns"] - 2 * 10**9}, remaining_offer]}
    failure, verdict, _ = build_completion_report(**(receipts | {"journal": delayed}))
    assert verdict == VerificationResult.FAIL
    assert failure["first_upload_overage"]["completed_requests"] == 2
    assert failure["first_upload_overage"]["late_requests"] == 1
    assert failure["first_upload_overage"]["workload_profile_sha256"] == workload
    assert failure["first_upload_overage"]["maximum_delay_ms"] >= 2000
    shifted = receipts["journal"] | {"offers": [
        row | {"offered_ns": row["offered_ns"] - 2 * 10**9} for row in receipts["journal"]["offers"]
    ]}
    schedule_budget = dict(receipts["availability"], client_workload_profile=workload_profile | {
        "max_first_upload_delay_ms": upload_delay + 2500,
    })
    delayed_summary, verdict, _ = build_completion_report(**(receipts | {"journal": shifted, "availability": schedule_budget}))
    assert verdict == VerificationResult.PASS
    assert delayed_summary["maximum_completion_ms"] >= real_receipt["maximum_completion_ms"] + 1999
    tighter = schedule_budget | {"max_client_completion_wait_ms": real_receipt["maximum_completion_ms"] + 1000}
    _, verdict, _ = build_completion_report(**(receipts | {"journal": shifted, "availability": tighter}))
    assert verdict == VerificationResult.FAIL
    assert real_receipt["fenced_intake"]["confirmed"] == 1
    assert real_receipt["database_reconciled"] == real_receipt["first_attempt_accepted"] == 2
    unobserved, unavailable, _ = build_completion_report(**(receipts | {"fenced_intake": None}))
    assert unavailable == VerificationResult.UNKNOWN and set(unobserved) == {"report_sha256"}
    bound = write_admission_pause_bound_ms(admission_window)
    assert bound == real_receipt["write_admission_pause_ms"] > 0
    failed_budget = dict(receipts["availability"], max_write_admission_pause_ms=bound - 1)
    _, verdict, _ = build_completion_report(**(receipts | {"availability": failed_budget}))
    assert verdict == VerificationResult.FAIL
    with pytest.raises(ContractError, match="another run or workload"):
        build_completion_report(**(receipts | {"reference": replace(reference, run_id="foreign-run")}))
    with pytest.raises(ContractError, match="differs from the registered profile"):
        build_completion_report(**(receipts | {"workload_profile_digest": "0" * 64}))
    missing, verdict, _ = build_completion_report(**(receipts | {"scheduled": 3}))
    assert verdict == VerificationResult.UNKNOWN and set(missing) == {"report_sha256"}
    if parent := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS"):
        private_file(Path(parent) / "independent-program-client-report.json", private_report.decode())
        private_file(Path(parent) / "independent-program-client-observation.json", json.dumps(real_receipt))
    cutover = by_action["commit_route"]
    early_postflight = cutover.observation.observed_at
    assert early_postflight < admission_window[1]
    publish_fixtures(include=lambda ob: ob.due_gate == Gate.POSTFLIGHT,
                           client_observation=(real_receipt, VerificationResult.PASS), observed_at=early_postflight,
                           service_level=({"report_sha256": sha256(before_raw).hexdigest()}, VerificationResult.UNKNOWN))
    with pytest.raises(ProtectionBlocked, match="predates its required handoff step"):
        drive()
    after_slo, after_raw = measure("target", program.target_scope)
    if metrics_image:
        publish_live_window("after-route")
    qualified_slo = service_level_observation(policy, before_slo, after_slo)
    assert post_change_slo.brackets_cutover(qualified_slo, admission_window[1], pause_at=admission_window[0])
    cli_files = {"program": json.dumps(program.document), "contract": h["world"]["contract"].canonical,
                 "run-binding": json.dumps(reference.document), "source-report": before_raw.decode(), "target-report": after_raw.decode()}
    cli_args = ["post-change-slo"]
    for field, contents in cli_files.items():
        path = private_file(tmp_path / f"slo-{field}.json", contents)
        cli_args.extend(("--" + field, str(path)))
    cli_args.extend(("--source-report-sha256", before_slo["report_sha256"], "--target-report-sha256"))
    assert qualification_cli(cli_args + ["0" * 64]) == 2
    denied = capsys.readouterr()
    assert not denied.out and "invalid or unavailable" in denied.err
    assert qualification_cli(cli_args + [after_slo["report_sha256"]]) == 0
    generated = json.loads(capsys.readouterr().out)
    assert generated["signed"] is generated["authorizes_execution"] is False
    assert generated["artifact"] == bind_program_observation(program, program.service_contract_digest,
        post_change_slo.OBLIGATION, qualified_slo, run=reference.run)
    too_early = early_postflight
    premature_target = after_slo | {"started_at": too_early.isoformat(),
                                    "ended_at": (too_early + timedelta(seconds=policy["window_seconds"])).isoformat()}
    signed_too_early = service_level_observation(policy, before_slo, premature_target)
    publish_fixtures(include=lambda ob: ob.due_gate == Gate.POSTFLIGHT,
                           client_observation=(real_receipt, VerificationResult.PASS),
                           service_level=(signed_too_early, VerificationResult.PASS))
    with pytest.raises(ProtectionBlocked, match="must bracket the confirmed traffic handoff"):
        drive()
    shortened_sample = real_receipt | {field: 1 for field in (
        "scheduled", "first_attempt_accepted", "client_confirmed", "database_reconciled",
    )}
    for wrong in (shortened_sample, real_receipt | {"workload_profile_sha256": "0" * 64},
                  real_receipt | {"maximum_first_upload_delay_ms": 1001}):
        with pytest.raises(ContractError, match="does not match the registered program"):
            publish_fixtures(include=lambda ob: ob.verifier_version == CLIENT_COMPLETION_VERIFIER,
                                   client_observation=(wrong, VerificationResult.PASS))
    shortened = {**real_receipt, "write_admission_pause_ms": bound - 1}
    publish_fixtures(include=lambda ob: ob.due_gate == Gate.POSTFLIGHT,
                           client_observation=(shortened, VerificationResult.PASS),
                           service_level=(qualified_slo, VerificationResult.PASS))
    with pytest.raises(ProtectionBlocked, match="must match the durable write window"):
        drive()
    stamp = datetime.fromisoformat(real_receipt["fenced_intake"]["fenced_at"]) + timedelta(microseconds=1)
    mismatched_fence = real_receipt | {"fenced_intake": real_receipt["fenced_intake"] | {"fenced_at": stamp.isoformat()}}
    publish_fixtures(include=lambda ob: ob.verifier_version == CLIENT_COMPLETION_VERIFIER,
                           client_observation=(mismatched_fence, VerificationResult.PASS))
    with pytest.raises(ProtectionBlocked, match="must match the durable write window"):
        drive()
    publish_fixtures(include=lambda ob: ob.due_gate == Gate.POSTFLIGHT,
                           client_observation=(failure, VerificationResult.FAIL),
                           service_level=(qualified_slo, VerificationResult.PASS))
    with pytest.raises(ProtectionBlocked, match="Required program observations have not passed"):
        drive()
    profile = publish_fixtures(include=lambda ob: ob.due_gate == Gate.POSTFLIGHT
                                     and ob.obligation_id != post_change_slo.OBLIGATION,
                                     client_observation=(real_receipt, VerificationResult.PASS))
    if independent:
        from qualification_intake_cli import sign_and_publish_receipt_program

        signed_client = sign_and_publish_receipt_program(cli_intake, capsys, business, h, client_journal, profile)

    def publish_actual_slo(after, raw):
        from oidc_fixture import AUDIENCE, ISSUER, Issuer
        from sova.service.auth import BearerAuthenticator

        files = tmp_path / ("slo-publication-" + uuid4().hex)
        files.mkdir(mode=0o700)
        publisher, key = h["slo_verifier"]
        key_file, output = files / "offline-key", files / "signed-slo.json"
        key_file.touch(mode=0o600)
        key_file.write_text(key.private_bytes_raw().hex())
        target_file = private_file(files / "measurement.json", raw.decode())
        arguments = cli_args[1:].copy()
        arguments[arguments.index("--target-report") + 1] = str(target_file)
        command = ["sign-post-change-slo", *arguments, after["report_sha256"], "--key-file", str(key_file),
                   "--key-id", publisher.key_id, "--issuer", publisher.issuer_id, "--output", str(output)]
        try:
            assert qualification_cli(command) == 0
        finally:
            key_file.unlink(missing_ok=True)
        summary = json.loads(capsys.readouterr().out)
        assert summary["signed"] is True and summary["authorizes_execution"] is False
        signed = json.loads(output.read_text())
        assert signed["envelope"]["evidence"]["observed_at"] == after["ended_at"]
        issuer = Issuer()
        authenticate = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=issuer.jwks)
        url = f"/v1/tenants/{h['tenant']}/applications/{h['app']}/migration-observations"
        with TestClient(create_app(h["plane"], authenticate, operational_reads=profile)) as api:
            first = api.post(url, headers=issuer.token(h["tenant"], "attestor"), json=signed)
            assert first.status_code == 201 and first.json()["evidence_id"] == summary["evidence_id"]
            assert api.post(url, headers=issuer.token(h["tenant"], "attestor"), json=signed).json() == first.json()
        return signed

    after_slo, after_raw = measure("target", program.target_scope)
    qualified_slo = service_level_observation(policy, before_slo, after_slo)
    signed_slo = publish_actual_slo(after_slo, after_raw)
    auditor = h["people"][Role.AUDITOR]
    def report():
        return h["plane"].migration_readiness(auditor, h["app"], profile)["report"]["run_verification"]
    if metrics_image:
        gap.set()
        try:
            wait_target_scrapes(present=False)
            missing_window = publish_live_window("target-series-missing", result="unknown")
            assert report()["status"] == "incomplete"
            with pytest.raises(ProtectionBlocked, match="Required program observations have not passed"):
                drive()
            assert h["route"].get() == business["names"]["tgt"]
            before_recovery = h["plane"].plan_detail(auditor, h["app"], h["plan"].plan_id)["recorded_gate_checks"]
            assert [item["phase"] for item in before_recovery] == ["before_activation"]
        finally:
            gap.clear()
        wait_target_scrapes(present=True)
        stabilization_window = publish_live_window("before-stabilization")
    assert report()["reason"] == "postcheck_unverified"
    assert drive().state == HandoffState.HANDOFF_COMPLETE
    verified = report()
    assert verified["status"] == "verified" and all(len(value) == 64 for value in verified["phase_receipts"].values())
    assert len(set(verified["phase_receipts"].values())) == 2
    current = h["plane"].migration_readiness(auditor, h["app"], profile)["report"]
    level, = (row["proof"]["service_level"] for area in current["areas"] for row in area["requirements"]
              if "service_level" in row.get("proof", {}))
    assert level["maximum_concurrency"] == 2 and all(1 <= level[side]["peak_in_flight"] <= 2 for side in ("before", "after"))
    completion, = (row["proof"]["client_completion"] for area in current["areas"] for row in area["requirements"]
                   if "client_completion" in row.get("proof", {}))
    assert (completion["workload_profile_sha256"], completion["requests"]) == (workload, 2)
    assert completion["first_upload"] == {"maximum_delay_ms": upload_delay, "budget_ms": 1000}
    gate_history = h["plane"].plan_detail(auditor, h["app"], h["plan"].plan_id)["recorded_gate_checks"]
    assert [item["phase"] for item in gate_history] == ["stabilized", "before_activation"]
    assert gate_history[0]["authority_revision"] > gate_history[1]["authority_revision"]
    assert gate_history[0]["evidence_count"] == len(program.requirements) > gate_history[1]["evidence_count"]
    assert len({item["receipt_sha256"] for item in gate_history}) == 2
    if metrics_image:
        with lifecycle.transaction() as conn:
            selected = conn.execute("""SELECT program_gate_receipt FROM sova_control.handoff_authority_events
                WHERE tenant_id=%s AND application_id=%s AND unit_digest=%s AND plan_digest=%s
                  AND program_gate_receipt IS NOT NULL ORDER BY revision""",
                (h["tenant"], h["app"], h["unit"], h["plan"].fingerprint)).fetchall()
        (activated,), (stabilized,) = selected
        assert activated["gate"] == Gate.PREFLIGHT and stabilized["gate"] == Gate.POSTFLIGHT
        restore_documents = (signed_restore, signed_audit) if restore_drill else ()
        gate_selections = {}
        for phase, recorded, documents in (
            ("before_activation", activated, (activation_window, *restore_documents)),
            ("stabilized", stabilized, (stabilization_window, signed_slo, signed_client, *restore_documents)),
        ):
            assert recorded["program_sha256"] == program.fingerprint
            rows = {row["obligation_id"]: row for row in recorded["evidence"]}
            gate_selections[phase] = {}
            for document in documents:
                evidence = document["envelope"]["evidence"]
                assert document["artifact"]["run"] == reference.run
                assert rows[evidence["obligation_id"]]["evidence_id"] == evidence["evidence_id"]
                assert rows[evidence["obligation_id"]]["artifact_sha256"] == evidence["artifact_digest"]
                gate_selections[phase][evidence["obligation_id"]] = rows[evidence["obligation_id"]]
        telemetry_proof = {
            "program_sha256": program.fingerprint, "run": reference.run, "plan_sha256": h["plan"].fingerprint,
            "prometheus_image": metrics_image, "metrics_input": "controlled_mtls_http_canaries",
            "activation_telemetry": activation_window, "stabilization_telemetry": stabilization_window,
            "missing_telemetry": missing_window, "stabilization_slo": signed_slo,
            "stabilization_client": signed_client, "gate_receipts": gate_history,
            "run_verification": verified, "gate_selections": gate_selections,
        }
        if not restore_drill and (parent := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS")):
            private_file(Path(parent) / "same-run-observability.json", json.dumps(telemetry_proof, sort_keys=True))
    if parent := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS"):
        directory = Path(parent)
        private_file(directory / "independent-program-slo-source.json", before_raw.decode())
        private_file(directory / "independent-program-slo-target.json", after_raw.decode())
        private_file(directory / "independent-program-slo-observation.json", json.dumps(qualified_slo))
    from sova.domain.costs import COST_CATEGORIES, TRANSITION_CATEGORIES
    from sova_security.adapters.documents import document_hash

    source, target = (h["world"][side].profile_id for side in ("source", "target"))
    quote_file = tmp_path / "paired-cost-estimates.json"
    quote_date = datetime.now(UTC)
    quote_dates = {"observed_at": quote_date.isoformat(),
                   "valid_until": (quote_date + timedelta(hours=1)).isoformat()}
    objectives = document_hash(h["world"]["contract"].document["spec"]["availability"])

    def items(categories, price):
        return [{"category": category, "amount": price, "source_ref": "controlled-estimate",
                 "source_sha256": "e" * 64} for category in categories]

    def quote(environment, price, resource):
        return quote_dates | {"environment_id": environment, "resource_id": resource,
                              "allocation_ref": "controlled-quote", "items": items(COST_CATEGORIES, price)}

    def cost_review(workload, *, target_resource="orders"):
        raw = {"version": 1, "tenant_id": h["tenant"], "application_id": h["app"], "currency": "USD",
               "period_hours": "1", "workload_sha256": workload, "slo_sha256": objectives,
               "source": quote(source, "5", "orders"), "target": quote(target, "3", target_resource),
               "transition": quote_dates | {"source_environment_id": source, "target_environment_id": target,
                                           "items": items(TRANSITION_CATEGORIES, "2")}}
        raw_bytes = json.dumps(raw).encode()
        quote_file.write_bytes(raw_bytes)
        quote_file.chmod(0o600)
        registration = {"file": str(quote_file), "record_sha256": sha256(raw_bytes).hexdigest(),
                        "source_environment_id": source, "target_environment_id": target,
                        "workload_sha256": workload, "slo_sha256": objectives, "horizon_hours": "2",
                        "qualification": {"program_sha256": program.fingerprint, "run_id": reference.run_id}}
        reader = OperationalReadModels([profile.entries[h["tenant"], h["app"]] | {"cost_comparison": registration}])
        amount = h["plane"].operational_observations(auditor, h["app"], reader)["cost_comparison"]
        assert amount["economically_beneficial"] and amount["authorizes_execution"] is False
        return amount["placement_review"]

    assert cost_review(h["unit"])["status"] == "candidate"
    assert cost_review("a" * 64)["reason"] == "workload_or_direction_changed"
    assert cost_review(h["unit"], target_resource="other-orders")["reason"] == "workload_or_direction_changed"
    review = open_hold("program-review")
    assert report()["reason"] == "active_security_hold"
    assert cost_review(h["unit"])["reason"] == "qualified_handoff_required"
    release_hold(review)
    assert report()["reason"] == "evidence_predates_hold_release"
    assert cost_review(h["unit"])["reason"] == "qualified_handoff_required"
    publish_fixtures(include=lambda ob: ob.verifier_version != CLIENT_COMPLETION_VERIFIER,
                           service_level=(qualified_slo, VerificationResult.PASS))
    assert report()["reason"] == "evidence_predates_hold_release"
    assert client.lookup(first) == 200 and durable.lookup(during) == 200
    renewed, verdict, _ = build_completion_report(**(receipts | {
        "journal": client_journal.snapshot(),
        "database_readback": read_orders(business, business["names"]["tgt"], client_journal),
    }))
    assert verdict == VerificationResult.PASS
    assert renewed["report_sha256"] != real_receipt["report_sha256"]
    publish_fixtures(include=lambda ob: ob.verifier_version == CLIENT_COMPLETION_VERIFIER,
                           client_observation=(renewed, verdict))
    assert report()["reason"] == "evidence_predates_hold_release"
    after_release, fresh_raw = measure("target", program.target_scope)
    publish_actual_slo(after_release, fresh_raw)
    if metrics_image:
        stale = h["plane"].migration_readiness(auditor, h["app"], profile)["report"]
        assert stale["run_verification"]["status"] == "incomplete"
        current_window, = (row for area in stale["areas"] for row in area["requirements"]
                           if row["id"] == telemetry_window.OBLIGATION)
        assert current_window["result"] == "unknown"
        publish_live_window("after-final-hold-release")
    if restore_drill:
        current = h["plane"].migration_readiness(auditor, h["app"], profile)["report"]
        recovery = {row["id"]: row["result"] for area in current["areas"] for row in area["requirements"]
                    if row["id"] in fixture_exclusions}
        assert current["run_verification"]["status"] == "incomplete"
        assert recovery[retained_restore.OBLIGATION] == recovery[audit_continuity.OBLIGATION] == "unknown"
        assert recovery[telemetry_window.OBLIGATION] == "pass"
        assert cost_review(h["unit"])["reason"] == "qualified_handoff_required"
        if parent := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS"):
            telemetry_proof.update(retained_restore=signed_restore, audit_continuity=signed_audit,
                                   audit_recovery=rehearsal["retained_backup"]["audit_recovery"], restore_summary=restore_summary,
                                   missing_restore_preserved_source_writer=True,
                                   missing_audit_preserved_source_writer=True,
                                   restore_signature_selected_at_both_gates=True,
                                   old_restore_rejected_after_hold_release=True,
                                   old_audit_rejected_after_hold_release=True)
            private_file(Path(parent) / "same-run-observability.json", json.dumps(telemetry_proof, sort_keys=True))
        return
    assert report()["status"] == "verified"
    publish_fixtures(include=lambda ob: ob.verifier_version == CLIENT_COMPLETION_VERIFIER,
                           client_observation=(missing, VerificationResult.UNKNOWN))
    assert report()["reason"] == "evidence_missing"
    publish_fixtures(include=lambda ob: ob.verifier_version == CLIENT_COMPLETION_VERIFIER,
                           client_observation=(renewed, VerificationResult.PASS))
    from sova.service import program_observation

    target_profile = h["world"]["target"]
    read_envelopes = program_observation._envelopes
    reads = 0

    def revise_target_during_read(*args, **kwargs):
        nonlocal reads
        envelopes = read_envelopes(*args, **kwargs)
        reads += 1
        if reads == 2:
            h["plane"].register(h["people"][Role.REGISTRAR], "environment_profile", target_profile.profile_id,
                encode(replace(target_profile, architecture="arm64", revision=target_profile.revision + 1)),
                expected_revision=1)
        return envelopes

    with monkeypatch.context() as patch:
        patch.setattr(program_observation, "_envelopes", revise_target_during_read)
        drifted = report()
    assert reads == 3
    assert drifted["status"] == "incomplete" and drifted["reason"] == "environment_profiles_changed"
    assert drifted["phase_receipts"] is None
    assert report()["reason"] == "environment_profiles_changed"
    assert cost_review(h["unit"])["reason"] == "qualified_handoff_required"


def test_program_rejects_superseded_environment_before_target_writes(postgres_database, now, business, tmp_path):
    h = admitted(postgres_database, now, business, witness_dir=tmp_path, program_gate=True)
    target = h["world"]["target"]
    operator = worker(h, "profile-drift-worker")
    with pytest.raises(ProtectionBlocked, match="observations are incomplete"):
        operator.drive(h["tenant"], h["app"], h["unit"])
    _, authority = h["plane"]._coordinator(h["tenant"], h["app"])
    before = authority.current(h["app"], h["unit"])
    compiled_digest = h["plan"].origin_plan_digest
    with psycopg.connect(postgres_database[0]) as admin:
        changed = admin.execute("""UPDATE sova_control.compiled_plans SET application_id='other-application'
            WHERE tenant_id=%s AND application_id=%s AND compiled_digest=%s""",
            (h["tenant"], h["app"], compiled_digest))
        assert changed.rowcount == 1
    try:
        with pytest.raises(ContractError, match="stored plan and compiled revision"):
            operator.drive(h["tenant"], h["app"], h["unit"])
        assert authority.current(h["app"], h["unit"]) == before
    finally:
        with psycopg.connect(postgres_database[0]) as admin:
            restored = admin.execute("""UPDATE sova_control.compiled_plans SET application_id=%s
                WHERE tenant_id=%s AND application_id='other-application' AND compiled_digest=%s""",
                (h["app"], h["tenant"], compiled_digest))
            assert restored.rowcount == 1
    publish_program_proofs(h, include=lambda ob: ob.due_gate <= Gate.PREFLIGHT)
    h["plane"].register(h["people"][Role.REGISTRAR], "environment_profile", target.profile_id,
                        encode(replace(target, architecture="arm64", revision=target.revision + 1)), expected_revision=1)
    lifecycle = PostgresLifecycleRepository(h["connect"], tenant_id=h["tenant"])
    catalogs = PostgresRegistrations(h["connect"], tenant_id=h["tenant"])
    with lifecycle.transaction() as conn:
        compiled, = conn.execute("SELECT compiled_digest FROM sova_control.program_handoff_bindings WHERE application_id=%s",
                                 (h["app"],)).fetchone()
    approved = PostgresCompiledPlans(h["connect"], tenant_id=h["tenant"]).load(compiled)
    with pytest.raises(ContractError, match="Current environment profiles differ"):
        require_handoff_program_gate(lifecycle, catalogs, json.loads(approved.canonical), Gate.PREFLIGHT,
                                     worker_issuer=h["signer"].issuer_id)
    with pytest.raises(PlanReevaluationRequired, match="PLAN_INPUT_SUPERSEDED:environment_profile"):
        operator.drive(h["tenant"], h["app"], h["unit"])
    assert h["route"].get() == business["names"]["src"]
    with lifecycle.transaction() as conn:
        assert conn.execute("""SELECT count(*) FROM sova_control.effects
            WHERE application_id=%s AND command_document->>'action' IN ('activate_target','commit_route')""",
            (h["app"],)).fetchone() == (0,)


def test_worker_holds_before_target_activation_when_pause_budget_is_exhausted(
        postgres_database, now, business, tmp_path):
    from qualification_intake_program import capture_held_intake

    h = admitted(postgres_database, now, business, witness_dir=tmp_path, pause_budget_ms=1)
    w = worker(h, "worker-with-short-budget")
    record = w.drive(h["tenant"], h["app"], h["unit"])
    assert record.state == HandoffState.SAFE_HOLD and record.reason == "CONTRACT_BREACH"
    assert record.fence_verified and not record.activation_possible
    assert record.owner_environment == record.source_environment
    assert h["route"].get() == business["names"]["src"]
    lifecycle = PostgresLifecycleRepository(h["connect"], tenant_id=h["tenant"])
    with lifecycle.transaction() as conn:
        actions = {row[0] for row in conn.execute(
            "SELECT command_document->>'action' FROM sova_control.effects WHERE application_id=%s",
            (h["app"],),
        )}
    assert "pause_admission" in actions and "activate_target" not in actions and "commit_route" not in actions
    assert (h["app"], h["unit"]) not in w.open_units(h["tenant"])
    timing = capture_held_intake(h, record)
    assert timing["action"] == "cutover_budget_expired_before_activation"
    assert timing["state"] == "SAFE_HOLD" and timing["authorizes_execution"] is False
    assert "activate_target" not in timing["confirmed_write_steps"] and "commit_route" not in timing["confirmed_write_steps"]
    assert 1 <= max(timing["pause_to_confirmation_ms"].values()) <= timing["pause_to_hold_ms"]


def test_worker_rejects_stabilization_when_recording_activation_exceeds_the_pause_budget(
        postgres_database, now, business, tmp_path, monkeypatch):
    h = admitted(postgres_database, now, business, witness_dir=tmp_path, pause_budget_ms=5000)
    record_event = PostgresEffectJournal._event

    def delayed_confirmation(journal, conn, command, revision, status, observation=None):
        if command.action == "activate_target" and status == "confirmed_applied":
            time.sleep(5.1)
        return record_event(journal, conn, command, revision, status, observation)

    monkeypatch.setattr(PostgresEffectJournal, "_event", delayed_confirmation)
    result = worker(h, "worker-with-delayed-activation-confirmation").drive(h["tenant"], h["app"], h["unit"])
    assert result.state == HandoffState.FAILBACK_REQUIRED and result.reason == "CONTRACT_BREACH"
    assert h["route"].get() == business["names"]["tgt"] and result.owner_environment == result.target_environment
    lifecycle = PostgresLifecycleRepository(h["connect"], tenant_id=h["tenant"])
    with lifecycle.transaction() as conn:
        document, = conn.execute("""SELECT document FROM sova_control.evidence_observations
            WHERE application_id=%s AND obligation_id='availability.write_admission_pause'""", (h["app"],)).fetchone()
    assert json.loads(document)["spent_ms"] > 5000


@pytest.mark.parametrize("delay_stage", ["pause_acknowledgement", "activation_dispatch"])
def test_worker_uses_durable_pause_start_at_intent_and_dispatch(
        postgres_database, now, business, tmp_path, monkeypatch, delay_stage):
    h = admitted(postgres_database, now, business, witness_dir=tmp_path, pause_budget_ms=6000)
    adapter_id = h["world"]["manifest"].adapter_id
    build = h["catalog"].factories[adapter_id]
    activation_calls = []

    def delayed(*args):
        execution = build(*args)
        apply, validate = execution.adapter.apply, execution.adapter.validate

        def slow_apply(command):
            if command.action == "activate_target":
                activation_calls.append(command.fingerprint)
            result = apply(command)
            if command.action == "pause_admission" and delay_stage == "pause_acknowledgement":
                time.sleep(6.1)
            return result

        def slow_validate(command):
            if command.action == "activate_target" and delay_stage == "activation_dispatch":
                time.sleep(6.1)
            return validate(command)

        monkeypatch.setattr(execution.adapter, "apply", slow_apply)
        monkeypatch.setattr(execution.adapter, "validate", slow_validate)
        return execution

    monkeypatch.setitem(h["catalog"].factories, adapter_id, delayed)
    record = worker(h, "worker-with-delayed-pause-or-activation").drive(h["tenant"], h["app"], h["unit"])
    assert not activation_calls
    assert record.state == (HandoffState.SAFE_HOLD if delay_stage == "pause_acknowledgement"
                            else HandoffState.FAILBACK_REQUIRED)
    assert record.fence_verified and record.owner_environment == record.source_environment
    assert record.activation_possible == (delay_stage == "activation_dispatch")
    assert h["route"].get() == business["names"]["src"]
    lifecycle = PostgresLifecycleRepository(h["connect"], tenant_id=h["tenant"])
    with lifecycle.transaction() as conn:
        actions = dict(conn.execute("""SELECT command_document->>'action',status FROM sova_control.effects
            WHERE tenant_id=%s AND application_id=%s""", (h["tenant"], h["app"])).fetchall())
    assert actions["pause_admission"] == "confirmed_applied" and "commit_route" not in actions
    assert actions.get("activate_target") == ("confirmed_not_applied" if record.activation_possible else None)


def protection_attestations(h):
    # These seven paired observations are the contract inputs for this worker
    # exercise. The migrated PostgreSQL data, approval, and ledger are real.
    policy = h["policy"]
    obligations = [(row.obligation(side), getattr(row, side))
                   for row in policy.requirements for side in ("source", "target")]
    now = observed_database_time(h["connect"])
    signer = Ed25519EvidenceSigner(Ed25519PrivateKey.generate(), issuer_id="protection-fixture",
                                   key_id="isolated-key")
    trust = VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex,
                          tuple(o.scope for o, _ in obligations),
                          tuple(sorted({o.verifier_version for o, _ in obligations})),
                          now - timedelta(seconds=1), now + timedelta(minutes=3))
    change = VerifierTrustChange(h["tenant"], h["app"], 1, trust, "security-requester",
                                 "security-approver", "Worker protection fixture", now,
                                 now + timedelta(minutes=1))
    registry = PostgresVerifierRegistry(h["connect"], tenant_id=h["tenant"], application_id=h["app"])
    registry.publish(change)
    envelopes = []
    for obligation, endpoint in obligations:
        record = EvidenceRecord(
            "fixture-" + obligation.obligation_id, obligation.obligation_id, obligation.scope,
            endpoint.revisions(policy.fingerprint), obligation.verifier_version,
            now, now + timedelta(minutes=2), VerificationResult.PASS, "test-observation", "c" * 64,
        )
        envelopes.append(signer.sign(record, issued_at=now))
    return registry, change, envelopes, signer


def test_missing_protection_does_not_burn_the_next_step(postgres_database, now, business, tmp_path):
    h = admitted(postgres_database, now, business, witness_dir=tmp_path, protected=True)
    _, _, envelopes, _ = protection_attestations(h)
    attestor = h["people"][Role.ATTESTOR]
    for envelope in envelopes[:-1]:
        h["plane"].attest(attestor, envelope.document)
    auditor = h["people"][Role.AUDITOR]
    root = f"/v1/tenants/{h['tenant']}/applications/{h['app']}/plans/{h['plan'].plan_id}"
    with TestClient(create_app(h["plane"], lambda _: auditor)) as api:
        snapshot = api.get(root + "/protection")
        assert snapshot.status_code == 200
        assert api.get(root.replace(h["tenant"], "unrelated-tenant") + "/protection").status_code == 403
        assert api.get(root.replace("/applications/" + h["app"] + "/", "/applications/other-app/")
                       + "/protection").status_code == 404
    waiting = snapshot.json()
    assert waiting["state"] == "blocked" and not waiting["authorizes_execution"]
    assert sum(row["comparison"] == "unverified" for row in waiting["checks"]) == 1
    with pytest.raises(ProtectionBlocked, match="Current protection evidence required"):
        worker(h, "worker-waiting").drive(h["tenant"], h["app"], h["unit"])
    lifecycle = PostgresLifecycleRepository(h["connect"], tenant_id=h["tenant"])
    with lifecycle.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM sova_control.effects WHERE application_id=%s AND command_document ->> 'action' = 'pause_admission'", (h["app"],)).fetchone() == (0,)
    assert h["route"].get() == business["names"]["src"]
    h["plane"].attest(attestor, envelopes[-1].document)
    ready = h["plane"].plan_protection(auditor, h["app"], h["plan"].plan_id)
    assert ready["state"] == "satisfied" and ready["plan_digest"] == h["plan"].fingerprint
    record = worker(h, "worker-restarted").drive(h["tenant"], h["app"], h["unit"])
    assert record.state == HandoffState.HANDOFF_COMPLETE, (record.reason, record.held_from)
    assert h["route"].get() == business["names"]["tgt"]
    with business["connect"](business["names"]["tgt"]) as conn:
        assert conn.execute("SELECT count(*) FROM orders").fetchone() == (50,)
    h["plane"].clock = lambda: h["plan"].valid_until
    expired = h["plane"].plan_protection(auditor, h["app"], h["plan"].plan_id)
    assert expired["state"] == "expired" and "checks" not in expired


def test_released_hold_requires_new_protection_observations(postgres_database, now, business, tmp_path):
    h = admitted(postgres_database, now, business, witness_dir=tmp_path, protected=True)
    _, _, envelopes, signer = protection_attestations(h)
    auth = h["people"][Role.ATTESTOR]
    auditor = h["people"][Role.AUDITOR]
    plane = h["plane"]
    for envelope in envelopes:
        plane.attest(auth, envelope.document)

    def snapshot():
        return plane.plan_protection(auditor, h["app"], h["plan"].plan_id)

    assert snapshot()["state"] == "satisfied"
    holds = PostgresSecurityHolds(h["connect"], tenant_id=h["tenant"])
    observed = envelopes[0].evidence
    raised_at = observed_database_time(h["connect"])
    hold = SecurityHold("protection-refresh", observed.scope, "incident-owner", "Controlled review", raised_at)
    holds.open_hold(hold)
    assert snapshot()["state"] == "held"
    holds.release_hold(h["app"], HoldRelease(hold.hold_id, hold.scope, observed.revisions, 1,
        "incident-owner", "release-approver", "Incident reviewed", "release-proof", "e" * 64,
        raised_at, raised_at + timedelta(minutes=5)))
    stale = snapshot()
    assert stale["state"] == "blocked" and stale["evidence_refresh_required"] is True
    assert {row["comparison"] for row in stale["checks"]} == {"unverified"}
    with pytest.raises(ProtectionBlocked, match="Current protection evidence required"):
        worker(h, "worker-stale-evidence").drive(h["tenant"], h["app"], h["unit"])
    with PostgresLifecycleRepository(h["connect"], tenant_id=h["tenant"]).transaction() as conn:
        assert conn.execute("""SELECT count(*) FROM sova_control.effects
            WHERE application_id=%s AND command_document->>'action'='pause_admission'""", (h["app"],)).fetchone() == (0,)

    refreshed_at = observed_database_time(h["connect"])
    for envelope in envelopes:
        record = replace(envelope.evidence, evidence_id="renewed-" + envelope.evidence.evidence_id,
                         observed_at=refreshed_at, valid_until=refreshed_at + timedelta(minutes=1))
        plane.attest(auth, signer.sign(record, issued_at=refreshed_at).document)
    fresh = snapshot()
    assert fresh["state"] == "satisfied" and "evidence_refresh_required" not in fresh
    record = worker(h, "worker-refreshed-evidence").drive(h["tenant"], h["app"], h["unit"])
    assert record.state == HandoffState.HANDOFF_COMPLETE, record.reason


def test_revocation_after_route_reservation_is_recorded_and_requires_failback(
    postgres_database, now, business, tmp_path, monkeypatch,
):
    h = admitted(postgres_database, now, business, witness_dir=tmp_path, protected=True)
    registry, trust_change, envelopes, _ = protection_attestations(h)
    for envelope in envelopes:
        h["plane"].attest(h["people"][Role.ATTESTOR], envelope.document)
    adapter_id = h["world"]["manifest"].adapter_id
    build = h["catalog"].factories[adapter_id]
    validation_calls = 0

    def instrumented(*args):
        execution = build(*args)
        original = execution.adapter.validate

        def validate(command):
            nonlocal validation_calls
            original(command)
            if command.action == "commit_route":
                validation_calls += 1
                if validation_calls == 2:
                    at = observed_database_time(h["connect"])
                    registry.publish(replace(trust_change, revision=2,
                                             trust=replace(trust_change.trust, revoked=True),
                                             approved_at=at, approval_until=at + timedelta(minutes=1)))

        monkeypatch.setattr(execution.adapter, "validate", validate)
        return execution

    monkeypatch.setitem(h["catalog"].factories, adapter_id, instrumented)
    record = worker(h, "worker-before-revocation").drive(h["tenant"], h["app"], h["unit"])
    assert validation_calls == 2
    assert record.state == HandoffState.FAILBACK_REQUIRED and record.activation_possible
    assert h["route"].get() == business["names"]["src"]
    assert worker(h, "worker-restarted").drive(h["tenant"], h["app"], h["unit"]) == record
    snapshot = h["plane"].plan_protection(h["people"][Role.AUDITOR], h["app"], h["plan"].plan_id)
    assert snapshot["state"] == "blocked" and not snapshot["authorizes_execution"]
    lifecycle = PostgresLifecycleRepository(h["connect"], tenant_id=h["tenant"])
    with lifecycle.transaction() as conn:
        assert conn.execute("SELECT status FROM sova_control.effects WHERE application_id=%s AND command_document ->> 'action' = 'commit_route'", (h["app"],)).fetchall() == [("confirmed_not_applied",)]


def test_worker_rechecks_hold_after_reserving_route_change(postgres_database, now, business,
                                                           tmp_path, monkeypatch):
    h = admitted(postgres_database, now, business, witness_dir=tmp_path)
    adapter_id = h["world"]["manifest"].adapter_id
    build = h["catalog"].factories[adapter_id]
    validations = 0

    def instrumented(*args):
        execution = build(*args)
        original = execution.adapter.validate

        def validate(command):
            nonlocal validations
            original(command)
            if command.action != "commit_route":
                return
            validations += 1
            if validations == 2:
                with h["connect"]() as conn:
                    recorded_at = conn.execute("SELECT clock_timestamp()").fetchone()[0]
                PostgresSecurityHolds(h["connect"], tenant_id=h["tenant"]).open_hold(
                    SecurityHold("route-security-hold", command.scope, "fixture-security",
                                 "Independent reviewer put the route on hold", recorded_at)
                )

        monkeypatch.setattr(execution.adapter, "validate", validate)
        return execution

    monkeypatch.setitem(h["catalog"].factories, adapter_id, instrumented)
    with pytest.raises(RepositoryConflict, match="security hold"):
        worker(h, "worker-a").drive(h["tenant"], h["app"], h["unit"])

    assert validations == 2 and h["route"].get() == business["names"]["src"]
    lifecycle = PostgresLifecycleRepository(h["connect"], tenant_id=h["tenant"])
    with lifecycle.transaction() as conn:
        observed = conn.execute(
            """SELECT status FROM sova_control.effects WHERE application_id=%s
               AND command_document ->> 'action' = 'commit_route'""",
            (h["app"],),
        ).fetchone()
    assert observed == ("confirmed_not_applied",)

def test_what_each_probe_observed_is_kept_under_its_signed_digest(postgres_database, now,
                                                                  business, tmp_path):
    import hashlib

    h = admitted(postgres_database, now, business, witness_dir=tmp_path)
    worker(h, "worker-a").drive(h["tenant"], h["app"], h["unit"])
    auditor = Principal("auditor-person", h["tenant"], frozenset({Role.AUDITOR}))
    listed = h["plane"].evidence(auditor, h["app"])["evidence"]
    assert {e["obligation_id"] for e in listed} >= {o.obligation_id
                                                    for o in h["plan"].obligations}
    assert all(e["result"] == "pass" and e["observation_kept"] for e in listed), listed
    fence = next(e for e in listed if e["obligation_id"] == "fence.source_writes_denied")
    seen = h["plane"].observation(auditor, h["app"], fence["artifact_digest"])
    assert seen["observation"]["probe"] == "write_denied"
    assert seen["observation"]["sova_plan_binding"] == {
        "plan_id": h["plan"].plan_id, "plan_digest": h["plan"].fingerprint,
        "obligation_id": fence["obligation_id"],
    }
    text = json.dumps(seen["observation"], sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)
    assert hashlib.sha256(text.encode()).hexdigest() == fence["artifact_digest"]
    # Another tenant sees none of it.
    stranger = Principal("auditor-person", "tenant-" + "0" * 32, frozenset({Role.AUDITOR}))
    assert h["plane"].evidence(stranger, h["app"]) == {"evidence": []}
    # The runtime role cannot store a text under another digest, nor change one.
    with psycopg.connect(h["dsn"], user=h["role"]) as conn:
        conn.execute("SELECT set_config('sova.tenant_id', %s, false)", (h["tenant"],))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("""INSERT INTO sova_control.evidence_observations
                (tenant_id,application_id,artifact_digest,obligation_id,document)
                VALUES(%s,%s,%s,'forged','{"probe":"forged"}')""",
                         (h["tenant"], h["app"], fence["artifact_digest"][::-1]))
        conn.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE sova_control.evidence_observations SET document='{}'")


def test_workspace_worker_evidence_is_bound_to_plan_and_current_signer(postgres_database, now,
                                                                business, tmp_path):
    from oidc_fixture import AUDIENCE, ISSUER, Issuer
    from sova.service.auth import BearerAuthenticator

    h = admitted(postgres_database, now, business, witness_dir=tmp_path)
    tenant, app, plan = h["tenant"], h["app"], h["plan"]
    handoff_worker = worker(h, "worker-a")
    handoff_worker.drive(tenant, app, h["unit"])
    lifecycle = PostgresLifecycleRepository(h["connect"], tenant_id=tenant)
    newer = replace(plan, plan_id="another-confirmed-plan")
    lifecycle.save_plan(newer)
    issuer = Issuer()
    auth = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=issuer.jwks)
    path = f"/v1/tenants/{tenant}/applications/{app}/plans"
    headers = issuer.token(tenant, "auditor")
    obligation = next(item.obligation_id for item in plan.obligations if item.obligation_id == "fence.source_writes_denied")
    with TestClient(create_app(h["plane"], auth)) as client:
        def check(selected):
            response = client.get(f"{path}/{selected.plan_id}/worker-evidence", headers=headers)
            assert response.status_code == 200, response.json()
            report = response.json()
            assert report["plan_digest"] == selected.fingerprint and report["authorizes_execution"] is False
            return next(item for item in report["checks"] if item["obligation_id"] == obligation)

        assert check(plan)["state"] == "pass"
        assert check(newer) == {"obligation_id": obligation, "state": "unknown", "reason": "no_plan_measurement"}
        assert client.get(f"{path}/{plan.plan_id}/worker-evidence",
                          headers=issuer.token("another-tenant", "auditor")).status_code == 403
        assert client.get(f"{path}/{plan.plan_id}/worker-evidence",
                          headers=issuer.token(tenant, "ai_invoker")).status_code == 403

        handoff_worker._prove(lifecycle, app, newer, obligation, False, {"probe": "within-approved-fixture"})
        assert check(newer)["state"] == "fail"
        assert check(plan)["state"] == "pass"
        registry = PostgresVerifierRegistry(h["connect"], tenant_id=tenant, application_id=app)
        signer = h["signer"]
        latest = registry.latest(signer.issuer_id, signer.key_id)
        at = datetime.now(UTC) - timedelta(milliseconds=1)
        registry.publish(replace(latest, revision=latest.revision + 1, trust=replace(latest.trust, revoked=True),
                                 approved_at=at, approval_until=at + timedelta(minutes=1)))
        assert check(plan)["reason"] == "measurement_not_current_or_verifiable"
        assert check(newer)["state"] == "unknown"


def test_workspace_worker_evidence_commits_signed_snapshot_or_rolls_back(
        postgres_database, now, business, tmp_path, monkeypatch):
    from sova.service.plan_worker_evidence import PlanWorkerEvidence

    handoff = admitted(postgres_database, now, business, witness_dir=tmp_path)
    tenant, app, plan = handoff["tenant"], handoff["app"], handoff["plan"]
    lifecycle = PostgresLifecycleRepository(handoff["connect"], tenant_id=tenant)
    evidence = PlanWorkerEvidence(lifecycle, app, issuer=handoff["settings"].evidence_issuer,
                                  verifier=handoff["settings"].evidence_verifier, clock=handoff["clock"])
    content = [item for item in plan.obligations if item.obligation_id.startswith("data.")]
    assert len(content) == 3
    measures = [(obligation, index != 1, {"probe": "content_equal", "snapshot_test_table": index})
                for index, obligation in enumerate(content)]
    expected = {obligation.obligation_id: "pass" if passed else "fail"
                for obligation, passed, _ in measures}

    def visible():
        return {check["obligation_id"]: check for check in evidence.read(plan.plan_id)["checks"]
                if check["obligation_id"] in expected}

    insert = evidence.artifacts._insert_attested
    inserted = []

    def abort_second(conn, envelope, text):
        insert(conn, envelope, text)
        inserted.append(envelope.evidence)
        if len(inserted) == 2:
            raise RepositoryConflict("Snapshot publication interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(evidence.artifacts, "_insert_attested", abort_second)
        with pytest.raises(RepositoryConflict, match="publication interrupted"):
            evidence.record_many(plan, measures, handoff["signer"])
    assert len(inserted) == 2
    assert {key: item["state"] for key, item in visible().items()} == dict.fromkeys(expected, "unknown")

    with lifecycle.transaction() as conn:
        assert not conn.execute(
            """SELECT 1 FROM sova_control.signed_security_evidence
               WHERE tenant_id=%s AND application_id=%s AND evidence_id=ANY(%s)""",
            (tenant, app, [row.evidence_id for row in inserted]),
        ).fetchone()
        assert not conn.execute(
            """SELECT 1 FROM sova_control.evidence_observations
               WHERE tenant_id=%s AND application_id=%s AND artifact_digest=ANY(%s)""",
            (tenant, app, [row.artifact_digest for row in inserted]),
        ).fetchone()

    evidence.record_many(plan, measures, handoff["signer"])
    published = visible()
    assert {key: item["state"] for key, item in published.items()} == expected
    assert len({item["evidence_id"] for item in published.values()}) == len(expected)
    assert len({item["artifact_digest"] for item in published.values()}) == len(expected)
    with pytest.raises(ContractError, match="One worker measurement"):
        evidence.record_many(plan, (measures[0], measures[0]), handoff["signer"])


def test_indexed_runtime_gate_does_not_reuse_a_signed_probe_from_another_plan(postgres_database, now,
                                                                         business, tmp_path):
    from sova.domain.contracts import canonical_json
    from sova.domain.environments import VM_INDEXED_READINESS, VM_READINESS
    from sova.domain.plan_compiler import MAX_PLAN_BYTES, PlanRevision

    h = admitted(postgres_database, now, business, witness_dir=tmp_path)
    tenant, app, original = h["tenant"], h["app"], h["plan"]
    lifecycle = PostgresLifecycleRepository(h["connect"], tenant_id=tenant)
    compiled = PostgresCompiledPlans(h["connect"], tenant_id=tenant)
    document = json.loads(compiled.for_plan(original).canonical)
    obligation = replace(original.obligations[0], obligation_id=VM_INDEXED_READINESS + "pre_activation")
    expected = {"environment_id": obligation.scope.environment_id, "profile_digest": "d" * 64,
                "image_id": "sha256:" + "a" * 64, "image_manifest_digest": "sha256:" + "b" * 64,
                "app_side": "target"}
    document["obligations"].append({"id": obligation.obligation_id, "kind": VM_READINESS, **expected})
    revision = PlanRevision(canonical_json(document, limit=MAX_PLAN_BYTES))
    compiled.save(revision)
    plan = replace(original, plan_id="with-indexed-runtime", origin_plan_digest=revision.digest,
                   obligations=(*original.obligations, obligation))
    other = replace(plan, plan_id="different-indexed-runtime-plan")
    lifecycle.save_plan(plan)
    lifecycle.save_plan(other)
    coordinator, _ = h["plane"]._coordinator(tenant, app)
    audited = h["people"][Role.AUDITOR]
    handoff_worker = worker(h, "worker-a")

    def prove(owner, reported, passed=True):
        handoff_worker._prove(lifecycle, app, owner, obligation.obligation_id, passed, reported)

    def visible():
        report = h["plane"].plan_worker_evidence(audited, app, plan.plan_id)
        return next(check for check in report["checks"] if check["obligation_id"] == obligation.obligation_id)["state"]

    correct = {"probe": VM_READINESS, **expected}
    prove(other, correct)
    assert coordinator.evidence(obligation)  # The shared issuer has a signed result for that channel.
    assert coordinator._observation(plan, obligation) == () and visible() == "unknown"
    prove(plan, correct | {"image_manifest_digest": "sha256:" + "c" * 64})
    assert coordinator._observation(plan, obligation) == () and visible() == "unknown"
    prove(plan, correct)
    assert coordinator._observation(plan, obligation)[0].result == VerificationResult.PASS and visible() == "pass"
    prove(plan, {"reason": "vm_observation_missing_invalid_or_stale"}, passed=False)
    assert coordinator._observation(plan, obligation)[0].result == VerificationResult.FAIL and visible() == "fail"


def test_a_handoff_another_worker_holds_is_left_alone(postgres_database, now, business,
                                                      tmp_path):
    h = admitted(postgres_database, now, business, witness_dir=tmp_path)
    lifecycle = PostgresLifecycleRepository(h["connect"], tenant_id=h["tenant"])
    operation = "handoff-" + h["plan"].plan_id[-24:]
    PostgresExecutionOwnership(lifecycle).acquire(h["app"], operation, "worker-elsewhere",
                                                  lease_seconds=60)
    assert worker(h, "worker-b").drive(h["tenant"], h["app"], h["unit"]) is None


class SlowStep:
    """The adapter, with one step taking longer than a whole lease."""

    def __init__(self, inner, action, seconds):
        self.inner, self.action, self.seconds = inner, action, seconds
        self.adapter_id = inner.adapter_id

    def validate(self, command):
        self.inner.validate(command)

    def apply(self, command):
        self.inner.apply(command)
        if command.action == self.action:
            time.sleep(self.seconds)

    def readback(self, command, now):
        return self.inner.readback(command, now)


def test_a_step_longer_than_a_lease_keeps_its_lease_while_it_runs(postgres_database, now,
                                                                   business, tmp_path):
    """Copying a large table outlasts a lease; the keeper renews it during the
    step, so the readback is recorded under the same lease, not refused."""
    h = admitted(postgres_database, now, business, witness_dir=tmp_path)
    adapter_id = h["world"]["manifest"].adapter_id
    inner = h["catalog"].factories[adapter_id]

    def slow(tenant_id, application_id, revision):
        execution = inner(tenant_id, application_id, revision)
        return Execution(SlowStep(execution.adapter, "copy_content", 5), execution.measure)

    w = HandoffWorker(h["connect"], settings=h["settings"],
                      catalog=AdapterCatalog({adapter_id: slow}), signer=h["signer"],
                      clock=h["clock"], owner_id="worker-slow", lease_seconds=2,
                      max_step_seconds=60)
    record = w.drive(h["tenant"], h["app"], h["unit"])
    assert record.state == HandoffState.HANDOFF_COMPLETE, (record.reason, record.held_from)


def crashed_mid_step(h, business, tmp_path, owner):
    """Worker ``owner`` dies right after copying: the effect happened, its
    readback was never recorded. Its lease is then made to run out."""
    names = business["names"]
    spec = {"dsn": h["dsn"], "role": h["role"], "tenant": h["tenant"],
            "settings": {"registry_verifier_version": "registry-attestor-1",
                         "evidence_verifier": "handoff-verifier-1",
                         "evidence_issuer": "handoff-producer"},
            "witness": str(tmp_path / f"{h['tenant']}.log"),
            "key": h["key"].private_bytes_raw().hex(),
            "adapter_id": h["world"]["manifest"].adapter_id, "names": names,
            "app_role": business["app"], "batch_role": business["batch"],
            "local_dsn": business["servers"][names["src"]] if "servers" in business
            else os.environ["SOVA_TEST_POSTGRES_DSN"],
            "application": h["app"], "unit": h["unit"], "crash_after": "copy_content",
            "owner": owner}
    child = subprocess.run([sys.executable, str(CHILD), json.dumps(spec)],
                           capture_output=True, text=True, timeout=300,
                           env={**os.environ, "PYTHONPATH": os.environ.get("PYTHONPATH", "")})
    assert child.returncode == 17, child.stderr[-2000:]  # died as planned, mid-step
    lifecycle = PostgresLifecycleRepository(h["connect"], tenant_id=h["tenant"])
    with lifecycle.transaction() as conn:  # make the lease run out now
        conn.execute("UPDATE sova_control.app_execution SET valid_until=clock_timestamp()"
                     " - interval '1 second' WHERE application_id=%s", (h["app"],))


def test_a_gone_pod_without_remote_settlement_cannot_recover_an_inflight_effect(
        postgres_database, now, business, tmp_path):
    """Pod death alone never settles requests already received remotely."""
    h = admitted(postgres_database, now, business, witness_dir=tmp_path)
    pod_a, pod_b = str(uuid4()), str(uuid4())
    crashed_mid_step(h, business, tmp_path, f"worker-a-0.{pod_a}.{uuid4().hex[:12]}")
    still_running = KubernetesWorkerQuiescence(pod_running=lambda name, uid: True,
                                               clock=h["clock"])
    assert worker(h, "worker-b", quiescence=still_running).drive(
        h["tenant"], h["app"], h["unit"]) is None  # no proof: hands off
    owner_b = f"worker-b-0.{pod_b}.{uuid4().hex[:12]}"
    gone = KubernetesWorkerQuiescence(
        pod_running=lambda name, uid: False if (name, uid) == ("worker-a-0", pod_a)
        else None, clock=h["clock"], this_owner=owner_b)
    record = worker(h, owner_b, quiescence=gone).drive(h["tenant"], h["app"], h["unit"])
    assert record is None
    assert h["route"].get() == business["names"]["src"]


def test_same_pod_restart_without_remote_settlement_does_not_recover_a_step(
        postgres_database, now, business, tmp_path):
    """The container restarts in place: same pod, so the API says it runs. The
    new process knows its predecessor stopped, but that does not settle its
    remote requests. Neither the new instance nor another pod may recover."""
    h = admitted(postgres_database, now, business, witness_dir=tmp_path)
    pod = str(uuid4())
    crashed_mid_step(h, business, tmp_path, f"worker-a-0.{pod}.{uuid4().hex[:12]}")
    running = lambda name, uid: True  # noqa: E731 - the pod itself was never replaced
    other = f"worker-b-0.{uuid4()}.{uuid4().hex[:12]}"
    assert worker(h, other, quiescence=KubernetesWorkerQuiescence(
        pod_running=running, clock=h["clock"], this_owner=other)).drive(
        h["tenant"], h["app"], h["unit"]) is None
    again = f"worker-a-0.{pod}.{uuid4().hex[:12]}"
    record = worker(h, again, quiescence=KubernetesWorkerQuiescence(
        pod_running=running, clock=h["clock"], this_owner=again)).drive(
        h["tenant"], h["app"], h["unit"])
    assert record is None
    assert h["route"].get() == business["names"]["src"]


def test_repeated_readback_after_recovery_worker_loss_preserves_protection(
        postgres_database, now, business, tmp_path, monkeypatch):
    h = admitted(postgres_database, now, business, witness_dir=tmp_path)
    lifecycle = PostgresLifecycleRepository(h["connect"], tenant_id=h["tenant"])
    owners = [(f"worker-{index}", str(uuid4())) for index in range(3)]
    mutation_owner, interrupted_owner, recovery_owner = (
        f"{name}.{uid}.{uuid4().hex[:12]}" for name, uid in owners
    )
    crashed_mid_step(h, business, tmp_path, mutation_owner)
    with lifecycle.transaction() as conn:
        original_fingerprint, document = conn.execute("""SELECT fingerprint,command_document FROM sova_control.effects
            WHERE application_id=%s AND status='in_flight'""", (h["app"],)).fetchone()
        original_epoch, = conn.execute("SELECT epoch FROM sova_control.app_execution WHERE application_id=%s",
                                       (h["app"],)).fetchone()
    assert document["action"] == "copy_content"
    requested = []

    def settlement(**context):
        assert (context["tenant_id"], context["application_id"], context["operation_id"], context["pending_digest"]) == (
            h["tenant"], h["app"], "handoff-" + h["plan"].plan_id[-24:], pending_digest((original_fingerprint,)),
        )
        requested.append((context["owner_id"], context["epoch"]))
        # The owned PostgreSQL copy completed before its test process exited.
        # Subsequent recovery workers in this fixture are allowed only readback.
        return True

    def observer(owner, stopped):
        return KubernetesWorkerQuiescence(pod_running=lambda name, uid: False if (name, uid) == stopped else None,
                                          clock=h["clock"], requests_settled=settlement, this_owner=owner)

    adapter_id = h["world"]["manifest"].adapter_id
    build = h["catalog"].factories[adapter_id]
    readbacks = []
    interrupt_readback = True

    def instrumented(*args):
        execution = build(*args)
        apply, readback = execution.adapter.apply, execution.adapter.readback

        def no_copy_replay(command):
            assert command.action != "copy_content"
            return apply(command)

        def observe(command, at):
            if command.action == "copy_content":
                readbacks.append(command.fingerprint)
                if interrupt_readback:
                    raise TimeoutError("fixture response lost during recovery")
            return readback(command, at)

        monkeypatch.setattr(execution.adapter, "apply", no_copy_replay)
        monkeypatch.setattr(execution.adapter, "readback", observe)
        return execution

    monkeypatch.setitem(h["catalog"].factories, adapter_id, instrumented)
    with pytest.raises(TimeoutError, match="response lost during recovery"):
        worker(h, interrupted_owner, quiescence=observer(interrupted_owner, owners[0]), lease_seconds=1).drive(
            h["tenant"], h["app"], h["unit"])
    deadline = time.monotonic() + 4
    while True:
        with lifecycle.transaction() as conn:
            recovery_epoch, expired = conn.execute("""SELECT epoch,valid_until<=clock_timestamp()
                FROM sova_control.app_execution WHERE application_id=%s AND mode='reconcile'""", (h["app"],)).fetchone()
        if expired:
            break
        assert time.monotonic() < deadline
        time.sleep(.05)
    assert recovery_epoch > original_epoch
    assert h["route"].get() == business["names"]["src"]
    interrupt_readback = False
    record = worker(h, recovery_owner, quiescence=observer(recovery_owner, owners[1])).drive(h["tenant"], h["app"], h["unit"])
    assert record.state == HandoffState.HANDOFF_COMPLETE, (record.reason, record.held_from)
    assert requested == [(mutation_owner, original_epoch), (interrupted_owner, recovery_epoch)]
    assert readbacks == [original_fingerprint, original_fingerprint]
    assert h["route"].get() == business["names"]["tgt"]
    with lifecycle.transaction() as conn:
        assert conn.execute("""SELECT e.fingerprint,a.status FROM sova_control.effects e JOIN sova_control.effect_events a
            USING(tenant_id,application_id,idempotency_key) WHERE e.application_id=%s AND e.command_document->>'action'='copy_content'
            ORDER BY a.revision""", (h["app"],)).fetchall() == [
                (original_fingerprint, "prepared"), (original_fingerprint, "in_flight"), (original_fingerprint, "confirmed_applied"),
            ]
    with business["connect"](business["names"]["tgt"]) as conn:
        assert conn.execute("SELECT count(*) FROM orders").fetchone() == (50,)
        assert conn.execute("SELECT has_table_privilege(%s,'orders','INSERT')", (business["app"],)).fetchone() == (True,)
    with business["connect"](business["names"]["src"]) as conn:
        assert conn.execute("SELECT has_table_privilege(%s,'orders','INSERT')", (business["app"],)).fetchone() == (False,)
    if directory := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS"):
        from qualification_private_files import private_file

        private_file(Path(directory) / "repeated-handoff-readback.json", json.dumps({
            "final_authority": str(record.state), "copy_count": 1, "copied_orders": 50,
            "original_mutation_epoch": original_epoch, "interrupted_recovery_epoch": recovery_epoch,
            "reconciled_command_sha256": original_fingerprint,
            "same_command_readbacks": len(readbacks), "source_writer_closed_and_target_writer_open": True,
            "settlement_provider": "owned_test_fixture",
        }))
