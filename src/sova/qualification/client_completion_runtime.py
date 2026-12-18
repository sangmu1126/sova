"""Read a registered handoff and its business receipts with independent PostgreSQL logins."""

from contextlib import contextmanager
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import os
from pathlib import Path
import re
from types import SimpleNamespace

import psycopg
from psycopg.conninfo import conninfo_to_dict

from sova.adapters.kubernetes.https import private_file, private_text
from sova.adapters.plan_codec import decode_plan
from sova.adapters.postgres_effects import (
    read_confirmed_handoff_effects, read_handoff_activation_start, read_handoff_admission_window, read_handoff_source_fence,
    read_handoff_write_timeline,
)
from sova.adapters.postgres_readonly import begin_registered_read, require_select_only_relations
from sova.domain.contracts import ContractError, digest, identifier, utc
from sova.domain.handoff_authority import HandoffState, record_from_document
from sova.domain.json_documents import json_document
from sova.domain.service_contracts import MAX_CLIENT_WORKLOAD_REQUESTS
from sova.ports.plans import RecordNotFound
from sova.qualification.client_completion import (
    build_completion_report, read_fenced_admissions, read_fenced_intake_snapshot,
)
from sova.qualification.postgres_orders import read_order_snapshot
from sova.qualification.requests import OrderIntent, RequestJournal


_MAX_JOURNAL_BYTES = 32 * 1024 * 1024
_CONTROL_TABLES = ("program_handoff_bindings", "plans", "handoff_authority", "effects", "effect_events")
_DESTINATION_TABLES = ("orders", "work_items", "idempotency_results")


class IntakeEvidenceRefusal(ContractError):
    """An intake check failed with a bounded, operator-visible reason."""

    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def read_pinned_document(path, expected, limit):
    raw = private_text(path, limit=limit)
    if sha256(raw.encode()).hexdigest() != digest(expected):
        raise ContractError("A private measurement input differs from its pin")
    return json_document(raw, limit)


def read_registration(path, expected, reference):
    profile = read_pinned_document(path, expected, 8192)
    if (type(profile) is not dict or set(profile) != {"reference", "control", "destination"}
            or profile["reference"] != reference.document):
        raise ContractError("Receipt database registration differs from the enrolled run")
    readers = {}
    for side in ("control", "destination"):
        entry = profile[side]
        if (type(entry) is not dict or set(entry) != {"database_name", "database_oid", "system_identifier", "reader_role"}
                or type(entry["database_oid"]) is not int or not 0 < entry["database_oid"] < 2**32
                or type(entry["system_identifier"]) is not str or not re.fullmatch("[0-9]{1,20}", entry["system_identifier"])):
            raise ContractError("One registered database and login required per receipt reader")
        identifier(entry["database_name"])
        identifier(entry["reader_role"])
        readers[side] = SimpleNamespace(**entry, allow_private_unix_fixture=False)
    if (readers["control"].system_identifier == readers["destination"].system_identifier
            and readers["control"].database_oid == readers["destination"].database_oid):
        raise ContractError("Control and destination receipt databases must be independent")
    return readers


@contextmanager
def _snapshot(path, registration, *, schema, tables):
    try:
        parameters = conninfo_to_dict(private_text(path, limit=8192).strip())
        fields = {"host", "port", "dbname", "user", "sslmode", "sslrootcert"}
        certificate = {"sslcert", "sslkey"}
        if (not fields <= set(parameters) <= fields | certificate | {"hostaddr", "password", "connect_timeout"}
                or parameters["sslmode"] != "verify-full"
                or parameters["dbname"] != registration.database_name or parameters["user"] != registration.reader_role
                or not parameters["host"] or parameters["host"].startswith("/")
                or any("," in parameters.get(name, "") for name in ("host", "hostaddr", "port"))
                or certificate.intersection(parameters) not in (set(), certificate)
                or ("password" not in parameters and not certificate <= set(parameters))):
            raise ContractError("One certificate and hostname-verified receipt database required")
        parameters.update(connect_timeout=3, gssencmode="disable",
                          options="-c search_path=pg_catalog -c idle_in_transaction_session_timeout=5000")
        with psycopg.connect(**parameters) as conn:
            begin_registered_read(conn, registration)
            _require_tables(conn, schema, tables, visible_complete=schema == "public")
            yield conn
    except (psycopg.Error, RecordNotFound) as exc:
        reason = "control_database_unreadable" if schema == "sova_control" else "destination_database_unreadable"
        raise IntakeEvidenceRefusal(reason, "The registered receipt database could not be read") from exc


def _require_tables(conn, schema, tables, *, visible_complete=False):
    rows = conn.execute("""SELECT c.relname,c.oid,c.relkind,c.relrowsecurity,
               has_schema_privilege(current_user,n.oid,'CREATE')
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=%s AND c.relname=ANY(%s::text[])""", (schema, list(tables))).fetchall()
    if ({row[0] for row in rows} != set(tables)
            or any(kind != "r" or can_create or (visible_complete and rls) for _, _, kind, rls, can_create in rows)):
        raise ContractError("Registered relations must be ordinary tables with complete, read-only observation")
    require_select_only_relations(conn, [oid for _, oid, _, _, _ in rows])


def _bound_plan(conn, program):
    scope = program.target_scope
    conn.execute("SELECT set_config('sova.tenant_id',%s,true)", (scope.tenant_id,))
    binding = conn.execute("""SELECT b.plan_id,b.plan_digest,b.compiled_digest,p.document
        FROM sova_control.program_handoff_bindings b JOIN sova_control.plans p
          ON (p.tenant_id,p.application_id,p.plan_id,p.digest)=(b.tenant_id,b.application_id,b.plan_id,b.plan_digest)
        WHERE b.tenant_id=%s AND b.application_id=%s AND b.program_digest=%s""",
        (scope.tenant_id, scope.application_id, program.fingerprint)).fetchone()
    if binding is None:
        raise ContractError("One current admitted handoff is required for this program")
    plan = decode_plan(binding[3])
    if ((plan.tenant_id, plan.application_id, plan.plan_id, plan.fingerprint, plan.origin_plan_digest, plan.revisions)
            != (scope.tenant_id, scope.application_id, *binding[:3], program.revisions)):
        raise ContractError("The stored handoff differs from the enrolled program")
    return plan


def snapshot_journals(paths):
    if not 1 <= len(paths) <= 16:
        raise ContractError("One bounded set of client journal partitions is required")
    journal = None
    for path in paths:
        path = Path(path).absolute()
        directory = path.parent.stat(follow_symlinks=False)
        if directory.st_uid != os.geteuid() or directory.st_mode & 0o077 or path.parent.is_symlink():
            raise ContractError("Client journals belong in an owner-only directory")
        with private_file(path) as source:
            if os.fstat(source.fileno()).st_size > 2 * _MAX_JOURNAL_BYTES:
                raise ContractError("Client journal file exceeds its size bound")
            header = source.read(20)
            if header[:16] != b"SQLite format 3\0" or header[18:20] != b"\x01\x01":
                raise ContractError("Client journal must be sealed as a standalone SQLite database")
            with closing(RequestJournal(path, read_only=True)) as partition:
                fragment = partition.snapshot()
        if journal is None:
            journal = fragment
            continue
        if fragment["scope"] != journal["scope"]:
            raise ContractError("All client journal partitions must belong to the same run")
        for field in journal.keys() - {"scope"}:
            journal[field].extend(fragment[field])
    requests = journal["requests"]
    if (not 1 <= len(requests) <= MAX_CLIENT_WORKLOAD_REQUESTS
            or len({row["request_id"] for row in requests}) != len(requests)
            or len({(row["customer"], row["idempotency_key"]) for row in requests}) != len(requests)):
        raise ContractError("Client journals must cover distinct bounded requests")
    return journal


def capture(args, program, reference, readers):
    with _snapshot(args.control_dsn_file, readers["control"], schema="sova_control", tables=_CONTROL_TABLES) as conn:
        plan = _bound_plan(conn, program)
        return read_fenced_intake_snapshot(conn, reference=reference, plan=plan)


def _check_fenced_witness(conn, witness, plan, reference):
    if witness is None:
        return
    scope = plan.tenant_id, reference.run_id
    admitted = conn.execute("SELECT * FROM sova_order_intake.admitted_scope(false)").fetchall()
    _require_tables(conn, "sova_order_intake", ("orders", "run_roles"))
    if admitted != [scope]:
        raise ContractError("The registered intake reader is not scoped to this run")
    fenced = utc(datetime.fromisoformat(witness["fenced_at"]))
    observed = utc(datetime.fromisoformat(witness["observed_at"]))
    snapshot = witness.get("postgres_snapshot")
    if (fenced != read_handoff_source_fence(conn, plan)
            or not fenced < observed <= read_handoff_activation_start(conn, plan)
            or ("postgres_snapshot" in witness and snapshot is None)
            or read_fenced_admissions(conn, scope, fenced, observed, snapshot=snapshot) != witness["admissions"]):
        raise IntakeEvidenceRefusal("fenced_witness_changed", "The retained intake witness differs from the durable source fence")


def measure(args, program, contract, reference, readers):
    availability = contract.document["spec"]["availability"]
    if "client_workload_profile" not in availability:
        raise ContractError("A registered client workload profile is required")
    workload = availability["client_workload_profile"]
    scheduled = workload["scheduled_requests"]
    journal = read_pinned_document(args.journal_snapshot, args.journal_sha256, _MAX_JOURNAL_BYTES)
    scope = journal["scope"]
    if ((scope["tenant_id"], scope["run_id"], scope["profile_digest"])
            != (contract.tenant_id, reference.run_id, workload["sha256"])
            or len(journal["requests"]) > scheduled or len(journal["attempts"]) > scheduled * 20
            or len(journal["outcomes"]) > scheduled * 20):
        raise ContractError("Client journal exceeds or differs from the registered workload")
    for row in journal["requests"]:
        OrderIntent(row["request_id"], row["customer"], row["idempotency_key"], row["amount"])
    witness = (read_pinned_document(args.fenced_witness, args.fenced_witness_sha256, _MAX_JOURNAL_BYTES)
               if args.fenced_witness is not None else None)
    with _snapshot(args.control_dsn_file, readers["control"], schema="sova_control", tables=_CONTROL_TABLES) as conn:
        plan = _bound_plan(conn, program)
        authority = conn.execute("""SELECT document FROM sova_control.handoff_authority
            WHERE tenant_id=%s AND application_id=%s AND plan_digest=%s LIMIT 2""",
            (plan.tenant_id, plan.application_id, plan.fingerprint)).fetchall()
        if len(authority) != 1:
            raise ContractError("One live handoff authority is required")
        record = record_from_document(authority[0][0])
        if ((record.tenant_id, record.application_id, record.plan_digest)
                != (plan.tenant_id, plan.application_id, plan.fingerprint) or not record.fence_verified
                or record.state not in {HandoffState.ROUTE_CONFIRMED, HandoffState.STABILIZING, HandoffState.HANDOFF_COMPLETE}):
            raise ContractError("A confirmed route with a fenced source is required for client completion")
        names = {"pause_admission", "activate_target", "commit_route"}
        steps = [step.step_id for step in plan.steps if step.action in names]
        effects = read_confirmed_handoff_effects(conn, plan, steps)
        if len(steps) != 3 or set(steps) != set(effects):
            raise ContractError("The handoff ledger is missing one or more confirmed write boundaries")
        window = read_handoff_admission_window(conn, plan)
        try:
            timeline = read_handoff_write_timeline(conn, plan, window)
        except ContractError:
            timeline = {"state": "unavailable", "clock": "control_database"}
        _check_fenced_witness(conn, witness, plan, reference)
        with _snapshot(args.destination_dsn_file, readers["destination"], schema="public", tables=_DESTINATION_TABLES) as destination:
            database = read_order_snapshot(journal, destination)
    try:
        return build_completion_report(reference=reference, plan=plan, workload_profile_digest=workload["sha256"],
            scheduled=scheduled, journal=journal, database_readback=database, authority_effects=tuple(effects[step] for step in steps),
            admission_window=window, availability=availability, fenced_intake=witness, write_timeline=timeline)
    except ContractError as exc:
        raise IntakeEvidenceRefusal("reconciliation_rejected", "The client evidence could not be reconciled") from exc
