"""Recheck the approved protection policy using current independent observations."""

from sova_security.domain.protection_parity import assess_protection
from sova_security.domain.protection_profiles import production_protection_profile

from sova.application.handoff_coordinator import SignedObligationEvidence
from sova.domain.contracts import ContractError


class MigrationProtection:
    def __init__(self, *, latest_policy, current_envelope, resolve_trust, issuer, clock,
                 hold_snapshot=lambda: ((), None)):
        self.latest_policy = latest_policy
        self.current_envelope = current_envelope
        self.resolve_trust = resolve_trust
        self.issuer = issuer
        self.clock = clock
        self.hold_snapshot = hold_snapshot

    def __call__(self, document):
        report = self.assess(document)
        if report["hold_active"]:
            raise ContractError("Security hold prevents cutover protection approval")
        if not report["accepted"]:
            missing = [row["requirement_id"] for row in report["requirements"]
                       if row["required"] and not row["accepted"]]
            raise ContractError("Current protection evidence required: " + ",".join(missing))

    def assess(self, document):
        """Current observations for the approved scope; no execution authority."""
        inputs = document["inputs"]
        expected = inputs.get("protection_policy_digest")
        if expected is None:
            raise ContractError("Migration plan must pin the directional protection policy")
        policy = self._policy(document, expected)
        hold_state = self.hold_snapshot()
        active, released_at = hold_state
        production_protection_profile().require_policy(policy)
        obligations = []
        for requirement in policy.requirements:
            for side in ("source", "target"):
                endpoint = getattr(requirement, side)
                if (endpoint.scope.environment_id, endpoint.environment_digest) != (
                    document["environments"][side], inputs[f"{side}_profile_digest"]
                ):
                    raise ContractError("Protection policy endpoint differs from the approved environment")
                obligations.append(requirement.obligation(side))
        signed = SignedObligationEvidence(
            current_envelope=self.current_envelope,
            resolve_trust=self.resolve_trust,
            issuers={obligation.verifier_version: self.issuer for obligation in obligations},
            clock=self.clock,
        )
        observed = tuple(record for obligation in obligations for record in signed(obligation)
                         if record.observed_at >= policy.issued_at)
        evidence = tuple(record for record in observed if released_at is None or record.observed_at > released_at)
        self._policy(document, expected)
        if self.hold_snapshot() != hold_state:
            raise ContractError("Security holds changed during protection assessment")
        report = assess_protection(policy, evidence, now=self.clock())
        required = {obligation.obligation_id for obligation in obligations if obligation.required}
        refresh = (released_at is not None and any(record.observed_at <= released_at
                   and record.obligation_id in required for record in observed))
        return report | {"accepted": report["accepted"] and not active,
                         "hold_active": bool(active), "evidence_refresh_required": refresh and not report["accepted"]}

    def _policy(self, document, expected):
        try:
            policy = self.latest_policy(document["service_id"])
        except Exception as exc:
            raise ContractError("Current directional protection policy unavailable") from exc
        if (policy.tenant_id, policy.application_id, policy.fingerprint) != (
            document["tenant_id"], document["service_id"], expected
        ):
            raise ContractError("Current directional protection policy differs from approval")
        return policy
