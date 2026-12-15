"""Publish and read residence evidence on the plan's independent channel."""

from contextlib import nullcontext

from sova_security.adapters.documents import document_hash

from sova.adapters.ed25519_evidence import Ed25519EvidenceVerifier
from sova.adapters.postgres_compiled_plans import PostgresCompiledPlans
from sova.adapters.postgres_evidence_observations import PostgresEvidenceObservations, lock_app_evidence, observation_text
from sova.adapters.postgres_signed_evidence import PostgresSignedEvidence
from sova.adapters.postgres_verifier_registry import PostgresVerifierRegistry
from sova.domain.contracts import ContractError
from sova.domain.placement import PLACEMENT_VERIFIER, placement_requirements, validate_placement


class PlacementObservations:
    def __init__(self, lifecycle, application, *, issuer, clock, incompatible_issuers):
        self.lifecycle, self.application = lifecycle, application
        self.tenant, self.issuer, self.clock = lifecycle.tenant_id, issuer, clock
        self.compiled = PostgresCompiledPlans(lifecycle.connect, tenant_id=self.tenant)
        self.artifacts = PostgresEvidenceObservations(lifecycle.connect, tenant_id=self.tenant)
        self.signed = PostgresSignedEvidence(lifecycle.connect, tenant_id=self.tenant)
        self.registry = PostgresVerifierRegistry(lifecycle.connect, tenant_id=self.tenant,
                                                 application_id=application)
        self.incompatible_issuers = list(incompatible_issuers)

    def _trust(self, conn, envelope):
        # Hold the registry publication barrier so the lookup and the historical
        # key separation check see the same committed trust history.
        conn.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended('sova.registry.feed.v1/' || %s,0))",
                     (self.tenant,))
        change = self.registry._latest(conn, envelope.issuer_id, envelope.key_id)
        if change is None:
            raise ContractError("Current placement verifier trust required")
        trust = change.trust
        if conn.execute("""SELECT EXISTS (SELECT 1 FROM sova_control.verifier_trust_events
            WHERE tenant_id=%s AND application_id=%s AND issuer_id=ANY(%s)
              AND document #>> '{trust,public_key_hex}'=%s)""",
            (self.tenant, self.application, self.incompatible_issuers, trust.public_key_hex)).fetchone()[0]:
            raise ContractError("Placement verifier must use separate signing key material")
        return trust

    def requirements(self, plan, *, connection=None):
        if plan.origin_plan_digest is None or (plan.tenant_id, plan.application_id) != (self.tenant, self.application):
            raise ContractError("Compiled placement plan must match the application")
        with (self.lifecycle.transaction() if connection is None else nullcontext(connection)) as conn:
            return placement_requirements(self.compiled._load(conn, plan.origin_plan_digest))

    def publish(self, plan_id, envelope, artifact, *, actor):
        record = envelope.evidence
        if envelope.issuer_id != self.issuer or self.issuer is None:
            raise ContractError("Evidence must be signed by the registered independent placement issuer")
        trust_lock = document_hash({"tenant": self.tenant, "app": self.application,
                                    "issuer": envelope.issuer_id, "key": envelope.key_id})
        with self.lifecycle.transaction() as conn:
            conn.execute("SET LOCAL statement_timeout='2500ms'")
            plan = self.lifecycle._get_plan(conn, self.application, plan_id)
            requirements = self.requirements(plan, connection=conn)
            obligation = next((item for item in plan.obligations if item.obligation_id == record.obligation_id), None)
            if obligation is None or record.obligation_id not in requirements:
                raise ContractError("The plan lacks this placement obligation")
            lock_app_evidence(conn, self.tenant, self.application, shared=False)
            conn.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", (trust_lock,))
            trust = self._trust(conn, envelope)
            now, = conn.execute("SELECT clock_timestamp()").fetchone()
            validate_placement(record, artifact, plan=plan, obligation=obligation,
                               requirement=requirements[record.obligation_id], now=now)
            Ed25519EvidenceVerifier(lambda *_: trust).verify(envelope, expected_record=record, now=now)
            if self.artifacts._insert_attested(conn, envelope, observation_text(artifact)):
                self.lifecycle.audit(conn, self.tenant, self.application, record.evidence_id,
                                     "placement_observation_published", actor, 1)
        return {"evidence_id": record.evidence_id, "result": str(record.result),
                "artifact_sha256": record.artifact_digest, "authorizes_execution": False}

    def current(self, plan, obligation, *, requirement=None):
        if self.issuer is None or obligation.verifier_version != PLACEMENT_VERIFIER:
            return ()
        try:
            if requirement is None:
                requirement = self.requirements(plan).get(obligation.obligation_id)
            if requirement is None:
                return ()
            envelope = self.signed.current_envelope(obligation.scope, obligation_id=obligation.obligation_id,
                                                    issuer_id=self.issuer)
            record = envelope.evidence
            artifact = self.artifacts.get(self.application, record.artifact_digest)
            if not artifact or artifact["obligation_id"] != obligation.obligation_id:
                return ()
            with self.lifecycle.transaction() as conn:
                conn.execute("SET LOCAL statement_timeout='2500ms'")
                trust = self._trust(conn, envelope)
                now = self.clock()
                validate_placement(record, artifact["observation"], plan=plan, obligation=obligation,
                                   requirement=requirement, now=now)
                Ed25519EvidenceVerifier(lambda *_: trust).verify(envelope, expected_record=record, now=now)
        except Exception:
            # Missing, ambiguous, expired, tampered or unreachable evidence grants nothing.
            return ()
        return (record,)
