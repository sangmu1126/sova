"""Bind the live local model's synthetic behavior test to one migration run."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from sova.adapters.ed25519_evidence import Ed25519EvidenceSigner
from sova.adapters.postgres_evidence_observations import observation_text
from sova.adapters.postgres_migration_programs import PostgresMigrationProgramRepository
from sova.adapters.postgres_plans import PostgresLifecycleRepository
from sova.adapters.postgres_verifier_registry import PostgresVerifierRegistry
from sova.adapters.registration.registry_codec import encode
from sova.application.service_contracts import example_service_contract
from sova.domain import ai_dispatch_evidence, ai_quality_evidence
from sova.domain.contracts import ResourceScope, canonical_json
from sova.domain.evidence import EvidenceRecord, Gate, RevisionSet, VerificationObligation, VerificationResult
from sova.domain.migration_program import MigrationArea, ProgramRequirement, bind_program_observation, six_area_program
from sova.domain.service_contracts import ServiceContract
from sova.domain.signed_evidence import VerifierTrust
from sova.domain.verifier_registry import VerifierTrustChange
from sova.service.control_plane import ControlPlane, Principal, Role
from sova.service.operational_reads import OperationalReadModels


class LocalModelQualityRun:
    def __init__(self, connect, scope, route, cases, *, minimum_correct, group_thresholds=None, maximum_case_ms=10_000):
        tenant, application, environment = scope.tenant_id, scope.application_id, scope.environment_id
        self.control = ControlPlane(connect, settings=None, clock=lambda: datetime.now(UTC))
        self.target = ResourceScope(tenant, application, environment, "orders")
        self.run = {"run_id": "local-model-behavior", "cutover_operation_id": "local-model-shift",
                    "postcheck_operation_id": "local-model-watch"}
        self.dispatch = {"endpoint_id": scope.resource_id, "policy_digest": route["policy_digest"],
                         "deployment_revision": route["deployment_revision"], "samples": len(cases), "max_age_seconds": 180}
        self.suite = {"version": 1, "cases": [
            {"input_sha256": sha256(text.encode()).hexdigest(), "expected_output_sha256": sha256(label.encode()).hexdigest()}
            | ({"groups": [locale, f"{locale}-{label}"]} if group_thresholds else {})
            for locale, text, label in cases]}
        self.policy = {"suite_sha256": sha256(canonical_json(self.suite, limit=65536).encode()).hexdigest(),
                       "minimum_correct": minimum_correct, "maximum_case_ms": maximum_case_ms}
        if group_thresholds:
            self.policy["minimum_correct_by_group"] = group_thresholds
        contract = example_service_contract().document
        contract["metadata"].update(tenant_id=tenant, id=application)
        contract["spec"]["security"]["program_gate_required"] = True
        contract["spec"]["operations"].update({ai_dispatch_evidence.POLICY_FIELD: self.dispatch,
                                                 ai_quality_evidence.POLICY_FIELD: self.policy})
        self.contract = ServiceContract.from_document(contract)
        self.control.register(Principal("quality-registrar", tenant, frozenset({Role.REGISTRAR})), "service_contract",
                              application, encode(self.contract), expected_revision=0)
        issued = datetime.now(UTC) - timedelta(seconds=1)
        expires = issued + timedelta(minutes=4)
        revisions = RevisionSet(route["deployment_revision"], route["policy_digest"], self.policy["suite_sha256"],
                                self.contract.fingerprint)
        base = six_area_program(replace(self.target, environment_id="source-local"), self.target, revisions,
                                issued_at=issued, valid_until=expires, run=self.run)
        issuers = {item.obligation.verifier_version: "outside-local-model-proof" for item in base.requirements}
        registry = PostgresVerifierRegistry(connect, tenant_id=tenant, application_id=application)
        self.producers = {}
        for channel, name in ((ai_dispatch_evidence, "local-provider-auditor"), (ai_quality_evidence, "local-quality-verifier")):
            signer = Ed25519EvidenceSigner(Ed25519PrivateKey.generate(), issuer_id=name, key_id=name)
            obligation = VerificationObligation(channel.OBLIGATION, self.target, Gate.BEHAVIOR, channel.VERIFIER)
            self.producers[channel] = (signer, obligation)
            issuers[channel.VERIFIER] = name
            trust = VerifierTrust(name, signer.key_id, signer.public_key_hex, (self.target,), (channel.VERIFIER,), issued, expires)
            registry.publish(VerifierTrustChange(tenant, application, 1, trust, "test-requester", "test-approver",
                                                "Dedicated local model evidence verifier", datetime.now(UTC), expires))
        self.program = replace(base, requirements=base.requirements + tuple(
            ProgramRequirement(MigrationArea.AI_RESIDENCY, item, "Verify the registered local model")
            for _, item in self.producers.values()), verifier_issuers=tuple(sorted(issuers.items())),
            service_contract_digest=self.contract.fingerprint)
        PostgresMigrationProgramRepository(PostgresLifecycleRepository(connect, tenant_id=tenant)).save_program(
            self.program, actor_id="quality-registrar")
        self.request_ids = ai_dispatch_evidence.request_ids(self.program, self.dispatch)
        self.readers = OperationalReadModels([{"tenant_id": tenant, "application_id": application, "health": None, "cost": None,
            "migration_program": {"program_sha256": self.program.fingerprint, "run": self.run, "issuers": issuers,
                                  "contract_sha256": self.contract.fingerprint}}])

    def publish(self, receipts, results):
        assessment = ai_quality_evidence.summarize(self.program, self.policy, self.dispatch, self.suite, receipts, results)
        dispatch = assessment["dispatch"]
        end = datetime.fromisoformat(dispatch["last_validated_at"])
        expiry = ai_dispatch_evidence.expiry(dispatch, self.program, self.dispatch)
        disposition = ai_quality_evidence.verdict(assessment, self.policy, self.dispatch, self.program,
                                                  observed_at=end, valid_until=expiry)
        tenant, application = self.target.tenant_id, self.target.application_id
        attestor = Principal("quality-attestor", tenant, frozenset({Role.ATTESTOR}))
        for channel, observation in ((ai_dispatch_evidence, dispatch), (ai_quality_evidence, assessment)):
            signer, test = self.producers[channel]
            artifact = bind_program_observation(self.program, self.contract.fingerprint, test.obligation_id, observation, run=self.run)
            result = disposition if channel is ai_quality_evidence else VerificationResult.PASS
            evidence = EvidenceRecord(test.verifier_version + "-result", test.obligation_id, test.scope, self.program.revisions,
                test.verifier_version, end, expiry, result, channel.METHOD,
                sha256(observation_text(artifact).encode()).hexdigest())
            self.control.publish_migration_observation(attestor, application, self.readers,
                {"envelope": signer.sign(evidence, issued_at=end).document, "artifact": artifact})
        readback = self.control.migration_readiness(Principal("quality-reader", tenant, frozenset({Role.AUDITOR})),
                                                   application, self.readers)["report"]
        row = next(row for area in readback["areas"] for row in area["requirements"] if row["id"] == ai_quality_evidence.OBLIGATION)
        assert row["result"] == disposition.value.lower() and readback["execution_authorized"] is False
        return row["proof"]["ai_quality_evidence"] | {"program_sha256": self.program.fingerprint,
               "provider_receipt_sha256": dispatch["receipt_set_sha256"], "verified_group_count": len(assessment.get("groups", {})),
               "verification_result": row["result"]}
