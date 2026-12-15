"""The control plane as a service, end to end on real PostgreSQL: registered
documents, verified attestations, a compiled plan, an approval by someone else,
admission from the same request, and the authority it opens.

Each operation is called as a principal with roles; the rules are checked in
the service, so every front end (HTTP, CLI, worker) gets the same answer.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from contract_world import build_world
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from handoff_support import COLLECTOR
import psycopg
import pytest
from sova_security.domain.protection_parity import (
    Availability, ProtectionEndpoint, ProtectionPolicy, ProtectionRequirement,
)
from sova_security.domain.protection_profiles import production_protection_profile
from witness_support import MemoryAuthorityWitness

from sova.adapters.ed25519_evidence import Ed25519EvidenceSigner
from sova.adapters.postgres_change_feed import PostgresChangeFeed
from sova.adapters.postgres_compiled_plans import PostgresCompiledPlans
from sova.adapters.postgres_plans import PostgresLifecycleRepository
from sova.adapters.postgres_verifier_registry import PostgresVerifierRegistry
from sova.adapters.registration import registry_codec as codecs
from sova.application.service_contracts import example_service_contract
from sova.domain.change_impact import ImpactIndex
from sova.domain.contracts import ContractError, ResourceScope
from sova.domain.evidence import EvidenceRecord, VerificationResult
from sova.domain.service_contracts import ServiceContract
from sova.domain.signed_evidence import VerifierTrust
from sova.domain.verifier_registry import VerifierTrustChange
from sova.service.control_plane import ControlPlane, Forbidden, PlanRequest, Principal, Role, \
    Settings

pytestmark = pytest.mark.postgres


@pytest.fixture
def service(postgres_database, now):
    dsn, role = postgres_database
    tenant = "tenant-" + uuid4().hex
    data = example_service_contract().document
    data["metadata"]["tenant_id"] = tenant
    world = build_world(now, contract=ServiceContract.from_document(data))

    def connect():
        return psycopg.connect(dsn, user=role)

    clock = lambda: datetime.now(UTC)  # noqa: E731
    witnesses = {}
    app = world["contract"].service_id
    approved = datetime.now(UTC) - timedelta(seconds=1)
    PostgresVerifierRegistry(connect, tenant_id=tenant, application_id=app).publish(
        VerifierTrustChange(tenant, app, 1, world["trust"], "security-requester",
                            "security-approver", "Register the registry attestor",
                            approved, approved + timedelta(minutes=1)))
    plane = ControlPlane(connect, clock=clock, settings=Settings(
        registry_verifier_version="registry-attestor-1",
        evidence_verifier="handoff-verifier-1", evidence_issuer="handoff-producer",
        # One witness per tenant for the life of the service, as a file or an
        # Object Lock bucket is; a fresh one per call would look like a rollback.
        witness_for=lambda tenant_id: witnesses.setdefault(tenant_id,
                                                           MemoryAuthorityWitness())))
    people = {r: Principal(f"{r.value}-person", tenant, frozenset({r})) for r in Role}
    return {"plane": plane, "world": world, "people": people, "tenant": tenant,
            "connect": connect, "app": app}


def register_everything(s):
    w, plane, registrar = s["world"], s["plane"], s["people"][Role.REGISTRAR]
    for value in (w["contract"], w["snapshot"], w["source"], w["target"], w["manifest"],
                  w["qualification"]):
        plane.register(registrar, codecs.kind_of(value), codecs.subject_of(value),
                       codecs.encode(value), expected_revision=0)
    for subject in (w["contract"], w["snapshot"], w["qualification"]):
        plane.attest(s["people"][Role.ATTESTOR], w["sign"](subject).document)


def test_registered_destination_comparison_tracks_registry_heads(service, tmp_path):
    import hashlib
    import json

    from fastapi.testclient import TestClient
    from oidc_fixture import AUDIENCE, ISSUER, Issuer
    from sova.service.api import create_app
    from sova.service.auth import BearerAuthenticator
    from sova.service.destination_capabilities import COMPARISON_SCOPE, CONTROL_IDS, OPTIONS, OPTION_CHECKS
    from sova.service.operational_reads import OperationalReadModels

    plane, tenant, application, world = (service[key] for key in ("plane", "tenant", "app", "world"))
    register_everything(service)
    pair = {side: {"environment_id": world[side].profile_id, "provider": world[side].provider,
                   "backend": world[side].compute_backend, "profile_sha256": world[side].fingerprint}
            for side in ("source", "target")}
    seen = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    measured = {"status": "verified", "observed_at": seen, "evidence_sha256": "a" * 64}
    unknown = {"status": "unverified", "observed_at": None, "evidence_sha256": None}
    report = {"version": 2, "scope": COMPARISON_SCOPE, "assessment_scope": "registered_runtime",
              "tenant_id": tenant, "application_id": application, "run_id": "controlled-pair",
              "observed_at": seen, "direction": pair, "cleanup_verified": True,
              "controls": {control: dict.fromkeys(pair, measured) for control in CONTROL_IDS},
              "options": {name: {"profile_sha256": None, "checks": dict.fromkeys(OPTION_CHECKS, unknown)}
                          for name in OPTIONS}}
    path = tmp_path / "comparison.json"
    path.touch(mode=0o600)
    raw = json.dumps(report)
    path.write_text(raw)
    binding = {"file": str(path), "record_sha256": hashlib.sha256(raw.encode()).hexdigest(),
               "run_id": report["run_id"], "direction": pair, "assessment_scope": "registered_runtime"}
    entry = {"tenant_id": tenant, "application_id": application, "health": None, "cost": None}
    model = OperationalReadModels([entry | {"destination_capabilities": binding}])
    issuer = Issuer()
    authenticator = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=issuer.jwks)
    with TestClient(create_app(plane, authenticator, operational_reads=model)) as client:
        url = f"/v1/tenants/{tenant}/applications/{application}/operational-observations"

        def read():
            response = client.get(url, headers=issuer.token(tenant, "auditor"))
            assert response.status_code == 200
            return response.json()["destination_capabilities"]

        assert read()["controls"]["backup-restore-and-integrity"]["comparison"] == "maintained"
        path.write_text(json.dumps(report | {"cleanup_verified": False}))
        assert read()["state"] == "unavailable"
        path.write_text(raw)
        updated = replace(world["target"], revision=2, network_topology="controlled-change")
        plane.register(service["people"][Role.REGISTRAR], "environment_profile", updated.profile_id,
                       codecs.encode(updated), expected_revision=1)
        assert read()["state"] == "unavailable"


def request_of(w):
    return PlanRequest(w["contract"].service_id, w["snapshot"].snapshot_id,
                       w["source"].profile_id, w["target"].profile_id,
                       codecs.subject_of(w["manifest"]), w["qualification"].record_id,
                       ("api-a", "api-b", "database"), 2000)


def feeds_complete(s, compiled):
    lifecycle = PostgresLifecycleRepository(s["connect"], tenant_id=s["tenant"])
    plan = lifecycle.get_plan(compiled["application_id"], compiled["plan_id"])
    revision = PostgresCompiledPlans(s["connect"], tenant_id=s["tenant"]).load(
        compiled["compiled_digest"])
    feed = PostgresChangeFeed(s["connect"], tenant_id=s["tenant"])
    for environment in sorted(ImpactIndex.from_plan(revision, plan).required_feeds):
        feed.advance(environment, collector_id=COLLECTOR,
                     observed_through=datetime.now(UTC) - timedelta(seconds=1))


def test_a_handoff_goes_from_registration_to_admission_through_the_service(service):
    s, p = service, service["people"]
    register_everything(s)
    compiled = s["plane"].compile(p[Role.PLANNER], request_of(s["world"]))
    assert compiled["status"] == "COMPILED", compiled["blockers"]
    s["plane"].approve(p[Role.APPROVER], compiled["application_id"], compiled["plan_id"],
                       "approval-1")
    feeds_complete(s, compiled)
    admitted = s["plane"].admit(p[Role.OPERATOR], compiled["application_id"], "approval-1")
    status = s["plane"].status(p[Role.AUDITOR], admitted["application_id"],
                               admitted["unit_digest"])
    assert status["state"] == "SOURCE_ACTIVE" and status["next_operation"] == 0
    assert [h["actor"] for h in status["history"]] == [p[Role.OPERATOR].subject]


@pytest.mark.postgres_tls
def test_stream_reconnect_and_expiry_follow_actual_plan_authority(service, tmp_path, monkeypatch):
    from time import time

    import httpx
    from oidc_fixture import AUDIENCE, ISSUER, Issuer
    from qualification_orders import serve
    from qualification_postgres import certificates
    from sova.service import plan_updates
    from sova.service.api import create_app
    from sova.service.auth import BearerAuthenticator

    s, people = service, service["people"]
    plane, tenant, app = s["plane"], s["tenant"], s["app"]
    register_everything(s)
    compiled = plane.compile(people[Role.PLANNER], request_of(s["world"]))
    assert compiled["status"] == "COMPILED"
    feeds_complete(s, compiled)
    root = f"/v1/tenants/{tenant}/applications/{app}"
    path = root + "/plans/" + compiled["plan_id"]
    issuer = Issuer()
    skew = [0]
    auth = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=issuer.jwks, clock=lambda: time() + skew[0])
    valid = issuer.token(tenant, "auditor")
    near_expiry = issuer.token(tenant, "auditor", exp=int(time()) + 12)
    monkeypatch.setattr(plan_updates, "UPDATE_SECONDS", .05)
    monkeypatch.setattr(plan_updates, "STREAM_SECONDS", 5.0)
    certificates(tmp_path)

    def change(lines):
        cursor = next(line for line in lines if line.startswith("id: ")).removeprefix("id: ")
        assert len(cursor) == 64 and next(lines) == "event: plan-update" and next(lines) == "data: {}"
        assert next(lines) == ""
        return cursor

    with serve(create_app(plane, auth), certificate=tmp_path / "server/server.pem",
               key=tmp_path / "server/server-key.pem") as origin:
        import ssl

        trust = ssl.create_default_context(cafile=str(tmp_path / "ca.pem"))
        with httpx.Client(base_url=origin, verify=trust, trust_env=False, timeout=5) as caller:
            assert caller.get(path + "/updates").status_code == 401
            assert caller.get(path + "/updates", headers=issuer.token("foreign", "auditor")).status_code == 403
            assert caller.get(path + "/updates", headers=issuer.token(tenant, "ai_invoker")).status_code == 403
            assert caller.get(path + "/updates", headers=valid | {"Last-Event-ID": "wrong"}).status_code == 422
            with caller.stream("GET", path + "/updates", headers=valid) as first:
                assert first.status_code == 200 and first.headers["cache-control"] == "no-store"
                assert first.headers["content-type"].startswith("text/event-stream")
                events = first.iter_lines()
                original = change(events)
                plane.approve(people[Role.APPROVER], app, compiled["plan_id"], "stream-approval")
                approved = change(events)
                assert approved != original
            with caller.stream("GET", path + "/updates", headers=near_expiry | {"Last-Event-ID": approved}) as resumed:
                messages = resumed.iter_lines()
                assert next(messages) == ": current" and next(messages) == ""
                admission = plane.admit(people[Role.OPERATOR], app, "stream-approval")
                assert change(messages) not in (approved, original)
                read = caller.get(root + "/units/" + admission["unit_digest"], headers=valid)
                assert read.json()["state"] == "SOURCE_ACTIVE"
                skew[0] = 15
                assert all(not line.startswith("id: ") for line in messages)
            assert caller.get(path + "/updates", headers=near_expiry).status_code == 401


def test_independent_protection_publication_and_signed_evidence_use_real_database(service):
    s, people = service, service["people"]
    register_everything(s)
    tenant, app = s["tenant"], s["app"]
    plane = ControlPlane(s["connect"], clock=s["plane"].clock, settings=replace(
        s["plane"].settings, protection_evidence_issuer="protection-verifier",
    ))
    assert plane.compile(people[Role.PLANNER], request_of(s["world"])) == {
        "status": "NEEDS_EVIDENCE",
        "blockers": [{"stage": "C4", "code": "DIRECTIONAL_PROTECTION_POLICY_REQUIRED"}],
    }
    source, target = (s["world"][side] for side in ("source", "target"))
    baseline = production_protection_profile()
    now = plane.clock()

    def endpoint(environment, objective):
        return ProtectionEndpoint(
            ResourceScope(tenant, app, environment.profile_id,
                          f"{environment.profile_id}.{objective.objective_id}"),
            str(environment.provider), "access-policy", Availability.AVAILABLE,
            Availability.AVAILABLE, "a" * 64, "b" * 64, environment.fingerprint,
            objective.accepted_verifiers[0],
        )

    policy = ProtectionPolicy(
        tenant, app, 1,
        tuple(ProtectionRequirement(o.objective_id, o.family, o.objective_id,
                                    endpoint(source, o), endpoint(target, o))
              for o in baseline.objectives),
        now - timedelta(seconds=3), now + timedelta(minutes=5), baseline.fingerprint,
    )
    with pytest.raises(Forbidden):
        plane.publish_protection_policy(people[Role.OPERATOR], app, policy.document,
                                        expected_revision=0)
    actor = people[Role.PROTECTION_PUBLISHER]
    saved = plane.publish_protection_policy(actor, app, policy.document, expected_revision=0)
    assert saved == {"revision": 1, "digest": policy.fingerprint}
    signer = Ed25519EvidenceSigner(Ed25519PrivateKey.generate(), issuer_id="protection-verifier",
                                   key_id="first")
    rows = [(row.obligation(side), getattr(row, side))
            for row in policy.requirements for side in ("source", "target")]
    trust = VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex,
                          tuple(item.scope for item, _ in rows),
                          tuple(sorted({item.verifier_version for item, _ in rows})),
                          now - timedelta(minutes=1), now + timedelta(minutes=5))
    PostgresVerifierRegistry(s["connect"], tenant_id=tenant, application_id=app).publish(
        VerifierTrustChange(tenant, app, 1, trust, "security-requester", "security-approver",
                            "Independent protection verifier", now, now + timedelta(minutes=1)))
    frozen = {"tenant_id": tenant, "service_id": app,
              "environments": {"source": source.profile_id, "target": target.profile_id},
              "inputs": {"protection_policy_digest": policy.fingerprint,
                         "source_profile_digest": source.fingerprint,
                         "target_profile_digest": target.fingerprint}}
    for index, (item, bound_endpoint) in enumerate(rows, 1):
        observation = EvidenceRecord(
            f"observation-{index}", item.obligation_id, item.scope,
            bound_endpoint.revisions(policy.fingerprint), item.verifier_version,
            now, now + timedelta(minutes=2), VerificationResult.PASS, "observation", "c" * 64,
        )
        if index == len(rows):
            coordinator, _ = plane._coordinator(tenant, app)
            with pytest.raises(ContractError, match="Current protection evidence required"):
                coordinator.protection(frozen)
        envelope = signer.sign(observation, issued_at=now)
        plane.attest(people[Role.ATTESTOR], envelope.document)
    restarted, _ = plane._coordinator(tenant, app)
    restarted.protection(frozen)
    plane.publish_protection_policy(actor, app, replace(policy, revision=2).document,
                                    expected_revision=1)
    with pytest.raises(ContractError, match="differs from approval"):
        restarted.protection(frozen)


def test_each_operation_needs_its_role(service):
    s, p = service, service["people"]
    w = s["world"]
    with pytest.raises(Forbidden):
        s["plane"].register(p[Role.PLANNER], "environment_profile", w["source"].profile_id,
                            codecs.encode(w["source"]), expected_revision=0)
    with pytest.raises(Forbidden):
        s["plane"].attest(p[Role.REGISTRAR], w["sign"](w["contract"]).document)
    with pytest.raises(Forbidden):
        s["plane"].compile(p[Role.APPROVER], request_of(w))


def test_whoever_compiled_a_plan_cannot_approve_it(service):
    s = service
    register_everything(s)
    both = Principal("planner-and-approver", s["tenant"],
                     frozenset({Role.PLANNER, Role.APPROVER}))
    compiled = s["plane"].compile(both, request_of(s["world"]))
    with pytest.raises(Forbidden, match="Separation of duties"):
        s["plane"].approve(both, compiled["application_id"], compiled["plan_id"], "approval-1")


def test_an_attestation_for_another_tenant_or_without_trust_is_refused(service):
    s, p = service, service["people"]
    stranger = Principal("attestor-person", "tenant-" + uuid4().hex,
                         frozenset({Role.ATTESTOR}))
    with pytest.raises(Forbidden, match="another tenant"):
        s["plane"].attest(stranger, s["world"]["sign"](s["world"]["contract"]).document)
    other = build_world(s["world"]["now"], contract=s["world"]["contract"])  # untrusted key
    with pytest.raises(ContractError):
        s["plane"].attest(p[Role.ATTESTOR], other["sign"](other["contract"]).document)


def test_inputs_changed_after_approval_refuse_admission(service):
    s, p = service, service["people"]
    register_everything(s)
    w = s["world"]
    compiled = s["plane"].compile(p[Role.PLANNER], request_of(w))
    s["plane"].approve(p[Role.APPROVER], compiled["application_id"], compiled["plan_id"],
                       "approval-1")
    feeds_complete(s, compiled)
    # The target environment is re-registered after the approval.
    moved = replace(w["target"], revision=w["target"].revision + 1)
    s["plane"].register(p[Role.REGISTRAR], "environment_profile", moved.profile_id,
                        codecs.encode(moved), expected_revision=1)
    with pytest.raises(ContractError):
        s["plane"].admit(p[Role.OPERATOR], compiled["application_id"], "approval-1")


def test_a_plan_with_blockers_is_not_stored(service):
    s, p = service, service["people"]
    register_everything(s)
    request = replace(request_of(s["world"]), nodes=("api-a",))  # splits a shared write
    result = s["plane"].compile(p[Role.PLANNER], request)
    assert result["status"] != "COMPILED" and result["blockers"]
    assert "plan_id" not in result
