"""Read the six themes from the scoped program and currently trusted signatures."""

from contextlib import nullcontext
from datetime import datetime, timedelta
from hashlib import sha256

from psycopg import Error as PostgresError
from psycopg.types.json import Jsonb

from sova.adapters.ed25519_evidence import Ed25519EvidenceVerifier
from sova.adapters.harbor_evidence_registry import current_harbor_runtime_candidate
from sova.adapters.postgres_ai_dispatch import read_program_ai_dispatch
from sova.adapters.postgres_compiled_plans import PostgresCompiledPlans
from sova.adapters.postgres_evidence_observations import PostgresEvidenceObservations, evidence_channel_key, lock_app_evidence, observation_text
from sova.adapters.postgres_effects import read_confirmed_handoff_steps, read_handoff_admission_window, read_handoff_source_fence
from sova.adapters.postgres_governance import PostgresSecurityHolds
from sova.adapters.postgres_migration_programs import PostgresMigrationProgramRepository
from sova.adapters.postgres_operations import PostgresOperationRepository
from sova.adapters.postgres_registrations import lock_service_contract
from sova.adapters.postgres_verifier_registry import PostgresVerifierRegistry
from sova.domain.contracts import ContractError, canonical_json, digest, identifier, utc
from sova.domain.evidence import Gate, VerificationResult
from sova.domain.handoff_authority import HandoffState, record_from_document
from sova.domain.json_documents import json_document
from sova.domain.migration_phases import MigrationPhase
from sova.domain.plan_compiler import MAX_PLAN_BYTES
from sova.domain import (
    ai_dispatch_evidence, ai_quality_evidence, audit_continuity, azure_blob_parity, azure_vault_parity, harbor_runtime_evidence, post_change_slo,
    priced_comparison, retained_restore, telemetry_window,
)
from sova.domain.migration_program import (
    AREA_TITLES, CLIENT_COMPLETION_VERIFIER, MigrationArea, check_program_run, matches_program_observation, program_run_digest,
    public_first_upload_overage, reported_ai_dispatch, require_program_policy_channels, require_program_policy_observation, require_program_publication_summary,
    six_area_catalog, write_admission_pause_bound_ms,
)
from sova.domain.service_contracts import first_upload_deadline
from sova.ports.plans import RecordNotFound
from sova.adapters.postgres_governance_evidence import security_hold_snapshot
from sova_security.adapters.documents import document_hash
from sova_security.adapters.signed_evidence_codec import decode_envelope


_CHANNEL_EVIDENCE_SQL = """SELECT c.id, e.evidence_id, e.key_id, e.digest, e.document, e.observed, e.sort_key,
       a.obligation_id, a.document
FROM jsonb_to_recordset(%(refs)s::jsonb) AS c(id text, issuer text, channel text)
CROSS JOIN LATERAL (
    SELECT evidence_id,key_id,digest,document,
           document #>> '{evidence,observed_at}' AS observed,
           program_observed_key AS sort_key
    FROM sova_control.signed_security_evidence
    WHERE program_channel_key=c.channel COLLATE "C"
      AND tenant_id=%(tenant)s AND application_id=%(app)s AND issuer_id=c.issuer
    ORDER BY sort_key DESC LIMIT 2
) e LEFT JOIN sova_control.evidence_observations a
     ON a.tenant_id=%(tenant)s AND a.application_id=%(app)s
    AND a.artifact_digest=(e.document #>> '{evidence,artifact_digest}')
ORDER BY c.id, e.sort_key DESC"""


def check_program_observation_registration(spec):
    if type(spec) is not dict or set(spec) - {"run"} != {"program_sha256", "contract_sha256", "issuers"}:
        raise ContractError("Exact operator-pinned program observation required")
    digest(spec["program_sha256"])
    digest(spec["contract_sha256"])
    if "run" in spec:
        check_program_run(spec["run"])
    issuers = spec["issuers"]
    if type(issuers) is not dict or not 1 <= len(issuers) <= 64:
        raise ContractError("Bounded program verifier channels required")
    return {identifier(verifier): identifier(issuer) for verifier, issuer in issuers.items()}


def unavailable():
    return {"status": "unavailable", "catalog": six_area_catalog(), "report": None}


def _channels(program, issuers):
    return {
        ob.obligation_id: (ob.scope, issuers[ob.verifier_version])
        for item in program.requirements
        if (ob := item.obligation).verifier_version in issuers
    }


def _channel_ref(obligation_id, scope, issuer):
    return {"id": obligation_id, "issuer": issuer, "channel": evidence_channel_key(obligation_id, scope, issuer)}


def _bound_artifact(record, obligation_id, artifact, spec, program, contract, *, captured_after=None):
    if obligation_id != record.obligation_id or type(artifact) is not str:
        return None
    if sha256(artifact.encode()).hexdigest() != record.artifact_digest:
        return None
    document = json_document(artifact, 65536)
    availability = contract["availability"]
    require_receipts = (record.verifier_version == CLIENT_COMPLETION_VERIFIER
                        and record.result == VerificationResult.PASS)
    if not matches_program_observation(document, spec["program_sha256"], spec["contract_sha256"],
                                       obligation_id, require_client_receipts=require_receipts,
                                       availability=availability, run=spec.get("run")):
        return None
    try:
        require_program_policy_observation(record, program, contract, document["observation"], captured_after=captured_after)
    except ContractError:
        return None
    return document


def _public_client_completion(artifact, availability):
    observed = artifact["observation"]
    first_upload = {}
    if deadline := first_upload_deadline(availability.get("client_workload_profile")):
        unit, budget = deadline
        measured = observed[f"maximum_first_upload_delay_{unit}"]
        first_upload["first_upload"] = {"maximum_delay_ms": measured if unit == "ms" else measured / 1000,
                                        "budget_ms": budget if unit == "ms" else budget / 1000}
    return {
        "requests": observed["client_confirmed"],
        "maximum_completion_ms": observed["maximum_completion_ms"],
        "completion_budget_ms": availability["max_client_completion_wait_ms"],
        "write_admission_pause_ms": observed["write_admission_pause_ms"],
        "write_pause_budget_ms": availability["max_write_admission_pause_ms"],
        **({"fenced_intake": observed["fenced_intake"]} if "fenced_intake" in observed else {}),
        **({"workload_profile_sha256": observed["workload_profile_sha256"]} if "workload_profile_sha256" in observed else {}),
        **first_upload,
    }


def _completion_matches_window(conn, plan, completions):
    window = read_handoff_admission_window(conn, plan)
    bound = write_admission_pause_bound_ms(window)
    for completion in completions:
        if completion.get("write_admission_pause_ms") != bound:
            continue
        witness = completion.get("fenced_intake")
        if witness is None:
            return True
        fence, captured = (utc(datetime.fromisoformat(witness[key])) for key in ("fenced_at", "observed_at"))
        if read_handoff_source_fence(conn, plan) == fence and window[0] <= fence < captured <= window[1]:
            return True
    return False


def publish_program_observation(lifecycle, registrations, application, spec, envelope, artifact, actor):
    issuers = check_program_observation_registration(spec)
    record = envelope.evidence
    if (record.scope.tenant_id, record.scope.application_id) != (lifecycle.tenant_id, application):
        raise ContractError("Signed program observation crosses the registered application")
    text = observation_text(artifact)
    programs = PostgresMigrationProgramRepository(lifecycle)
    observations = PostgresEvidenceObservations(lifecycle.connect, tenant_id=lifecycle.tenant_id)
    registry = PostgresVerifierRegistry(lifecycle.connect, tenant_id=lifecycle.tenant_id, application_id=application)
    trust_lock = document_hash({"tenant": lifecycle.tenant_id, "app": application,
                                "issuer": envelope.issuer_id, "key": envelope.key_id})
    with lifecycle.transaction() as conn:
        conn.execute("SET LOCAL statement_timeout='2500ms'")
        released_at = (security_hold_snapshot(conn, lifecycle, application)[1]
                       if record.obligation_id in (
                           ai_quality_evidence.OBLIGATION, harbor_runtime_evidence.OBLIGATION,
                           priced_comparison.OBLIGATION, audit_continuity.OBLIGATION,
                       )
                       else None)
        lock_service_contract(conn, lifecycle.tenant_id, application, shared=True)
        lock_app_evidence(conn, lifecycle.tenant_id, application, shared=False)
        conn.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", (trust_lock,))
        current = registrations._current(conn, "service_contract", application)
        if current is None or current.digest != spec["contract_sha256"]:
            raise ContractError("The registered service contract no longer matches")
        program = programs._get_program(conn, application, spec["program_sha256"])
        if not _registered_program_matches(program, spec):
            raise ContractError("Registration differs from the compiled migration run or verifier channels")
        item = next((r.obligation for r in program.requirements if r.obligation.obligation_id == record.obligation_id), None)
        now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        if (item is None or record.scope != item.scope or record.verifier_version != item.verifier_version
                or issuers.get(item.verifier_version) != envelope.issuer_id or record.revisions != program.revisions
                or not program.issued_at <= record.observed_at <= now < min(program.valid_until, record.valid_until)):
            raise ContractError("Observation is outside the registered program channel")
        contract = current.document["spec"]
        require_program_policy_channels(program, contract)
        persisted = _bound_artifact(record, item.obligation_id, text, spec, program, contract, captured_after=released_at)
        if persisted is None:
            raise ContractError("The signed artifact does not match the registered program")
        require_program_publication_summary(record, contract, persisted["observation"])
        expected_dispatch = reported_ai_dispatch(record, contract["operations"], persisted["observation"])
        if expected_dispatch is not None and read_program_ai_dispatch(
            conn, program, contract["operations"][ai_dispatch_evidence.POLICY_FIELD],
        ) != expected_dispatch:
            raise ContractError("The signed AI summary differs from the same run's recorded provider attempts")
        if harbor_runtime_evidence.applies(record, contract["operations"]):
            reviewed_until = current_harbor_runtime_candidate(conn, lifecycle, program,
                                                             contract["operations"][harbor_runtime_evidence.POLICY_FIELD])
            if record.valid_until > reviewed_until:
                raise ContractError("The runtime observation outlives its Harbor review")
        trust = registry._latest(conn, envelope.issuer_id, envelope.key_id)
        if trust is None:
            raise ContractError("Current verifier trust required for this observation")
        Ed25519EvidenceVerifier(lambda *_: trust.trust).verify(envelope, expected_record=record, now=now)
        if observations._insert_attested(conn, envelope, text):
            lifecycle.audit(conn, lifecycle.tenant_id, application, record.evidence_id,
                            "migration_observation_published", actor, 1)
    return {"evidence_id": record.evidence_id, "artifact_sha256": record.artifact_digest,
            "program_sha256": program.fingerprint, "authorizes_execution": False}


def _envelopes(lifecycle, application, channels, spec, program, contract, *, connection=None, captured_after=None):
    if not channels:
        return (), {}, {}, {}, {}
    refs = [_channel_ref(key, scope, issuer) for key, (scope, issuer) in channels.items()]
    ai_dispatch, harbor_until = None, None
    with (lifecycle.transaction() if connection is None else nullcontext(connection)) as conn:
        conn.execute("SET LOCAL statement_timeout='2500ms'")
        rows = conn.execute(
            _CHANNEL_EVIDENCE_SQL,
            {"refs": Jsonb(refs), "tenant": lifecycle.tenant_id, "app": application},
        ).fetchall()
        if (ai_dispatch_evidence.POLICY_FIELD in contract["operations"]
                and any(row[0] in (ai_dispatch_evidence.OBLIGATION, ai_quality_evidence.OBLIGATION) for row in rows)):
            ai_dispatch = read_program_ai_dispatch(conn, program, contract["operations"][ai_dispatch_evidence.POLICY_FIELD])
        if (harbor_runtime_evidence.POLICY_FIELD in contract["operations"]
                and any(row[0] == harbor_runtime_evidence.OBLIGATION for row in rows)):
            try:
                harbor_until = current_harbor_runtime_candidate(conn, lifecycle, program,
                                                               contract["operations"][harbor_runtime_evidence.POLICY_FIELD])
            except ContractError:
                pass
    # UTC is encoded at second or microsecond precision. In the C collation,
    # the UTC suffix sorts before a fractional component of the same second.
    latest, ambiguous = {}, set()
    for obligation_id, evidence_id, key_id, fingerprint, document, observed_at, sort_key, artifact_for, artifact in rows:
        if obligation_id not in latest:
            latest[obligation_id] = (sort_key, observed_at, evidence_id, key_id, fingerprint, document, artifact_for, artifact)
        elif sort_key == latest[obligation_id][0]:
            ambiguous.add(obligation_id)
    result, completions, service_levels, summaries = [], {}, {}, {}
    issues = dict.fromkeys(ambiguous, "ambiguous_latest_evidence")
    availability = contract["availability"]
    for obligation_id, row in latest.items():
        if obligation_id in ambiguous:
            continue
        _, at, evidence_id, key_id, fingerprint, document, artifact_for, artifact = row
        try:
            envelope = decode_envelope(document)
            record = envelope.evidence
            if ((record.scope, envelope.issuer_id) != channels[obligation_id]
                    or (record.obligation_id, record.evidence_id, envelope.key_id, envelope.fingerprint,
                        record.observed_at.isoformat()) != (obligation_id, evidence_id, key_id, fingerprint, at)):
                issues[obligation_id] = "unverified_evidence_binding"
                continue
            document = _bound_artifact(record, artifact_for, artifact, spec, program, contract, captured_after=captured_after)
            if document is None:
                issues[obligation_id] = "unverified_evidence_binding"
                continue
            expected_dispatch = reported_ai_dispatch(record, contract["operations"], document["observation"])
            if expected_dispatch is not None and ai_dispatch != expected_dispatch:
                issues[obligation_id] = "unverified_evidence_binding"
                continue
            if harbor_runtime_evidence.applies(record, contract["operations"]) and (
                    harbor_until is None or record.valid_until > harbor_until):
                issues[obligation_id] = "harbor_candidate_unverified"
                continue
            result.append(envelope)
            if record.verifier_version == CLIENT_COMPLETION_VERIFIER and record.result == VerificationResult.PASS:
                completions[record.evidence_id] = _public_client_completion(document, availability)
            if record.verifier_version == CLIENT_COMPLETION_VERIFIER and record.result == VerificationResult.FAIL:
                overage = public_first_upload_overage(document["observation"], availability)
                if overage is not None:
                    summaries[record.evidence_id] = {"first_upload_overage": overage}
            if post_change_slo.applies(record, availability):
                service_levels[record.evidence_id] = document["observation"]
            if retained_restore.applies(record, contract["operations"]):
                summaries[record.evidence_id] = {"retained_restore": retained_restore.public_summary(
                    document["observation"], contract["operations"])}
            if telemetry_window.applies(record, availability):
                summaries[record.evidence_id] = {"telemetry_window": telemetry_window.public_summary(
                    document["observation"], availability[telemetry_window.POLICY_FIELD])}
            if azure_blob_parity.applies(record, contract["operations"]):
                summaries[record.evidence_id] = {"azure_blob_parity": {
                    field: document["observation"][field] for field in ("objects_verified", "bytes_verified")
                }}
            if azure_vault_parity.applies(record, contract["operations"]):
                summaries[record.evidence_id] = {"azure_vault_parity": {"verified_secret_versions": 1}}
            if ai_dispatch_evidence.applies(record, contract["operations"]):
                summaries[record.evidence_id] = {"ai_dispatch_evidence": {
                    "verified_requests": document["observation"]["verified_requests"], "delivery_confirmed": False,
                }}
            if ai_quality_evidence.applies(record, contract["operations"], document["observation"]):
                assessment = document["observation"]
                summaries[record.evidence_id] = {"ai_quality_evidence": {
                    "cases": assessment["dispatch"]["verified_requests"], "correct": assessment["correct"],
                    "longest_case_ms": assessment["longest_case_ms"],
                }}
            if harbor_runtime_evidence.applies(record, contract["operations"]):
                summaries[record.evidence_id] = {"harbor_runtime_evidence": {
                    key: document["observation"][key] for key in ("registration_sha256", "image_sha256")
                }}
            if priced_comparison.applies(record, contract["operations"]):
                summaries[record.evidence_id] = {"priced_comparison": {
                    key: document["observation"][key] for key in ("record_sha256", "currency", "period_hours", "horizon_hours")
                }}
            if audit_continuity.applies(record, contract["operations"]):
                summaries[record.evidence_id] = {"audit_continuity": {
                    key: document["observation"][key] for key in ("matched_records", "new_records", "provider_coverage")
                }}
        except (ContractError, KeyError, TypeError, ValueError):
            issues[obligation_id] = "unverified_evidence_binding"
    return result, completions, service_levels, summaries, issues


def _require_handoff_evidence_order(conn, document, plan, program, gate, evidence):
    by_kind = {step["kind"]: step["operation_id"] for step in document["operations"]}
    required = {"migration:single-writer": by_kind["fence_source_writes"],
                "migration:final-data": by_kind["verify_final_state"],
                "migration:sequence-safety": by_kind["verify_final_state"]}
    if gate == Gate.POSTFLIGHT:
        required.update((item.obligation.obligation_id, by_kind["commit_route"])
                        for item in program.requirements if item.obligation.due_gate == Gate.POSTFLIGHT)
    relevant = [(record, required[record.obligation_id]) for record in evidence if record.obligation_id in required]
    if not relevant:
        return
    confirmations = read_confirmed_handoff_steps(conn, plan, {step_id for _, step_id in relevant})
    for record, step_id in relevant:
        confirmation = confirmations.get(step_id)
        if confirmation is None or record.observed_at < confirmation[2]:
            raise ContractError("Program evidence predates its required handoff step")


def _current_handoff_profiles(conn, registrations, document, *, lock=False):
    direction, inputs = document["environments"], document["inputs"]
    source_id, target_id = direction["source"], direction["target"]
    profiles = registrations._current_environment_pair(conn, source_id, target_id, lock=lock)
    return (set(profiles) == {source_id, target_id}
            and profiles[source_id].digest == inputs["source_profile_digest"]
            and profiles[target_id].digest == inputs["target_profile_digest"])


def require_handoff_program_gate(lifecycle, registrations, document, gate, *, worker_issuer, connection=None):
    """Read the exact contract and its signed, independent obligations for this effect."""
    reference = document["inputs"]["program_gate"]
    application = document["service_id"]
    tenant = lifecycle.tenant_id
    spec = {"program_sha256": reference["program_sha256"], "run": reference["run"],
            "contract_sha256": document["inputs"]["contract_digest"]}
    registry = PostgresVerifierRegistry(lifecycle.connect, tenant_id=tenant, application_id=application)
    programs = PostgresMigrationProgramRepository(lifecycle)
    try:
        with (lifecycle.transaction() if connection is None else nullcontext(connection)) as conn:
            conn.execute("SET LOCAL statement_timeout='2500ms'")
            holds, released_at = security_hold_snapshot(conn, lifecycle, application)
            if holds:
                raise ContractError("Active security hold blocks program verification")
            lock_service_contract(conn, tenant, application, shared=True)
            lock_app_evidence(conn, tenant, application, shared=True)
            program = programs._get_program(conn, application, spec["program_sha256"])
            spec["issuers"] = dict(program.verifier_issuers)
            compiled = sha256(canonical_json(document, limit=MAX_PLAN_BYTES).encode()).hexdigest()
            operation = "handoff-" + compiled[:24]
            binding = conn.execute("""SELECT plan_id,compiled_digest FROM sova_control.program_handoff_bindings
                      WHERE tenant_id=%s AND application_id=%s AND program_digest=%s""",
                                   (tenant, application, program.fingerprint)).fetchone()
            if binding != (operation, compiled):
                raise ContractError("This program does not belong to the current compiled handoff")
            current = registrations._current(conn, "service_contract", application)
            direction = document["environments"]
            if (not spec["issuers"] or worker_issuer in spec["issuers"].values()
                    or not _registered_program_matches(program, spec)
                    or (program.source_scope.environment_id, program.target_scope.environment_id)
                        != (direction["source"], direction["target"])
                    or program.valid_until.isoformat() != reference["valid_until"]
                    or current is None or current.digest != spec["contract_sha256"]):
                raise ContractError("Current program, directional service contract and independent verifier channels required")
            if not _current_handoff_profiles(conn, registrations, document, lock=True):
                raise ContractError("Current environment profiles differ from the approved handoff")
            due = {r.obligation.obligation_id for r in program.requirements if r.obligation.due_gate <= gate}
            scoped = {key: item for key, item in _channels(program, spec["issuers"]).items() if key in due}
            contract = current.document["spec"]
            require_program_policy_channels(program, contract)
            availability = contract["availability"]
            envelopes, completions, service_levels, _, _ = _envelopes(lifecycle, application, scoped, spec,
                program, contract, connection=conn, captured_after=released_at)
            if len(envelopes) != len(due):
                raise ContractError("Current independently signed program observations are incomplete")
            keys = {(envelope.issuer_id, envelope.key_id) for envelope in envelopes}
            for issuer, key in sorted(keys):
                token = document_hash({"tenant": tenant, "app": application, "issuer": issuer, "key": key})
                conn.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", (token,))
            trusts = {key: registry._latest(conn, *key) for key in keys}
            if any(trust is None for trust in trusts.values()):
                raise ContractError("Current program verifier trust is missing")
            verifier = Ed25519EvidenceVerifier(lambda issuer, key: trusts[(issuer, key)].trust)
            now = utc(conn.execute("SELECT clock_timestamp()").fetchone()[0])
            evidence = tuple(verifier.verify(item, expected_record=item.evidence, now=now) for item in envelopes
                             if item.evidence.observed_at >= program.issued_at)
            if released_at is not None and (
                any(record.observed_at <= released_at for record in evidence)
                or any(not post_change_slo.captured_after_release(item, released_at) for item in service_levels.values())
            ):
                raise ContractError("Program evidence must be collected after the latest security hold release")
            if gate >= Gate.PREFLIGHT:
                plan = lifecycle._get_plan(conn, application, operation)
                _require_handoff_evidence_order(conn, document, plan, program, gate, evidence)
            if not program.assess(evidence, gate, now=now)["gate_accepted"]:
                raise ContractError("Required program observations have not passed")
            if gate == Gate.POSTFLIGHT:
                if not _completion_matches_window(conn, plan,
                        (completions.get(record.evidence_id, {}) for record in evidence)):
                    raise ContractError("Independent client receipts must match the durable write window")
                if "post_change_slo" in availability:
                    route_step = reference["run"]["cutover_operation_id"]
                    route = read_confirmed_handoff_steps(conn, plan, {route_step}).get(route_step)
                    pause_at, _ = read_handoff_admission_window(conn, plan)
                    if (route is None or not service_levels
                            or any(not post_change_slo.brackets_cutover(item, route[2], pause_at=pause_at)
                                   for item in service_levels.values())):
                        raise ContractError("Service level windows must bracket the confirmed traffic handoff")
            if connection is not None and gate in (Gate.PREFLIGHT, Gate.POSTFLIGHT):
                by_evidence = {item.evidence.evidence_id: item for item in envelopes}
                return {
                    "schema": 1, "gate": int(gate), "checked_at": now.isoformat(),
                    "program_sha256": program.fingerprint, "contract_sha256": current.digest,
                    "evidence": [
                        {"obligation_id": item.obligation_id, "evidence_id": item.evidence_id,
                         "artifact_sha256": item.artifact_digest, "envelope_sha256": by_evidence[item.evidence_id].fingerprint,
                         "trust_revision": trusts[(by_evidence[item.evidence_id].issuer_id,
                                                   by_evidence[item.evidence_id].key_id)].revision,
                         "observed_at": item.observed_at.isoformat(), "valid_until": item.valid_until.isoformat()}
                        for item in sorted(evidence, key=lambda item: item.obligation_id)
                    ],
                }
    except (RecordNotFound, PostgresError):
        raise ContractError("The current program evidence could not be verified") from None


def _handoff_run_receipts(lifecycle, registrations, authority_for, application, program, run, observed_at, report, slo):
    """Use the witnessed current handoff and its actual cutover readback when bound."""
    tenant = lifecycle.tenant_id
    with lifecycle.transaction() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL statement_timeout='2500ms'")
        binding = conn.execute("""SELECT plan_id,plan_digest,compiled_digest FROM sova_control.program_handoff_bindings
                    WHERE tenant_id=%s AND application_id=%s AND program_digest=%s""",
                               (tenant, application, program.fingerprint)).fetchone()
        if binding is None:
            return None
        if authority_for is None:
            return "postcheck_unverified", None, None
        authority = authority_for()
        plan_id, plan_digest, compiled_digest = binding
        revision = PostgresCompiledPlans(lifecycle.connect, tenant_id=tenant)._load(conn, compiled_digest)
        document = json_document(revision.canonical, MAX_PLAN_BYTES)
        operations = {step["kind"]: step for step in document["operations"]}
        if (document["service_id"] != application
                or document["inputs"]["program_gate"]["run"] != run
                or (operations["commit_route"]["operation_id"], operations["stabilize"]["operation_id"])
                    != (run["cutover_operation_id"], run["postcheck_operation_id"])):
            return "cutover_unverified", None, None
        unit = document["unit"]["unit_digest"]
        current = authority._current(conn, application, unit, lock=False)
        if current is None or (current.plan_digest, current.compiled_digest) != (plan_digest, compiled_digest):
            return "cutover_unverified", None, None
        operation = PostgresOperationRepository(lifecycle)._get(conn, application, plan_id)
        if operation.request.plan_digest != plan_digest or operation.request.plan_id != plan_id:
            return "cutover_unverified", None, None
        if operation.state.security_hold or PostgresSecurityHolds(lifecycle.connect, tenant_id=tenant)._active(conn, application):
            return "active_security_hold", None, None
        plan = lifecycle._get_plan(conn, application, plan_id)
        if plan.fingerprint != plan_digest:
            return "cutover_unverified", None, None
        route_step = run["cutover_operation_id"]
        confirmation = read_confirmed_handoff_steps(conn, plan, {route_step}).get(route_step)
        if confirmation is None:
            return "cutover_unverified", None, None
        fingerprint, observation, cutover_at = confirmation
        if not program.issued_at <= cutover_at <= observed_at:
            return "cutover_unverified", None, None
        if (current.state != HandoffState.HANDOFF_COMPLETE or current.owner_environment != current.target_environment
                or current.next_operation != len(document["operations"])):
            return "postcheck_unverified", None, None
        finished = conn.execute("""SELECT recorded_at, document FROM sova_control.handoff_authority_events
            WHERE tenant_id=%s AND application_id=%s AND unit_digest=%s AND plan_digest=%s AND revision=%s
              AND action='effect.effect_confirmed'""", (tenant, application, unit, plan_digest, current.revision)).fetchone()
        if (finished is None or record_from_document(finished[1]) != current
                or not cutover_at <= finished[0] <= observed_at):
            return "postcheck_unverified", None, None
        if any(utc(datetime.fromisoformat(row["proof"]["observed_at"])) < cutover_at
               for area in report["areas"] for row in area["requirements"] if row["due_gate"] == Gate.POSTFLIGHT):
            return "postcheck_unverified", None, None
        if not _completion_matches_window(conn, plan, (
            row.get("proof", {}).get("client_completion", {})
            for area in report["areas"] if area["id"] == MigrationArea.MIGRATION
            for row in area["requirements"] if row["due_gate"] == Gate.POSTFLIGHT
        )):
            return "postcheck_unverified", None, None
        if slo is not None:
            pause_at, _ = read_handoff_admission_window(conn, plan)
            if not post_change_slo.brackets_cutover(slo, cutover_at, pause_at=pause_at):
                return "slo_window_unverified", None, None
        if not _current_handoff_profiles(conn, registrations, document):
            return "environment_profiles_changed", None, None
        return None, {
            "cutover": sha256(canonical_json({"command_sha256": fingerprint, "observation": observation,
                                             "confirmed_at": cutover_at.isoformat()}, limit=131072).encode()).hexdigest(),
            "postcheck": sha256(canonical_json({"recorded_at": finished[0].isoformat(), "authority": current.document}).encode()).hexdigest(),
        }, {
            "workload_sha256": current.unit_digest,
            "source_environment_id": current.source_environment,
            "target_environment_id": current.target_environment,
            "source_resource_id": program.source_scope.resource_id,
            "target_resource_id": program.target_scope.resource_id,
            "contract_sha256": program.service_contract_digest,
        }


def _run_verification(programs, lifecycle, registrations, application, program, run, report, observed_at, *,
                      authority_for=None, hold_recheck=None):
    result = {"run_id": run["run_id"], "status": "incomplete", "reason": "evidence_missing",
              "phase_receipts": None}
    if hold_recheck is not None:
        return dict(result, reason=hold_recheck), None
    if not report["all_areas_verified"]:
        return result, None
    migration = next(area for area in report["areas"] if area["id"] == MigrationArea.MIGRATION)
    if not any(row["due_gate"] == Gate.POSTFLIGHT and row.get("proof", {}).get("client_completion") is not None
               for row in migration["requirements"]):
        return dict(result, reason="client_completion_missing"), None
    slo = next((row.get("proof", {}).get("service_level") for area in report["areas"] for row in area["requirements"]
                if row["id"] == post_change_slo.OBLIGATION), None)
    try:
        handoff = _handoff_run_receipts(lifecycle, registrations, authority_for, application, program, run, observed_at, report, slo)
    except (ContractError, RecordNotFound, PostgresError, KeyError, TypeError, ValueError):
        return dict(result, reason="postcheck_unverified"), None
    if handoff is not None:
        reason, receipts, subject = handoff
        if reason:
            return dict(result, reason=reason), None
        return dict(result, status="verified", reason=None, phase_receipts=receipts), subject
    if any(row.get("proof", {}).get("client_completion", {}).get("fenced_intake") is not None
           for row in migration["requirements"]):
        return dict(result, reason="postcheck_unverified"), None
    operations = PostgresOperationRepository(lifecycle)
    receipts = {}
    expected_run = program_run_digest(run)
    prior = program.issued_at
    for phase in (MigrationPhase.CUTOVER, MigrationPhase.POSTCHECK):
        try:
            operation, completion = programs.get_phase_completion(operations, application, run[f"{phase}_operation_id"])
            finished = operation.state.updated_at
            if (completion.phase != phase or completion.program_digest != program.fingerprint
                    or completion.run_digest != expected_run
                    or not prior <= finished <= observed_at
                    or min(observation.observed_at for observation in completion.observations) < prior):
                return dict(result, reason=f"{phase}_unverified"), None
            if operation.state.security_hold:
                return dict(result, reason="active_security_hold"), None
            if phase == MigrationPhase.CUTOVER and slo is not None and not post_change_slo.brackets_cutover(slo, finished):
                return dict(result, reason="slo_window_unverified"), None
            receipts[str(phase)] = completion.fingerprint
            prior = finished
        except (RecordNotFound, ContractError):
            return dict(result, reason=f"{phase}_unverified"), None
    try:
        holds = PostgresSecurityHolds(lifecycle.connect, tenant_id=lifecycle.tenant_id)
        if holds.active_holds(application):
            return dict(result, reason="active_security_hold"), None
    except ContractError:
        return dict(result, reason="hold_state_unverified"), None
    return dict(result, status="verified", reason=None, phase_receipts=receipts), None


def _registered_program_matches(program, spec):
    return (
        (program.service_contract_digest is None or spec["contract_sha256"] == program.service_contract_digest)
        and (not program.verifier_issuers or spec["issuers"] == dict(program.verifier_issuers))
        and (program.run_digest is None or ("run" in spec and program_run_digest(spec["run"]) == program.run_digest))
    )

def read_program_observation(lifecycle, registrations, application, spec, *, clock, authority_for=None):
    try:
        issuers = check_program_observation_registration(spec)
        before = registrations.current("service_contract", application)
        if before is None or before.digest != spec["contract_sha256"]:
            return unavailable()
        programs = PostgresMigrationProgramRepository(lifecycle)
        program = programs.get_program(application, spec["program_sha256"])
        if not _registered_program_matches(program, spec) or not program.issued_at <= utc(clock()) < program.valid_until:
            return unavailable()
        with lifecycle.transaction() as conn:
            conn.execute("SET LOCAL statement_timeout='2500ms'")
            hold_snapshot = security_hold_snapshot(conn, lifecycle, application)
        contract = before.document["spec"]
        require_program_policy_channels(program, contract)
        holds, released_at = hold_snapshot
        channels = _channels(program, issuers)
        envelopes, completions, service_levels, summaries, envelope_issues = _envelopes(lifecycle, application, channels,
            spec, program, contract, captured_after=released_at)
        issues = dict(envelope_issues)
        candidates = tuple(envelope for envelope in envelopes if envelope.evidence.observed_at >= program.issued_at)
        registry = PostgresVerifierRegistry(lifecycle.connect, tenant_id=lifecycle.tenant_id, application_id=application)
        # One read per key per snapshot. Verify each signed result with the
        # scope and method restrictions in that most recent trust revision.
        trusts = {}
        now = utc(clock())
        keys = {(envelope.issuer_id, envelope.key_id) for envelope in candidates}
        for key in keys:
            try:
                trusts[key] = registry.latest(*key)
            except (ContractError, RecordNotFound):
                continue
        finish = utc(clock())
        if not now <= finish < program.valid_until:
            return unavailable()
        verified = []
        verifier = Ed25519EvidenceVerifier(lambda issuer, key: trusts[(issuer, key)].trust)
        for envelope in candidates:
            record = envelope.evidence
            if (envelope.issuer_id, envelope.key_id) not in trusts:
                issues[record.obligation_id] = "verifier_trust_unavailable"
                continue
            try:
                checked = verifier.verify(envelope, expected_record=record, now=finish)
            except ContractError:
                issues[record.obligation_id] = "evidence_authentication_unverified"
                continue
            if checked.revisions != program.revisions:
                issues[record.obligation_id] = "evidence_revisions_changed"
            else:
                verified.append(checked)
        stale = set()
        if released_at is not None:
            for record in verified:
                slo = service_levels.get(record.evidence_id)
                if record.observed_at <= released_at or (slo is not None and not post_change_slo.captured_after_release(slo, released_at)):
                    issues[record.obligation_id] = "evidence_predates_hold_release"
                    stale.add(record.evidence_id)
        current = tuple(record for record in verified if record.evidence_id not in stale)
        # Cap the UI's lifetime at the first accepted evidence or trust expiry.
        report = program.assess(current, Gate.POSTFLIGHT, now=finish)
        listed = {record.evidence_id: record for record in current if record.observed_at <= finish < record.valid_until}
        proof_expirations = []
        for area in report["areas"]:
            for row in area["requirements"]:
                if row["result"] == VerificationResult.UNKNOWN and row["id"] in issues:
                    row["reason"] = issues[row["id"]]
                if (record := listed.get(row["evidence_id"])) is not None:
                    row["proof"] = {
                        "artifact_digest": record.artifact_digest,
                        "verifier": record.verifier_version,
                        "observed_at": record.observed_at.isoformat(),
                        "valid_until": record.valid_until.isoformat(),
                    }
                    if (completion := completions.get(record.evidence_id)) is not None:
                        row["proof"]["client_completion"] = completion
                    if (slo := service_levels.get(record.evidence_id)) is not None:
                        row["proof"]["service_level"] = slo
                    row["proof"].update(summaries.get(record.evidence_id, {}))
                    proof_expirations.append(record.valid_until)
        expiry = min(program.valid_until, now + timedelta(seconds=10),
                     *proof_expirations,
                     *(change.trust.valid_until for change in trusts.values() if finish < change.trust.valid_until))
        subject = None
        if "run" in spec:
            hold_recheck = None
            if holds:
                hold_recheck = "active_security_hold"
            elif len(current) != len(verified):
                hold_recheck = "evidence_predates_hold_release"
            report["run_verification"], subject = _run_verification(
                programs, lifecycle, registrations, application, program, spec["run"], report, finish, authority_for=authority_for,
                hold_recheck=hold_recheck,
            )
        verified_run = report.get("run_verification")
        if verified_run is not None and verified_run["status"] == "verified":
            # Check new evidence before reading a potentially remote witness a
            # second time. The final snapshot also catches changes during that read.
            if _envelopes(lifecycle, application, channels, spec, program, contract, captured_after=released_at) != (
                envelopes, completions, service_levels, summaries, envelope_issues,
            ):
                return unavailable()
            current_run, current_subject = _run_verification(
                programs, lifecycle, registrations, application, program, spec["run"], report, finish,
                authority_for=authority_for,
            )
            if current_run["status"] != "verified":
                report["run_verification"], subject = current_run, None
            elif (current_run, current_subject) != (verified_run, subject):
                return unavailable()
        # A phase receipt may involve a remote witness. Run the final database
        # checks after that read, against the same PostgreSQL snapshot.
        with lifecycle.transaction(repeatable_read=True) as conn:
            conn.execute("SET LOCAL statement_timeout='2500ms'")
            after = registrations._current(conn, "service_contract", application)
            if after is None or (before.digest, before.revision) != (after.digest, after.revision):
                return unavailable()
            if any(registry._latest(conn, *key) != trusts.get(key) for key in keys):
                return unavailable()
            if security_hold_snapshot(conn, lifecycle, application) != hold_snapshot:
                return unavailable()
            if _envelopes(lifecycle, application, channels, spec, program, contract, connection=conn,
                          captured_after=released_at) != (envelopes, completions, service_levels, summaries, envelope_issues):
                return unavailable()
        if not finish <= utc(clock()) < expiry:
            return unavailable()
        catalog = [{
            "id": str(area), "title": AREA_TITLES[area], "requirements": [
                {"id": item.obligation.obligation_id, "objective": item.objective,
                 "due_gate": int(item.obligation.due_gate), "verifier": item.obligation.verifier_version}
                for item in program.requirements if item.area == area
            ],
        } for area in MigrationArea]
        return {"status": "connected", "catalog": catalog, "report": report, "observed_at": finish.isoformat(),
                "expires_at": expiry.isoformat(), "evidence_boundary": "registered_program_signed_observations",
                **({"handoff_subject": subject} if subject is not None else {})}
    except (ContractError, RecordNotFound, PostgresError):
        return unavailable()
