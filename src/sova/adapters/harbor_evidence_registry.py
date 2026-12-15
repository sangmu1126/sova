"""Recover current Harbor evidence from the independent signed evidence store."""

from sova.adapters.ed25519_evidence import Ed25519EvidenceVerifier
from sova.adapters.postgres_governance_evidence import security_hold_snapshot
from sova.adapters.postgres_plans import PostgresLifecycleRepository
from sova.adapters.postgres_registrations import PostgresRegistrations
from sova.adapters.postgres_signed_evidence import PostgresSignedEvidence
from sova.adapters.postgres_verifier_registry import PostgresVerifierRegistry
from sova.application.harbor_patch_admission import HarborPatchProof
from sova.domain.contracts import ContractError, ResourceScope, digest, identifier, utc
from sova.domain.sandbox_artifacts import HarborPatchRegistration, artifact_obligations, harbor_registration_subject
from sova.domain.signed_evidence import EvidenceEnvelope
from sova.ports.plans import RecordNotFound


def registered_harbor_candidate(registrations, rehearsal_digest, scope):
    subject = harbor_registration_subject(rehearsal_digest, scope)
    if registrations.tenant_id != scope.tenant_id:
        raise ContractError("Requested Harbor registration belongs to another tenant")
    revision = registrations.current("harbor_patch", subject)
    return revision.value if revision is not None else None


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
    def from_postgres(cls, connect, *, tenant_id, application_id, clock):
        application = identifier(application_id)
        registrations = PostgresRegistrations(connect, tenant_id=tenant_id)
        evidence = PostgresSignedEvidence(connect, tenant_id=tenant_id)
        trust = PostgresVerifierRegistry(connect, tenant_id=tenant_id, application_id=application)
        lifecycle = PostgresLifecycleRepository(connect, tenant_id=tenant_id, clock=clock)

        def read(rehearsal_digest, scope):
            if scope.application_id != application:
                raise ContractError("Harbor verification belongs to another application")
            candidate = registered_harbor_candidate(registrations, rehearsal_digest, scope)
            if candidate is None or not candidate.active:
                return candidate
            profile = registrations.current("environment_profile", scope.environment_id)
            require_harbor_environment(candidate, profile)
            return candidate

        def holds():
            with lifecycle.transaction() as conn:
                conn.execute("SET LOCAL statement_timeout='2500ms'")
                return security_hold_snapshot(conn, lifecycle, application)

        return cls(registration_for=read, current_envelope=evidence.current_envelope,
                   resolve_trust=trust.resolve, clock=clock, hold_snapshot=holds)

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
