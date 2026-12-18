"""Preserve and authenticate worker measurements for an exact frozen plan."""

from datetime import timedelta
from hashlib import sha256
from uuid import uuid4

from psycopg import Error as PostgresError
from sova_security.adapters.documents import document_hash

from sova.adapters.ed25519_evidence import Ed25519EvidenceVerifier
from sova.adapters.evidence_bounds import bounded
from sova.adapters.postgres_compiled_plans import PostgresCompiledPlans
from sova.adapters.postgres_evidence_observations import PostgresEvidenceObservations, observation_text
from sova.adapters.postgres_verifier_registry import PostgresVerifierRegistry
from sova.adapters.signed_evidence_codec import decode_envelope
from sova.domain.contracts import ContractError, utc
from sova.domain.environments import VM_INDEXED_READINESS, VM_READINESS
from sova.domain.evidence import EvidenceRecord, VerificationResult
from sova.domain.json_documents import json_document
from sova.domain.plan_compiler import MAX_PLAN_BYTES

_BINDING = "sova_plan_binding"
_LIFETIME = timedelta(minutes=30)


def _binding(plan, obligation_id):
    return {"plan_id": plan.plan_id, "plan_digest": plan.fingerprint, "obligation_id": obligation_id}


class PlanWorkerEvidence:
    def __init__(self, lifecycle, application, *, issuer, verifier, clock):
        self.lifecycle, self.application = lifecycle, application
        self.tenant = lifecycle.tenant_id
        self.issuer, self.verifier, self.clock = issuer, verifier, clock
        self.artifacts = PostgresEvidenceObservations(lifecycle.connect, tenant_id=self.tenant)
        self.registry = PostgresVerifierRegistry(lifecycle.connect, tenant_id=self.tenant,
                                                 application_id=application)

    def _verify(self, conn, envelope, trusts):
        if envelope.issuer_id != self.issuer:
            raise ContractError("Registered worker evidence issuer required")
        if envelope.key_id not in trusts:
            key = document_hash({"tenant": self.tenant, "app": self.application,
                                 "issuer": self.issuer, "key": envelope.key_id})
            conn.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", (key,))
            change = self.registry._latest(conn, self.issuer, envelope.key_id)
            trusts[envelope.key_id] = change.trust if change is not None else None
        verifier = Ed25519EvidenceVerifier(lambda _, key_id: trusts[key_id])
        return verifier.verify(envelope, expected_record=envelope.evidence, now=utc(self.clock()))

    def _signed_measurement(self, plan, obligation, passed, observation, signer):
        if ((plan.tenant_id, plan.application_id) != (self.tenant, self.application)
                or obligation not in plan.obligations or obligation.verifier_version != self.verifier
                or type(observation) is not dict or _BINDING in observation or type(passed) is not bool):
            raise ContractError("Worker measurement must match a frozen plan obligation")
        text = observation_text(bounded(observation, limit=60000) | {
            _BINDING: _binding(plan, obligation.obligation_id),
        })
        observed = utc(self.clock()) - timedelta(milliseconds=1)
        record = EvidenceRecord(
            f"ev-{uuid4().hex[:16]}", obligation.obligation_id, obligation.scope, plan.revisions,
            self.verifier, observed, observed + _LIFETIME,
            VerificationResult.PASS if passed else VerificationResult.FAIL, "observation",
            sha256(text.encode()).hexdigest(),
        )
        return signer.sign(record, issued_at=observed), text

    def record(self, plan, obligation, passed, observation, signer):
        self.record_many(plan, ((obligation, passed, observation),), signer)

    def record_many(self, plan, measurements, signer):
        """Commit the individually signed observations from one probe together."""
        signed = tuple(self._signed_measurement(plan, obligation, passed, observation, signer)
                       for obligation, passed, observation in measurements)
        if not signed or len({envelope.evidence.obligation_id for envelope, _ in signed}) != len(signed):
            raise ContractError("One worker measurement per obligation required")
        with self.lifecycle.transaction() as conn:
            conn.execute("SET LOCAL statement_timeout='2500ms'")
            trusts = {}
            for envelope, _ in signed:
                self._verify(conn, envelope, trusts)
            for envelope, text in signed:
                record = envelope.evidence
                self.artifacts._insert_attested(conn, envelope, text)
                conn.execute("""INSERT INTO sova_control.plan_worker_evidence
                    (tenant_id,application_id,plan_id,plan_digest,obligation_id,evidence_id,observed_at)
                    VALUES(%s,%s,%s,%s,%s,%s,%s)""", (
                    self.tenant, self.application, plan.plan_id, plan.fingerprint, record.obligation_id,
                    record.evidence_id, record.observed_at,
                ))

    def _observed(self, conn, plan, fingerprint, obligation, rows, trusts, *, expected_probe=None):
        key = obligation.obligation_id
        if not rows:
            return None, "no_plan_measurement"
        seen, evidence_id, issuer, key_id, envelope_hash, document, artifact_key, text = rows[0]
        if len(rows) > 1 and rows[1][0] == seen:
            return None, "ambiguous_measurement"
        try:
            envelope = decode_envelope(document)
            record = envelope.evidence
            if (record.scope != obligation.scope or record.revisions != plan.revisions
                    or record.verifier_version != obligation.verifier_version or record.obligation_id != key
                    or record.observed_at != seen or record.evidence_id != evidence_id
                    or (envelope.issuer_id, envelope.key_id, envelope.fingerprint) != (issuer, key_id, envelope_hash)
                    or artifact_key != key or type(text) is not str
                    or sha256(text.encode()).hexdigest() != record.artifact_digest):
                raise ContractError("Stored worker observation does not match the plan")
            artifact = json_document(text, 65536)
            if artifact.get(_BINDING) != {"plan_id": plan.plan_id, "plan_digest": fingerprint, "obligation_id": key}:
                raise ContractError("Signed observation must identify the exact plan")
            if (expected_probe is not None and record.result == VerificationResult.PASS
                    and any(artifact.get(field) != value for field, value in expected_probe.items())):
                raise ContractError("The runtime observation differs from the compiled platform binding")
            self._verify(conn, envelope, trusts)
        except (ContractError, KeyError, TypeError, ValueError, AttributeError):
            return None, "measurement_not_current_or_verifiable"
        return record, None

    def _rows(self, conn, plan_id, fingerprint, ids):
        grouped = {key: [] for key in ids}
        rows = conn.execute("""SELECT requested.id, item.observed_at, item.evidence_id,
                       e.issuer_id, e.key_id, e.digest, e.document, o.obligation_id, o.document
                FROM unnest(%s::text[]) AS requested(id)
                CROSS JOIN LATERAL (
                    SELECT b.observed_at, b.evidence_id
                    FROM sova_control.plan_worker_evidence b
                    WHERE b.tenant_id=%s AND b.application_id=%s AND b.plan_id=%s AND b.plan_digest=%s
                    AND b.obligation_id=requested.id
                    ORDER BY b.observed_at DESC, b.evidence_id DESC LIMIT 2
                ) item
                LEFT JOIN sova_control.signed_security_evidence e
                    ON (e.tenant_id,e.application_id,e.evidence_id)=(%s,%s,item.evidence_id)
                LEFT JOIN sova_control.evidence_observations o
                    ON (o.tenant_id,o.application_id,o.artifact_digest)
                     =(e.tenant_id,e.application_id,e.document #>> '{evidence,artifact_digest}')
                ORDER BY requested.id, item.observed_at DESC, item.evidence_id DESC""", (
                list(grouped), self.tenant, self.application, plan_id, fingerprint,
                self.tenant, self.application,
            )).fetchall()
        for key, *row in rows:
            grouped[key].append(row)
        return grouped

    def _indexed_requirements(self, conn, plan):
        compiled = PostgresCompiledPlans(self.lifecycle.connect, tenant_id=self.tenant)
        revision = compiled._load(conn, plan.origin_plan_digest)
        document = json_document(revision.canonical, MAX_PLAN_BYTES)
        if document["service_id"] != self.application:
            raise ContractError("Compiled runtime requirements belong to another application")
        fields = ("environment_id", "profile_digest", "image_id", "image_manifest_digest", "app_side")
        return {entry["id"]: {"probe": VM_READINESS, **{field: entry[field] for field in fields}}
                for entry in document["obligations"] if entry["kind"] == VM_READINESS
                and entry["id"].startswith(VM_INDEXED_READINESS)}

    def read(self, plan_id):
        with self.lifecycle.transaction() as conn:
            conn.execute("SET LOCAL statement_timeout='2500ms'")
            plan = self.lifecycle._get_plan(conn, self.application, plan_id)
            fingerprint = plan.fingerprint
            obligations = {item.obligation_id: item for item in plan.obligations
                           if item.verifier_version == self.verifier}
            grouped = self._rows(conn, plan_id, fingerprint, obligations)
            indexed = self._indexed_requirements(conn, plan) if any(
                key.startswith(VM_INDEXED_READINESS) for key in obligations) else {}
            trusts = {}
            observed = {key: self._observed(conn, plan, fingerprint, obligation, grouped[key], trusts,
                                             expected_probe=indexed[key] if key.startswith(VM_INDEXED_READINESS) else None)
                        for key, obligation in obligations.items()}
            now = utc(self.clock())
            checks = []
            for key, (record, reason) in observed.items():
                if record is None or now >= record.valid_until:
                    checks.append({"obligation_id": key, "state": "unknown",
                                   "reason": reason or "measurement_not_current_or_verifiable"})
                else:
                    checks.append({"obligation_id": key, "state": str(record.result),
                                   "observed_at": record.observed_at.isoformat(),
                                   "valid_until": record.valid_until.isoformat(),
                                   "evidence_id": record.evidence_id, "artifact_digest": record.artifact_digest})
        return {"plan_id": plan.plan_id, "plan_digest": fingerprint, "evaluated_at": now.isoformat(),
                "checks": checks, "authorizes_execution": False}

    def current_indexed_runtime(self, plan, obligation):
        key = obligation.obligation_id
        if ((plan.tenant_id, plan.application_id) != (self.tenant, self.application)
                or obligation not in plan.obligations or obligation.verifier_version != self.verifier
                or not key.startswith(VM_INDEXED_READINESS) or plan.origin_plan_digest is None):
            return ()
        try:
            with self.lifecycle.transaction() as conn:
                conn.execute("SET LOCAL statement_timeout='2500ms'")
                expected = self._indexed_requirements(conn, plan)[key]
                if expected["environment_id"] != obligation.scope.environment_id:
                    return ()
                fingerprint = plan.fingerprint
                rows = self._rows(conn, plan.plan_id, fingerprint, (key,))
                record, _ = self._observed(conn, plan, fingerprint, obligation, rows[key], {}, expected_probe=expected)
        except (ContractError, PostgresError, TypeError, KeyError, ValueError):
            return ()
        return (record,) if record is not None else ()
