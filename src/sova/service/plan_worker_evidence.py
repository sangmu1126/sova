"""Preserve and authenticate worker measurements for an exact frozen plan."""

from datetime import datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from sova_security.adapters.documents import document_hash

from sova.adapters.ed25519_evidence import Ed25519EvidenceVerifier
from sova.adapters.evidence_bounds import bounded
from sova.adapters.postgres_evidence_observations import PostgresEvidenceObservations, observation_text
from sova.adapters.postgres_verifier_registry import PostgresVerifierRegistry
from sova.adapters.signed_evidence_codec import decode_envelope
from sova.domain.contracts import ContractError, utc
from sova.domain.evidence import EvidenceRecord, VerificationResult
from sova.domain.json_documents import json_document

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

    def record(self, plan, obligation, passed, observation, signer):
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
        envelope = signer.sign(record, issued_at=observed)
        with self.lifecycle.transaction() as conn:
            conn.execute("SET LOCAL statement_timeout='2500ms'")
            self._verify(conn, envelope, {})
            self.artifacts._insert_attested(conn, envelope, text)
            conn.execute("""INSERT INTO sova_control.plan_worker_evidence
                (tenant_id,application_id,plan_id,plan_digest,obligation_id,evidence_id,observed_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s)""", (
                self.tenant, self.application, plan.plan_id, plan.fingerprint, obligation.obligation_id,
                record.evidence_id, record.observed_at,
            ))

    def _observed(self, conn, plan, fingerprint, obligation, rows, trusts):
        key = obligation.obligation_id
        unavailable = {"obligation_id": key, "state": "unknown"}
        if not rows:
            return unavailable | {"reason": "no_plan_measurement"}
        seen, evidence_id, issuer, key_id, envelope_hash, document, artifact_key, text = rows[0]
        if len(rows) > 1 and rows[1][0] == seen:
            return unavailable | {"reason": "ambiguous_measurement"}
        try:
            envelope = decode_envelope(document)
            record = envelope.evidence
            if (record.scope != obligation.scope or record.revisions != plan.revisions
                    or record.verifier_version != obligation.verifier_version or record.obligation_id != key
                    or record.observed_at != seen or record.evidence_id != evidence_id
                    or (envelope.issuer_id, envelope.key_id, envelope.fingerprint) != (issuer, key_id, envelope_hash)
                    or artifact_key != key or type(text) is not str
                    or sha256(text.encode()).hexdigest() != record.artifact_digest
                    or json_document(text, 65536).get(_BINDING)
                    != {"plan_id": plan.plan_id, "plan_digest": fingerprint, "obligation_id": key}):
                raise ContractError("Stored worker observation does not match the plan")
            self._verify(conn, envelope, trusts)
        except (ContractError, KeyError, TypeError, ValueError, AttributeError):
            return unavailable | {"reason": "measurement_not_current_or_verifiable"}
        return {"obligation_id": key, "state": str(record.result), "observed_at": seen.isoformat(),
                "valid_until": record.valid_until.isoformat(), "evidence_id": evidence_id,
                "artifact_digest": record.artifact_digest}

    def read(self, plan_id):
        with self.lifecycle.transaction() as conn:
            conn.execute("SET LOCAL statement_timeout='2500ms'")
            plan = self.lifecycle._get_plan(conn, self.application, plan_id)
            fingerprint = plan.fingerprint
            obligations = {item.obligation_id: item for item in plan.obligations
                           if item.verifier_version == self.verifier}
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
                list(obligations), self.tenant, self.application, plan_id, fingerprint,
                self.tenant, self.application,
            )).fetchall()
            grouped = {key: [] for key in obligations}
            for key, *row in rows:
                grouped[key].append(row)
            trusts = {}
            checks = [self._observed(conn, plan, fingerprint, obligation, grouped[key], trusts)
                      for key, obligation in obligations.items()]
            now = utc(self.clock())
            for check in checks:
                if check["state"] != "unknown" and datetime.fromisoformat(check["valid_until"]) <= now:
                    key = check["obligation_id"]
                    check.clear()
                    check.update(obligation_id=key, state="unknown", reason="measurement_not_current_or_verifiable")
        return {"plan_id": plan.plan_id, "plan_digest": fingerprint, "evaluated_at": now.isoformat(),
                "checks": checks, "authorizes_execution": False}
