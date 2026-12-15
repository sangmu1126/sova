"""Summarize the independent proofs recorded with an authority transition."""

from datetime import datetime
from hashlib import sha256

from sova.domain.contracts import ContractError, canonical_json, digest, identifier, utc
from sova.domain.evidence import Gate
from sova.domain.handoff_authority import HandoffState, record_from_document


_PHASES = {
    Gate.PREFLIGHT: (HandoffState.TARGET_ACTIVATION_INTENT, "before_activation"),
    Gate.POSTFLIGHT: (HandoffState.HANDOFF_COMPLETE, "stabilized"),
}


def _summary(row, plan, compiled, compiled_digest):
    revision, event_time, authority, receipt = row
    reference = compiled["inputs"]["program_gate"]
    if (type(receipt) is not dict or set(receipt) != {"schema", "gate", "program_sha256", "contract_sha256", "checked_at", "evidence"}
            or type(receipt["schema"]) is not int or receipt["schema"] != 1
            or type(receipt["gate"]) is not int or receipt["gate"] not in _PHASES
            or receipt["program_sha256"] != reference["program_sha256"]
            or receipt["contract_sha256"] != compiled["inputs"]["contract_digest"]):
        raise ContractError("Gate receipt does not match the compiled plan")
    record = record_from_document(authority)
    checked = utc(datetime.fromisoformat(receipt["checked_at"]))
    state, phase = _PHASES[receipt["gate"]]
    if ((record.tenant_id, record.application_id, record.plan_digest, record.compiled_digest, record.unit_digest, record.revision)
            != (plan.tenant_id, plan.application_id, plan.fingerprint, compiled_digest, compiled["unit"]["unit_digest"], revision)
            or record.state != state or checked > utc(event_time)
            or checked >= utc(datetime.fromisoformat(reference["valid_until"]))):
        raise ContractError("Gate receipt is outside the authority transition")
    evidence = receipt["evidence"]
    if type(evidence) is not list or not 1 <= len(evidence) <= 256:
        raise ContractError("Gate receipt lacks the checked evidence")
    obligations = set()
    for item in evidence:
        if type(item) is not dict or set(item) != {
            "obligation_id", "evidence_id", "artifact_sha256", "envelope_sha256", "trust_revision", "observed_at", "valid_until",
        }:
            raise ContractError("Gate receipt has incomplete evidence references")
        obligation = identifier(item["obligation_id"])
        identifier(item["evidence_id"])
        digest(item["artifact_sha256"])
        digest(item["envelope_sha256"])
        if (obligation in obligations or type(item["trust_revision"]) is not int or item["trust_revision"] < 1
                or not utc(datetime.fromisoformat(item["observed_at"])) <= checked
                       < utc(datetime.fromisoformat(item["valid_until"]))):
            raise ContractError("Gate receipt did not use current evidence")
        obligations.add(obligation)
    fingerprint = sha256(canonical_json({"authority": authority, "recorded_at": utc(event_time).isoformat(),
                                         "program_gate": receipt}, limit=524288).encode()).hexdigest()
    return {"phase": phase, "authority_revision": revision, "verified_at": checked.isoformat(),
            "evidence_count": len(evidence), "receipt_sha256": fingerprint}


def recorded_plan_gates(conn, plan, compiled, compiled_digest):
    if "program_gate" not in compiled["inputs"]:
        return []
    rows = conn.execute("""SELECT revision,recorded_at,document,program_gate_receipt
        FROM sova_control.handoff_authority_events
        WHERE tenant_id=%s AND application_id=%s AND unit_digest=%s AND plan_digest=%s
          AND program_gate_receipt IS NOT NULL ORDER BY revision DESC LIMIT 8""",
        (plan.tenant_id, plan.application_id, compiled["unit"]["unit_digest"], plan.fingerprint)).fetchall()
    try:
        return [_summary(row, plan, compiled, compiled_digest) for row in rows]
    except (ContractError, KeyError, TypeError, ValueError):
        return None
