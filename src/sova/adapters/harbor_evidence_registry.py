"""Recover current Harbor evidence from the independent signed evidence store."""

from contextlib import nullcontext

from sova.adapters.ed25519_evidence import Ed25519EvidenceVerifier
from sova.adapters.postgres_evidence_observations import lock_app_evidence, read_current_channel_envelope
from sova.adapters.postgres_governance_evidence import security_hold_snapshot
from sova.adapters.postgres_plans import PostgresLifecycleRepository
from sova.adapters.postgres_registrations import PostgresRegistrations
from sova.adapters.postgres_verifier_registry import PostgresVerifierRegistry
from sova.application.harbor_patch_admission import HarborPatchProof, require_rehearsal_binding
from sova.domain.contracts import ContractError, ResourceScope, digest, identifier, utc
from sova.domain.sandbox_artifacts import HarborPatchRegistration, artifact_obligations, assess_sandbox_artifact, harbor_registration_subject
from sova.domain.signed_evidence import EvidenceEnvelope
from sova.ports.plans import RecordNotFound
from sova_security.adapters.documents import document_hash
from sova_security.adapters.postgres_modernization import PostgresSecurityArtifacts
from sova_security.domain.remediation import RehearsalRequest


def require_harbor_environment(candidate, profile):
    if profile is None or profile.digest != candidate.environment_digest:
        raise ContractError("Harbor target environment registration is no longer current")
    architecture = candidate.artifact.image_architecture
    if architecture is not None and profile.value.architecture != architecture:
        raise ContractError("Harbor image architecture differs from the registered environment")


class HarborEvidenceRegistry:
    def __init__(self, *, registration_for, current_envelope, resolve_trust, clock, hold_snapshot):
        if not all(callable(port) for port in (registration_for, current_envelope, resolve_trust, clock, hold_snapshot)):
            raise ContractError("Registered Harbor artifact and signed evidence ports required")
        self.registration_for = registration_for
        self.current_envelope = current_envelope
        self.resolve_trust = resolve_trust
        self.clock = clock
        self.hold_snapshot = hold_snapshot

    @classmethod
    def from_postgres(cls, connect, *, tenant_id, application_id, clock, connection=None):
        application = identifier(application_id)
        registrations = PostgresRegistrations(connect, tenant_id=tenant_id)
        trust = PostgresVerifierRegistry(connect, tenant_id=tenant_id, application_id=application)
        lifecycle = PostgresLifecycleRepository(connect, tenant_id=tenant_id, clock=clock)

        def transaction():
            return lifecycle.transaction() if connection is None else nullcontext(connection)

        def read(rehearsal_digest, scope):
            if (scope.tenant_id, scope.application_id) != (tenant_id, application):
                raise ContractError("Harbor verification belongs to another application")
            with transaction() as conn:
                conn.execute("SET LOCAL statement_timeout='2500ms'")
                current = registrations._current(conn, "harbor_patch", harbor_registration_subject(rehearsal_digest, scope))
                candidate = current.value if current is not None else None
                if candidate is not None and candidate.active:
                    require_harbor_environment(candidate, registrations._current(conn, "environment_profile", scope.environment_id))
                return candidate

        def envelope(scope, *, obligation_id, issuer_id):
            with transaction() as conn:
                conn.execute("SET LOCAL statement_timeout='2500ms'")
                return read_current_channel_envelope(conn, scope, obligation_id=obligation_id, issuer_id=issuer_id)

        def resolve(issuer, key):
            with transaction() as conn:
                conn.execute("SET LOCAL statement_timeout='2500ms'")
                if connection is not None:
                    lock = document_hash({"tenant": tenant_id, "app": application, "issuer": issuer, "key": key})
                    conn.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", (lock,))
                change = trust._latest(conn, issuer, key)
                if change is None:
                    raise RecordNotFound("Verifier trust not found")
                return change.trust

        def holds():
            with transaction() as conn:
                conn.execute("SET LOCAL statement_timeout='2500ms'")
                return security_hold_snapshot(conn, lifecycle, application)

        return cls(registration_for=read, current_envelope=envelope, resolve_trust=resolve, clock=clock, hold_snapshot=holds)

    def lookup(self, rehearsal_digest, scope):
        """Wrong, absent or withdrawn registrations cannot select earlier evidence."""
        digest(rehearsal_digest)
        if not isinstance(scope, ResourceScope):
            raise ContractError("Exact Harbor evidence scope required")
        hold_state = self.hold_snapshot()
        active, released_at = hold_state
        if active:
            return None
        registration = self.registration_for(rehearsal_digest, scope)
        if registration is None:
            return None
        if (not isinstance(registration, HarborPatchRegistration)
                or (registration.rehearsal_digest, registration.sandbox.scope) != (rehearsal_digest, scope)):
            raise ContractError("Harbor registration differs from the requested patch and target")
        if not registration.active:
            return None
        issuers = dict(registration.issuers)
        evidence, envelopes, trusts = [], {}, {}

        def current_trust(issuer, key):
            pair = (issuer, key)
            if pair not in trusts:
                trusts[pair] = self.resolve_trust(issuer, key)
            return trusts[pair]

        verifier = Ed25519EvidenceVerifier(current_trust)
        for test in artifact_obligations(registration.sandbox):
            issuer = issuers[test.verifier_version]
            try:
                envelope = self.current_envelope(scope, obligation_id=test.obligation_id, issuer_id=issuer)
            except RecordNotFound:
                return None
            if not isinstance(envelope, EvidenceEnvelope):
                raise ContractError("Typed signed Harbor evidence required")
            record = envelope.evidence
            if (record.scope, record.obligation_id, record.verifier_version, envelope.issuer_id) != (
                scope, test.obligation_id, test.verifier_version, issuer,
            ):
                raise ContractError("Current Harbor evidence differs from its registered producer channel")
            if released_at is not None and record.observed_at <= released_at:
                return None
            evidence.append(verifier.verify(envelope, expected_record=record, now=self.clock()))
            envelopes[test.obligation_id, issuer] = envelope
        if self.registration_for(rehearsal_digest, scope) != registration or self.hold_snapshot() != hold_state:
            return None
        if any(self.resolve_trust(*pair) != seen for pair, seen in trusts.items()):
            return None
        try:
            if any(self.current_envelope(scope, obligation_id=obligation, issuer_id=issuer) != seen
                   for (obligation, issuer), seen in envelopes.items()):
                return None
        except RecordNotFound:
            return None
        trust_until = min(trust.valid_until for trust in trusts.values())
        if utc(self.clock()) >= trust_until:
            return None
        return HarborPatchProof(registration.sandbox, registration.artifact, tuple(evidence), registration.environment_digest,
                                trust_until)


def current_harbor_runtime_candidate(conn, lifecycle, program, policy):
    scope = program.target_scope
    if scope.tenant_id != lifecycle.tenant_id:
        raise ContractError("Harbor runtime candidate crosses the registered tenant")
    if security_hold_snapshot(conn, lifecycle, scope.application_id)[0]:
        raise ContractError("An active security hold blocks Harbor runtime evidence")
    lock_app_evidence(conn, scope.tenant_id, scope.application_id, shared=True)
    subject = harbor_registration_subject(policy["rehearsal_sha256"], scope)
    head = conn.execute("""SELECT digest FROM sova_control.registration_heads
        WHERE tenant_id=%s AND kind='harbor_patch' AND subject_id=%s FOR SHARE""", (scope.tenant_id, subject)).fetchone()
    if head != (policy["registration_sha256"],):
        raise ContractError("The reviewed Harbor candidate registration is no longer current")
    registrations = PostgresRegistrations(lifecycle.connect, tenant_id=scope.tenant_id)
    candidate = registrations._current(conn, "harbor_patch", subject).value
    if not candidate.active or candidate.sandbox.scope != scope or candidate.artifact.image_digest != policy["image_sha256"]:
        raise ContractError("Current Harbor registration differs from the approved runtime image")
    artifacts = PostgresSecurityArtifacts(lifecycle.connect, tenant_id=scope.tenant_id)
    artifacts._lock(conn, candidate.proposal_scope, candidate.rehearsal_digest)
    try:
        stored = artifacts._get(conn, candidate.proposal_scope, candidate.rehearsal_digest)
    except RecordNotFound:
        raise ContractError("The reviewed Harbor rehearsal is missing") from None
    rehearsal = stored.value
    if stored.revoked or not isinstance(rehearsal, RehearsalRequest):
        raise ContractError("The Harbor rehearsal is no longer active")

    def clock():
        return utc(conn.execute("SELECT clock_timestamp()").fetchone()[0])

    registry = HarborEvidenceRegistry.from_postgres(lifecycle.connect, tenant_id=scope.tenant_id,
                                                   application_id=scope.application_id, clock=clock, connection=conn)
    proof = registry.lookup(candidate.rehearsal_digest, scope)
    if proof is None or proof.artifact != candidate.artifact or proof.sandbox != candidate.sandbox:
        raise ContractError("The current Harbor verifier evidence does not match the registered candidate")
    require_rehearsal_binding(rehearsal, proof.sandbox, proof.artifact)
    now = clock()
    report = assess_sandbox_artifact(proof.sandbox, proof.artifact, proof.evidence,
        policy_digest=rehearsal.proposal.policy_digest, environment_digest=proof.environment_digest, now=now)
    valid_until = min(rehearsal.valid_until, proof.artifact.valid_until, proof.trust_until,
                      *(item.valid_until for item in proof.evidence))
    if not (report["eligible_for_approval"] and rehearsal.created_at <= now < valid_until):
        raise ContractError("Current Harbor candidate is outside its verified eligibility window")
    return valid_until
