"""Produce verifier input from observed application results and the effect ledger."""

from datetime import datetime
from hashlib import sha256
import json
from math import ceil
import re

from sova.adapters.postgres_effects import read_handoff_source_fence
from sova.domain.contracts import ContractError, EffectRecord, EffectStatus, digest, utc
from sova.domain.evidence import VerificationResult
from sova.domain.handoff_authority import HandoffState, record_from_document
from sova.domain.migration_program import (
    CLIENT_COMPLETION_METHOD,
    FENCED_INTAKE_COMPLETION_METHOD,
    MigrationProgramReference,
    _within_client_completion_budget,
    public_first_upload_overage,
    write_admission_pause_bound_ms,
)
from sova.domain.plans import LifecyclePlan
from sova.domain.service_contracts import MAX_CLIENT_WORKLOAD_REQUESTS, first_upload_deadline, registered_offer_schedule
from sova.qualification.requests import measured_receipt, reconcile

_MAX_FENCED_ROWS = 10000
_MAX_SNAPSHOT_CHARS = 65536
_SNAPSHOT = re.compile(r"[0-9]{1,20}:[0-9]{1,20}:(?:[0-9]{1,20}(?:,[0-9]{1,20})*)?")


def read_fenced_intake_witness(connect, *, reference, plan):
    """Read committed intake while the same database still shows writes fenced."""
    if not isinstance(reference, MigrationProgramReference) or not isinstance(plan, LifecyclePlan):
        raise ContractError("A registered handoff plan is required for fenced intake evidence")
    with connect() as conn:
        if not conn.pgconn.ssl_in_use:
            raise ContractError("Fenced intake observation requires the registered TLS control database")
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        conn.execute("SET LOCAL statement_timeout='2500ms'")
        conn.execute("SELECT set_config('sova.tenant_id',%s,true)", (plan.tenant_id,))
        return read_fenced_intake_snapshot(conn, reference=reference, plan=plan)


def read_fenced_intake_snapshot(conn, *, reference, plan):
    """Read witnesses inside an already verified, tenant-scoped snapshot."""
    scope = plan.tenant_id, reference.run_id
    # Scope admission already rejects privileged logins, memberships and intake schema ownership.
    admitted = conn.execute("""SELECT tenant_id,run_id FROM sova_order_intake.admitted_scope(false)
        WHERE current_user=session_user AND has_schema_privilege(current_user,'sova_control','USAGE')""").fetchall()
    if admitted != [scope]:
        raise ContractError("An independent read-only intake role for this run is required")
    grants = conn.execute("""SELECT NOT has_schema_privilege(current_user,'sova_order_intake','CREATE')
            AND NOT has_schema_privilege(current_user,'sova_control','CREATE')
            AND NOT EXISTS (
                SELECT 1 FROM (VALUES
                    ('sova_order_intake.orders'::regclass),
                    ('sova_order_intake.run_roles'::regclass),
                    ('sova_control.handoff_authority'::regclass),
                    ('sova_control.effects'::regclass),
                    ('sova_control.effect_events'::regclass)
                ) AS protected(relation)
                JOIN pg_class AS relation ON relation.oid=protected.relation
                WHERE relation.relowner=(SELECT oid FROM pg_roles WHERE rolname=current_user)
                    OR has_any_column_privilege(current_user,relation.oid,'INSERT,UPDATE')
                    OR has_table_privilege(current_user,relation.oid,'DELETE,TRUNCATE,TRIGGER')
            )""").fetchone()
    if grants != (True,):
        raise ContractError("An independent read-only intake role for this run is required")
    authority = conn.execute("""SELECT document,statement_timestamp(),pg_current_snapshot()::text
        FROM sova_control.handoff_authority
        WHERE tenant_id=%s AND application_id=%s AND plan_digest=%s LIMIT 2""",
        (plan.tenant_id, plan.application_id, plan.fingerprint)).fetchall()
    if len(authority) != 1:
        raise ContractError("The intake witness needs one current handoff")
    document, observed_at, snapshot = authority[0]
    record = record_from_document(document)
    if ((record.tenant_id, record.application_id, record.plan_digest) != (plan.tenant_id, plan.application_id, plan.fingerprint)
            or record.state not in {HandoffState.SOURCE_FENCED, HandoffState.FINAL_STATE_VERIFIED}
            or not record.fence_verified or record.activation_possible):
        raise ContractError("Intake must be observed after source fencing and before destination activation")
    fenced_at = read_handoff_source_fence(conn, plan)
    if not fenced_at < observed_at:
        raise ContractError("The source fence must precede the intake snapshot")
    return {"reference": reference.document, "tenant_id": plan.tenant_id, "plan_sha256": plan.fingerprint,
            "fenced_at": fenced_at.isoformat(), "observed_at": observed_at.isoformat(),
            "postgres_snapshot": snapshot,
            "admissions": read_fenced_admissions(conn, scope, fenced_at, observed_at, snapshot=snapshot)}


def read_fenced_admissions(conn, scope, fenced_at, observed_at, *, snapshot=None):
    bounds = (*scope, fenced_at, observed_at)
    # Legacy witnesses used the full timestamp range. Continue to verify them exactly.
    if snapshot is None:
        rows = conn.execute("""SELECT acceptance_id,customer,idempotency_key,amount,accepted_at
            FROM sova_order_intake.orders WHERE tenant_id=%s AND run_id=%s AND accepted_at >= %s AND accepted_at < %s
            ORDER BY accepted_at,acceptance_id LIMIT %s""", (*bounds, _MAX_FENCED_ROWS + 1)).fetchall()
    else:
        if type(snapshot) is not str or len(snapshot) > _MAX_SNAPSHOT_CHARS or _SNAPSHOT.fullmatch(snapshot) is None:
            raise ContractError("A bounded PostgreSQL admission snapshot is required")
        retained = conn.execute("""SELECT acceptance_id,customer,idempotency_key,amount,accepted_at,admission_xid IS NOT NULL
            FROM sova_order_intake.orders WHERE tenant_id=%s AND run_id=%s AND accepted_at >= %s AND accepted_at < %s
              AND (admission_xid IS NULL OR pg_visible_in_snapshot(admission_xid,%s::pg_snapshot))
            ORDER BY accepted_at,acceptance_id LIMIT %s""", (*bounds, snapshot, _MAX_FENCED_ROWS + 1)).fetchall()
        if not all(row[-1] for row in retained):
            raise ContractError("Fenced admissions lack their recorded transaction identity")
        rows = [row[:-1] for row in retained]
    if len(rows) > _MAX_FENCED_ROWS:
        raise ContractError("The fenced intake evidence exceeds the registered sample limit")
    return [{"acceptance_id": key.hex, "customer": customer, "idempotency_key": identity,
             "amount": format(amount, "f"), "accepted_at": at.isoformat()}
            for key, customer, identity, amount, at in rows]


def _confirmed_fenced_intake(witness, reference, plan, admission_window, admitted):
    if witness is None:
        return 0
    if (witness["reference"] != reference.document or witness["tenant_id"] != plan.tenant_id
            or witness["plan_sha256"] != plan.fingerprint or len(witness["admissions"]) > _MAX_FENCED_ROWS):
        raise ContractError("Fenced intake observation belongs to another plan or run")
    fenced, observed = (utc(datetime.fromisoformat(witness[field])) for field in ("fenced_at", "observed_at"))
    if not admission_window[0] <= fenced < observed <= admission_window[1]:
        raise ContractError("Intake observation is outside the confirmed write pause")
    identities = set()
    matched = 0
    for row in witness["admissions"]:
        accepted = utc(datetime.fromisoformat(row["accepted_at"]))
        key = row["acceptance_id"]
        if key in identities or not fenced <= accepted < observed:
            raise ContractError("Fenced intake observation has duplicate IDs or inconsistent timing")
        identities.add(key)
        if admitted.get(key) == (row["customer"], row["idempotency_key"], row["amount"]):
            matched += 1
    return matched


def _first_upload_timing(journal, first, outcomes, scheduled, budget, *, unit_ns=1_000_000):
    if journal["scope"]["version"] != 2:
        return None
    offers, uploads = journal.get("offers"), journal.get("uploads")
    if (type(offers) is not list or len(offers) > scheduled
            or type(uploads) is not list or len(uploads) > len(journal["attempts"])):
        raise ContractError("Invalid offer and transmission journal bounds")
    offered = {row["request_id"]: row for row in offers}
    sent = {row["attempt_id"]: row["sent_ns"] for row in uploads}
    # A later retry's transport activity cannot complete the first-send proof.
    if (len(offered) != len(offers) or len(sent) != len(uploads)
            or set(offered) - {row["request_id"] for row in journal["requests"]}
            or set(sent) - {row["attempt_id"] for row in journal["attempts"] if row["kind"] == "submit"}):
        raise ContractError("Duplicate or unrelated transmission observations")
    if len(offered) != scheduled or len(first) != scheduled:
        return None
    longest = late = 0
    budget_ns = budget * unit_ns
    for request in journal["requests"]:
        identity = request["request_id"]
        offer, attempt = offered[identity], first.get(identity)
        if attempt is None:
            return None
        key = attempt["attempt_id"]
        if key not in sent or key not in outcomes:
            return None
        times = offer["offered_ns"], attempt["started_ns"], sent[key], outcomes[key]["ended_ns"]
        if ((offer["clock_id"], attempt["clock_id"]) != (request["clock_id"], request["clock_id"])
                or any(type(value) is not int or not 0 <= value < 2**63 for value in times)
                or not times[0] <= times[1] <= times[2] <= times[3]):
            raise ContractError("Initial transmission must match its offered slot and monotonic clock")
        elapsed = times[2] - times[0]
        longest = max(longest, elapsed)
        late += elapsed > budget_ns
    return (longest + unit_ns - 1) // unit_ns, late


def matches_offer_schedule(offers, scheduled, *, interval_us, clients):
    """Check the fixed-rate order client's numbered slots and journal partitions."""
    if len(offers) != scheduled:
        return False
    slots, clocks = set(), {}
    origin = None
    interval_ns = interval_us * 1000
    for offer in offers:
        request_id = offer["request_id"]
        match = re.fullmatch(r"cutover-([0-9]{3,4})", request_id)
        if match is None:
            return False
        slot = int(match[1])
        if slot >= scheduled or slot in slots or request_id != f"cutover-{slot:03d}":
            return False
        slots.add(slot)
        clock = offer["clock_id"]
        if clocks.setdefault(slot % clients, clock) != clock:
            return False
        start = offer["offered_ns"] - slot * interval_ns
        if origin is None:
            origin = start
        if start < 0 or start != origin:
            return False
    return len(set(clocks.values())) == clients


def build_completion_report(*, reference, plan, workload_profile_digest, scheduled,
                            journal, database_readback, authority_effects, admission_window, availability,
                            fenced_intake=None, write_timeline=None):
    """Join a closed offered workload and independent DB snapshot to real cutover.

    The caller reads the three effects and both timing bounds from the scoped
    ledger. A registered verifier authenticates those inputs and signs the
    artifact separately. The private report is kept outside the public API.
    """
    if (not isinstance(reference, MigrationProgramReference) or not isinstance(plan, LifecyclePlan)
            or type(scheduled) is not int
            or not 1 <= scheduled <= MAX_CLIENT_WORKLOAD_REQUESTS):
        raise ContractError("A registered bounded migration workload is required")
    digest(workload_profile_digest)
    profile = availability.get("client_workload_profile")
    if profile is not None and workload_profile_digest != profile["sha256"]:
        raise ContractError("The client workload differs from the registered profile")
    scope = journal["scope"]
    if (scope["tenant_id"], scope["run_id"], scope["profile_digest"]) != (
            plan.tenant_id, reference.run_id, workload_profile_digest):
        raise ContractError("The client journal belongs to another run or workload profile")

    if (type(authority_effects) is not tuple or len(authority_effects) != 3
            or any(not isinstance(effect, EffectRecord) or effect.status != EffectStatus.APPLIED
                   for effect in authority_effects)):
        raise ContractError("Three confirmed handoff observations are required")
    pause, activate, cutover = authority_effects
    expected = [(step.action, step.step_id, step.scope) for step in plan.steps
                if step.action in ("pause_admission", "activate_target", "commit_route")]
    if (len(expected) != 3 or cutover.command.step_id != reference.cutover_operation_id
            or [(effect.command.action, effect.command.step_id, effect.command.scope)
                for effect in authority_effects] != expected
            or any((effect.command.operation_id, effect.command.plan_digest) != (plan.plan_id, plan.fingerprint)
                   for effect in authority_effects)):
        raise ContractError("The handoff observations do not match the referenced cutover")
    stopped_at, opened_at, routed_at = (effect.observation.observed_at for effect in authority_effects)
    if not stopped_at <= opened_at <= routed_at:
        raise ContractError("Handoff observations are out of order")
    pause_ms = write_admission_pause_bound_ms(admission_window)

    if (len(journal["requests"]) > scheduled or len(journal["attempts"]) > scheduled * 20
            or len(journal["outcomes"]) > scheduled * 20 or len(database_readback["orders"]) > scheduled * 2):
        raise ContractError("Client and database observations exceed the registered workload")
    measured = reconcile(journal, database_readback)
    outcomes = {entry["attempt_id"]: entry for entry in journal["outcomes"]}
    first = {}
    for attempt in journal["attempts"]:
        if attempt["kind"] == "submit":
            first.setdefault(attempt["request_id"], attempt)
    first_accepted = 0
    admitted = {}
    confirmed_requests = {row["request_id"] for row in measured["requests"] if row["resolution"] == "CONFIRMED"}
    for request in journal["requests"]:
        attempt = first.get(request["request_id"])
        outcome = outcomes.get(attempt["attempt_id"]) if attempt else None
        if outcome is None or outcome["error"] is not None:
            continue
        receipt = measured_receipt(outcome["receipt"], request, kind="submit", status=outcome["status"])
        if receipt is None:
            continue
        first_accepted += 1
        if outcome["status"] == 202 and request["request_id"] in confirmed_requests:
            admitted[receipt[0]] = (request["customer"], request["idempotency_key"], request["amount"])
    confirmed = measured["counts"]["confirmed_requests"]
    deadline = first_upload_deadline(profile)
    offer_schedule = registered_offer_schedule(profile)
    upload_timing = None
    if deadline is not None:
        unit, upload_budget = deadline
        upload_field = f"maximum_first_upload_delay_{unit}"
        upload_timing = _first_upload_timing(journal, first, outcomes, scheduled, upload_budget,
                                             unit_ns=1_000_000 if unit == "ms" else 1000)
    verified_offer_slots = None
    if offer_schedule is not None:
        interval_us, clients = offer_schedule
        if upload_timing is not None and matches_offer_schedule(journal["offers"], scheduled,
                                                               interval_us=interval_us, clients=clients):
            verified_offer_slots = scheduled
        else:
            upload_timing = None
    completion_times = {row["request_id"]: row["total_completion_ms"] for row in measured["requests"]}
    entirely_measured = len(completion_times) == scheduled and all(value is not None for value in completion_times.values())
    if upload_timing is not None and entirely_measured:
        recorded_at = {row["request_id"]: row["created_ns"] for row in journal["requests"]}
        for offer in journal["offers"]:
            identity = offer["request_id"]
            # The registered slot is the customer's start time, even if the
            # scheduler did not persist the intent until after the slot.
            completion_times[identity] += (recorded_at[identity] - offer["offered_ns"]) / 1_000_000
    upload_delay, late_uploads = upload_timing if upload_timing is not None else (None, 0)
    # Raw journal and SELECT stay with the independent verifier. The artifact
    # carries a digest of these exact records and aggregate counters only.
    report = {
        "version": 2, "reference": reference.document, "plan_sha256": plan.fingerprint,
        "scheduler_expected_requests": scheduled, "journal": journal, "database_readback": database_readback,
        "handoff": [{"command_sha256": effect.command.fingerprint, "observed_at": effect.observation.observed_at.isoformat()}
                    for effect in authority_effects],
        "admission_window": {"pause_dispatched_at": admission_window[0].isoformat(),
                             "route_confirmed_at": admission_window[1].isoformat()},
    }
    minimum = availability.get("min_fenced_intake_receipts")
    if minimum is not None:
        report["version"] = 3
        report["fenced_intake"] = fenced_intake
        fenced_confirmed = _confirmed_fenced_intake(fenced_intake, reference, plan, admission_window, admitted)
    if profile is not None:
        report["required_workload_profile"] = profile
        if deadline is not None:
            report[upload_field] = upload_delay
        if offer_schedule is not None:
            report["verified_offer_slots"] = verified_offer_slots
    if write_timeline is not None:
        report["write_timeline"] = write_timeline
    private_report = json.dumps(report, separators=(",", ":"), sort_keys=True, ensure_ascii=True, allow_nan=False).encode()
    evidence = {
        "method": CLIENT_COMPLETION_METHOD,
        "report_sha256": sha256(private_report).hexdigest(),
        "latency_budget_ref": availability["latency_budget_ref"],
        "scheduled": scheduled, "first_attempt_accepted": first_accepted,
        "client_confirmed": confirmed, "database_reconciled": confirmed,
        "maximum_completion_ms": ceil(max(completion_times.values())) if entirely_measured else None,
        "write_admission_pause_ms": pause_ms,
    }
    if profile is not None:
        evidence["workload_profile_sha256"] = workload_profile_digest
        if deadline is not None:
            evidence[upload_field] = upload_delay
        if verified_offer_slots is not None:
            evidence["verified_offer_slots"] = verified_offer_slots
    digest_only = {"report_sha256": evidence["report_sha256"]}
    # A complete destination read can prove an integrity violation even when
    # that violation prevents matching the receipt to its completion or fence.
    if database_readback["complete"] and measured["data_integrity"] == "VIOLATION":
        return digest_only, VerificationResult.FAIL, private_report
    if minimum is not None:
        if fenced_intake is None or fenced_confirmed < minimum:
            return digest_only, VerificationResult.UNKNOWN, private_report
        evidence["method"] = FENCED_INTAKE_COMPLETION_METHOD
        evidence["fenced_intake"] = {"confirmed": fenced_confirmed, "fenced_at": fenced_intake["fenced_at"],
                                      "observed_at": fenced_intake["observed_at"]}
    if not database_readback["complete"] or not entirely_measured or (deadline is not None and upload_delay is None):
        return digest_only, VerificationResult.UNKNOWN, private_report
    passed = measured["data_integrity"] == "SATISFIED" and _within_client_completion_budget(evidence, availability)
    if not passed:
        failure = digest_only
        if (measured["data_integrity"] == "SATISFIED" and deadline is not None and upload_delay > upload_budget
                and _within_client_completion_budget(evidence | {upload_field: upload_budget}, availability)):
            timing_failure = failure | {"first_upload_overage": {"workload_profile_sha256": workload_profile_digest,
                "completed_requests": confirmed, "late_requests": late_uploads, f"maximum_delay_{unit}": upload_delay}}
            if verified_offer_slots is not None:
                timing_failure["first_upload_overage"]["verified_offer_slots"] = verified_offer_slots
            if public_first_upload_overage(timing_failure, availability) is not None:
                failure = timing_failure
        return failure, VerificationResult.FAIL, private_report
    return evidence, VerificationResult.PASS, private_report
