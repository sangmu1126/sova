"""A durable client journal and an independent order-result comparison.

This is a local measurement record, not signed production evidence or WORM.
SQLite FULL commits record intent before transmission. Reopening starts a new
clock domain: elapsed times across process instances are deliberately unknown.
"""

from contextlib import closing
from dataclasses import asdict, dataclass
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4


REQUEST_BODY_SENT_EVENTS = frozenset({"http11.send_request_body.complete", "http2.send_request_body.complete"})
MAX_STATUS_IDS = 32


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value):
        raise ValueError("A bounded qualification identifier is required")
    return value


def amount(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,2})?", value):
        raise ValueError("A positive bounded decimal amount is required")
    if Decimal(value) <= 0:
        raise ValueError("A positive bounded decimal amount is required")
    return format(Decimal(value), ".2f")


@dataclass(frozen=True)
class OrderIntent:
    request_id: str
    customer: str
    idempotency_key: str
    amount: str

    def __post_init__(self):
        for value in (self.request_id, self.customer, self.idempotency_key):
            identifier(value)
        object.__setattr__(self, "amount", amount(self.amount))


def receipt_matches(receipt, request):
    """No coercion: another customer's response must never confirm this order."""
    if not isinstance(receipt, dict) or set(receipt) != {
        "order_id", "customer", "idempotency_key", "amount", "result"
    }:
        return False
    if type(receipt["order_id"]) is not int or not 0 < receipt["order_id"] < 2**63:
        return False
    try:
        return (receipt["customer"] == request["customer"]
                and receipt["idempotency_key"] == request["idempotency_key"]
                and amount(receipt["amount"]) == request["amount"]
                and receipt["result"] == "confirmed")
    except (ValueError, TypeError):
        return False


def measured_receipt(receipt, request, *, kind, status):
    """Return the durable admission ID and final order receipt, if bound."""
    if status in (200, 201) and receipt_matches(receipt, request):
        return None, receipt
    if type(receipt) is not dict or receipt.keys() - {"receipt"} != {
        "acceptance_id", "customer", "idempotency_key", "state",
    }:
        return None
    acceptance = receipt["acceptance_id"]
    if (type(acceptance) is not str or not re.fullmatch(r"[a-f0-9]{32}", acceptance)
            or (receipt["customer"], receipt["idempotency_key"]) != (request["customer"], request["idempotency_key"])):
        return None
    if receipt["state"] == "accepted" and "receipt" not in receipt:
        if (kind, status) in (("submit", 202), ("lookup", 200)):
            return acceptance, None
    if receipt["state"] == "confirmed" and status == 200 and receipt_matches(receipt.get("receipt"), request):
        return acceptance, receipt["receipt"]
    return None


_SCHEMA = """
CREATE TABLE metadata (document TEXT NOT NULL);
CREATE TABLE requests (
 request_id TEXT PRIMARY KEY, customer TEXT NOT NULL, idempotency_key TEXT NOT NULL,
 amount TEXT NOT NULL, clock_id TEXT NOT NULL, created_ns INTEGER NOT NULL,
 UNIQUE(customer, idempotency_key));
CREATE TABLE attempts (
 attempt_id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES requests(request_id),
 kind TEXT NOT NULL CHECK(kind IN ('submit','lookup')), clock_id TEXT NOT NULL,
 started_ns INTEGER NOT NULL);
CREATE INDEX attempts_by_request_kind ON attempts(request_id, kind);
CREATE TABLE outcomes (
 attempt_id TEXT PRIMARY KEY REFERENCES attempts(attempt_id), ended_ns INTEGER NOT NULL,
 status INTEGER, error TEXT, receipt TEXT);
"""

_UPLOAD_SCHEMA = """
CREATE TABLE offers (
 request_id TEXT PRIMARY KEY REFERENCES requests(request_id),
 clock_id TEXT NOT NULL, offered_ns INTEGER NOT NULL);
CREATE TABLE uploads (
 attempt_id TEXT PRIMARY KEY REFERENCES attempts(attempt_id), sent_ns INTEGER NOT NULL);
"""

_ATTEMPT_INSERT = "INSERT INTO attempts VALUES (?,?,?,?,?)"
_OUTCOME_ATTEMPTS = """SELECT a.attempt_id,a.clock_id,a.started_ns,a.kind,r.customer,r.idempotency_key,r.amount
    FROM attempts a JOIN requests r USING (request_id)"""

DEFERRED_WAL_BYTES = 128 * 1024**2
WAL_PAGE_SIZES = tuple(2**bits for bits in range(9, 17))


def wal_checkpoint_pages(page_bytes):
    # One 32-byte file header followed by frames with a 24-byte header.
    return (DEFERRED_WAL_BYTES - 32) // (page_bytes + 24)


class RequestJournal:
    """Single-tenant/run SQLite file in an owner-controlled local directory.

    It contains generated test identifiers and amounts, never credentials,
    response bodies, endpoint URLs or exception messages. Its owner can still
    edit the file; use the existing evidence signer for operational publication.
    """

    def __init__(self, path, *, clock=time.monotonic_ns, read_only=False, _exclusive_wal=False,
                 _defer_wal_checkpoint=False):
        self.path = Path(path)
        if self.path.is_symlink() or not self.path.is_file():
            raise ValueError("An existing regular journal file is required")
        self.clock, self.clock_id = clock, uuid4().hex
        self._last_tick = None
        self.db = (sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro", uri=True, timeout=5)
                   if read_only else sqlite3.connect(self.path, timeout=5))
        self.db.row_factory = sqlite3.Row
        self._exclusive_wal = _exclusive_wal
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            if _exclusive_wal:
                if (read_only
                        or self.db.execute("PRAGMA locking_mode=EXCLUSIVE").fetchone()[0] != "exclusive"
                        or self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal"):
                    raise ValueError("The local journal must prove exclusive WAL mode")
            self.db.execute("PRAGMA query_only=ON" if read_only else "PRAGMA synchronous=FULL")
            if not read_only and self.db.execute("PRAGMA synchronous").fetchone()[0] != 2:
                raise ValueError("The request journal requires fully synchronized commits")
            if _defer_wal_checkpoint:
                if not _exclusive_wal:
                    raise ValueError("Deferred checkpointing requires a dedicated WAL journal")
                page_bytes = self.db.execute("PRAGMA page_size").fetchone()[0]
                pages = wal_checkpoint_pages(page_bytes)
                if self.db.execute(f"PRAGMA wal_autocheckpoint={pages}").fetchone()[0] != pages:
                    raise ValueError("The dedicated journal could not set its WAL checkpoint threshold")
            rows = self.db.execute("SELECT document FROM metadata").fetchall()
            if len(rows) != 1:
                raise ValueError("Invalid journal metadata")
            self.scope = json.loads(rows[0][0])
            if set(self.scope) != {"version", "run_id", "tenant_id", "profile_digest"}:
                raise ValueError("Invalid journal metadata")
            if type(self.scope["version"]) is not int or self.scope["version"] not in (1, 2):
                raise ValueError("Unsupported journal version")
            identifier(self.scope["run_id"])
            identifier(self.scope["tenant_id"])
            if not re.fullmatch(r"[0-9a-f]{64}", self.scope["profile_digest"]):
                raise ValueError("Invalid profile digest")
        except Exception:
            self.db.close()
            raise

    @classmethod
    def create(cls, path, *, run_id, tenant_id, profile_digest, clock=time.monotonic_ns, capture_uploads=False,
               exclusive_wal=False, defer_wal_checkpoint=False, wal_page_bytes=None):
        if type(capture_uploads) is not bool or type(exclusive_wal) is not bool:
            raise ValueError("Explicit upload observation setting required")
        if exclusive_wal and not capture_uploads:
            raise ValueError("Exclusive WAL requires a dedicated upload journal")
        if type(defer_wal_checkpoint) is not bool or (defer_wal_checkpoint and not exclusive_wal):
            raise ValueError("Deferred checkpointing requires a dedicated WAL journal")
        if wal_page_bytes is not None and (
            not exclusive_wal or type(wal_page_bytes) is not int or wal_page_bytes not in WAL_PAGE_SIZES
        ):
            raise ValueError("A supported page size requires a new dedicated WAL journal")
        scope = {"version": 2 if capture_uploads else 1, "run_id": identifier(run_id),
                 "tenant_id": identifier(tenant_id), "profile_digest": profile_digest}
        if not isinstance(profile_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", profile_digest):
            raise ValueError("A SHA-256 profile digest is required")
        # Never overwrite a previous run or follow a user-provided symlink.
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(path)) as db, db:
            if wal_page_bytes is not None:
                db.execute(f"PRAGMA page_size={wal_page_bytes}")
            db.executescript(_SCHEMA)
            if wal_page_bytes is not None and db.execute("PRAGMA page_size").fetchone()[0] != wal_page_bytes:
                raise ValueError("The journal could not establish the requested WAL page size")
            tables = ("metadata", "requests", "attempts", "outcomes")
            if capture_uploads:
                db.executescript(_UPLOAD_SCHEMA)
                tables += ("offers", "uploads")
            db.execute("INSERT INTO metadata VALUES (?)", (json.dumps(scope, sort_keys=True),))
            for table in tables:
                for verb in ("UPDATE", "DELETE"):
                    db.execute(f"CREATE TRIGGER {table}_{verb} BEFORE {verb} ON {table} "
                               "BEGIN SELECT RAISE(ABORT, 'append only'); END")
        return cls(path, clock=clock, _exclusive_wal=exclusive_wal, _defer_wal_checkpoint=defer_wal_checkpoint)

    def wal_checkpoint_state(self):
        if not self._exclusive_wal:
            raise ValueError("WAL checkpoint readback requires a dedicated WAL journal")
        wal = self.path.with_name(self.path.name + "-wal")
        try:
            wal_bytes = wal.stat().st_size
        except FileNotFoundError:
            wal_bytes = 0
        return {"page_bytes": self.db.execute("PRAGMA page_size").fetchone()[0],
                "checkpoint_pages": self.db.execute("PRAGMA wal_autocheckpoint").fetchone()[0],
                "synchronous": self.db.execute("PRAGMA synchronous").fetchone()[0],
                "wal_bytes": wal_bytes}

    def close(self):
        try:
            if self._exclusive_wal:
                self.db.rollback()
                # Let SQLite recover every committed WAL page into one
                # closed database before an independent reader can use it.
                if self.db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                    raise ValueError("The upload journal could not be sealed as a standalone database")
        finally:
            self._exclusive_wal = False
            self.db.close()

    @property
    def captures_uploads(self):
        return self.scope["version"] == 2

    def _now(self):
        value = self.clock()
        if type(value) is not int or not 0 <= value < 2**63:
            raise ValueError("Invalid monotonic timestamp")
        if self._last_tick is not None and value < self._last_tick:
            raise ValueError("Monotonic clock regressed")
        self._last_tick = value
        return value

    def request(self, intent):
        with self.db:
            self._record_request(intent)

    def _record_request(self, intent):
        if not isinstance(intent, OrderIntent):
            raise ValueError("A typed order intent is required")
        document = asdict(intent)
        found = self.db.execute("SELECT customer,idempotency_key,amount,clock_id,created_ns FROM requests WHERE request_id=?",
                                (intent.request_id,)).fetchone()
        if found:
            if any(found[k] != document[k] for k in ("customer", "idempotency_key", "amount")):
                raise ValueError("Request ID already binds another intent")
            return found["created_ns"], found["clock_id"]
        same_key = self.db.execute(
            "SELECT amount FROM requests WHERE customer=? AND idempotency_key=?",
            (intent.customer, intent.idempotency_key)).fetchall()
        if any(r[0] != intent.amount for r in same_key):
            raise ValueError("Idempotency key already binds another amount")
        if same_key:
            raise ValueError("Business key already belongs to another logical request")
        created_ns = self._now()
        self.db.execute("INSERT INTO requests VALUES (?,?,?,?,?,?)", (*document.values(), self.clock_id, created_ns))
        return created_ns, self.clock_id

    def record_offer(self, intent, *, offered_ns):
        with self.db:
            self._record_offer(intent, offered_ns)

    def _validate_offer_time(self, offered_ns):
        if not self.captures_uploads or type(offered_ns) is not int or not 0 <= offered_ns < 2**63:
            raise ValueError("A bounded local offer timestamp requires an upload journal")

    def _record_offer(self, intent, offered_ns):
        self._validate_offer_time(offered_ns)
        created_ns, request_clock = self._record_request(intent)
        inserted = self.db.execute("""INSERT INTO offers (request_id,clock_id,offered_ns)
            SELECT :request_id,:request_clock,:offered_ns WHERE :request_clock=:active_clock
            AND NOT EXISTS (SELECT 1 FROM attempts WHERE request_id=:request_id)
            ON CONFLICT DO NOTHING RETURNING 1""", {
                "request_id": intent.request_id, "request_clock": request_clock,
                "offered_ns": offered_ns, "active_clock": self.clock_id,
            }).fetchone()
        if inserted is None:
            raise ValueError("An offer can only be recorded once before transmission in its original clock domain")
        return created_ns

    def begin_offered(self, intent, *, offered_ns, before_commit=None):
        """Commit the offer, intent and first attempt together before sending.

        The optional timing probe runs after writing the records and before committing.
        """
        self._validate_offer_time(offered_ns)
        if not isinstance(intent, OrderIntent):
            raise ValueError("A typed order intent is required")
        with self.db:
            created_ns = self._now()
            new_request = self.db.execute("""INSERT INTO requests VALUES (?,?,?,?,?,?)
                ON CONFLICT DO NOTHING""", (intent.request_id, intent.customer, intent.idempotency_key,
                                              intent.amount, self.clock_id, created_ns)).rowcount == 1
            if new_request:
                # With foreign keys enabled, a new request has no existing offer or attempt.
                self.db.execute("INSERT INTO offers VALUES (?,?,?)", (intent.request_id, self.clock_id, offered_ns))
            else:
                created_ns = self._record_offer(intent, offered_ns)
            start = self._now()
            if offered_ns > start:
                raise ValueError("A submission must follow its registered offer in the original clock domain")
            if created_ns > start:
                raise ValueError("Monotonic clock regressed")
            attempt_id = self._append_attempt(identifier(intent.request_id), "submit", start)
            if before_commit is not None:
                before_commit()
        return attempt_id

    def upload_timestamp(self):
        if not self.captures_uploads:
            raise ValueError("Upload timestamps require an upload journal")
        return self._now()

    def begin(self, request_id, *, kind="submit"):
        if kind == "lookup":
            return self.begin_lookups((request_id,))[0]
        if kind != "submit":
            raise ValueError("Unknown attempt kind")
        with self.db:
            start = self._now()
            request_id = identifier(request_id)
            request = self.db.execute("SELECT clock_id,created_ns FROM requests WHERE request_id=?",
                                      (request_id,)).fetchone()
            if request is None:
                raise ValueError("Intent must be persisted before transmission")
            if self.captures_uploads:
                offer = self.db.execute("SELECT clock_id,offered_ns FROM offers WHERE request_id=?", (request_id,)).fetchone()
                if offer is None or offer["clock_id"] != self.clock_id or offer["offered_ns"] > start:
                    raise ValueError("A submission must follow its registered offer in the original clock domain")
            if request["clock_id"] == self.clock_id and start < request["created_ns"]:
                raise ValueError("Monotonic clock regressed")
            return self._append_attempt(request_id, kind, start)

    @staticmethod
    def _lookup_batch(ids):
        if not 1 <= len(ids) <= MAX_STATUS_IDS or len({identifier(value) for value in ids}) != len(ids):
            raise ValueError("A bounded batch of distinct lookup identifiers is required")

    def begin_lookups(self, request_ids):
        """Persist every lookup in a single HTTP request before it is sent."""
        self._lookup_batch(request_ids)
        bind_slots = ",".join("?" for _ in request_ids)
        with self.db:
            rows = self.db.execute(f"""SELECT r.request_id,r.clock_id,r.created_ns,
                EXISTS (SELECT 1 FROM attempts a WHERE a.request_id=r.request_id AND a.kind='submit') AS has_submission
                FROM requests r WHERE r.request_id IN ({bind_slots})""", tuple(request_ids))
            requests = {row["request_id"]: row for row in rows}
            attempts = []
            for request_id in request_ids:
                start = self._now()
                request = requests.get(request_id)
                if request is None:
                    raise ValueError("Intent must be persisted before transmission")
                if not request["has_submission"]:
                    raise ValueError("Lookup requires a previously recorded submission attempt")
                if request["clock_id"] == self.clock_id and start < request["created_ns"]:
                    raise ValueError("Monotonic clock regressed")
                attempts.append((uuid4().hex, request_id, "lookup", self.clock_id, start))
            self.db.executemany(_ATTEMPT_INSERT, attempts)
        return tuple(attempt[0] for attempt in attempts)

    def _append_attempt(self, request_id, kind, start):
        attempt_id = uuid4().hex
        self.db.execute(_ATTEMPT_INSERT, (attempt_id, request_id, kind, self.clock_id, start))
        return attempt_id

    def finish(self, attempt_id, *, status=None, error=None, receipt=None, upload_sent_ns=None):
        with self.db:
            row = self.db.execute(_OUTCOME_ATTEMPTS + " WHERE a.attempt_id=?", (attempt_id,)).fetchone()
            self._finish_attempt(attempt_id, row, status=status, error=error, receipt=receipt,
                                 upload_sent_ns=upload_sent_ns)

    def finish_lookups(self, outcomes):
        """Persist the outcomes of one status request without partial commits."""
        attempt_ids = tuple(attempt for attempt, _ in outcomes)
        self._lookup_batch(attempt_ids)
        bind_slots = ",".join("?" for _ in attempt_ids)
        with self.db:
            rows = self.db.execute(f"{_OUTCOME_ATTEMPTS} WHERE a.attempt_id IN ({bind_slots})", attempt_ids)
            attempts = {row["attempt_id"]: row for row in rows}
            for attempt, fields in outcomes:
                self._finish_attempt(attempt, attempts.get(attempt), **fields, required_kind="lookup")

    def _finish_attempt(self, attempt_id, row, *, status=None, error=None, receipt=None, upload_sent_ns=None,
                        required_kind=None):
        if status is not None and (type(status) is not int or not 100 <= status <= 599):
            raise ValueError("Invalid HTTP status")
        if error not in (None, "transport_error", "invalid_receipt"):
            raise ValueError("Only redacted error categories may be recorded")
        if status is None and error != "transport_error":
            raise ValueError("An HTTP status or transport failure is required")
        if error == "transport_error" and status is not None:
            raise ValueError("A transport error cannot assert an HTTP response")
        if error == "invalid_receipt" and (status is None or not 200 <= status < 300):
            raise ValueError("An invalid receipt must describe a successful response")
        if row is None or row["clock_id"] != self.clock_id:
            raise ValueError("Attempt must finish in its original clock domain")
        if required_kind is not None and row["kind"] != required_kind:
            raise ValueError("Only lookup attempts may finish in a status batch")
        ended = self._now()
        if ended < row["started_ns"]:
            raise ValueError("Monotonic clock regressed")
        if upload_sent_ns is not None and (
            not self.captures_uploads or row["kind"] != "submit" or type(upload_sent_ns) is not int
            or not row["started_ns"] <= upload_sent_ns <= ended
        ):
            raise ValueError("Upload timestamp must be from the same submission clock and attempt")
        if receipt is not None and measured_receipt(receipt, row, kind=row["kind"], status=status) is None:
            raise ValueError("Receipt does not match the request")
        if receipt is not None and error is not None:
            raise ValueError("A receipt needs a successful HTTP outcome")
        self.db.execute("INSERT INTO outcomes VALUES (?,?,?,?,?)",
                        (attempt_id, ended, status, error,
                         json.dumps(receipt, sort_keys=True) if receipt is not None else None))
        if upload_sent_ns is not None:
            self.db.execute("INSERT INTO uploads VALUES (?,?)", (attempt_id, upload_sent_ns))

    def intake_acceptance(self, request_id):
        rows = self.db.execute("""SELECT o.receipt,o.status,r.customer,r.idempotency_key,r.amount
            FROM attempts a JOIN outcomes o USING (attempt_id) JOIN requests r USING (request_id)
            WHERE a.request_id=? AND a.kind='submit' AND o.receipt IS NOT NULL AND o.error IS NULL""",
                               (identifier(request_id),)).fetchall()
        accepted = set()
        for row in rows:
            bound = measured_receipt(json.loads(row["receipt"]), row, kind="submit", status=row["status"])
            if bound is not None and bound[0] is not None:
                accepted.add(bound[0])
        if len(accepted) != 1:
            raise ValueError("One observed durable submission receipt is required before lookup")
        return accepted.pop()

    def snapshot(self):
        def rows(table):
            return [dict(r) for r in self.db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
        # A single read transaction prevents a concurrent append yielding half an attempt.
        self.db.execute("BEGIN")
        try:
            result = {"scope": dict(self.scope), "requests": rows("requests"),
                      "attempts": rows("attempts"), "outcomes": rows("outcomes")}
            if self.captures_uploads:
                result.update(offers=rows("offers"), uploads=rows("uploads"))
            for r in result["outcomes"]:
                r["receipt"] = json.loads(r["receipt"]) if r["receipt"] is not None else None
            return result
        finally:
            self.db.rollback()


def reconcile(journal, observation):
    """Compare a client journal to a complete independent final DB observation.

    No operational PASS, SLO or execution authority is issued. A committed
    order without a valid client acknowledgement/lookup remains unresolved.
    """
    scope = journal["scope"]
    observed_scope = observation.get("scope")
    if (not isinstance(observed_scope, dict) or type(observed_scope.get("version")) is not int
            or observed_scope != scope or type(observation.get("complete")) is not bool):
        raise ValueError("Observation must bind the exact run, tenant and profile")
    requests = journal["requests"]
    if len({r["request_id"] for r in requests}) != len(requests):
        raise ValueError("Duplicate request IDs")
    attempts = journal["attempts"]
    if len({a["attempt_id"] for a in attempts}) != len(attempts):
        raise ValueError("Duplicate attempt IDs")
    by_request = {r["request_id"]: [] for r in requests}
    outcome_by_id = {}
    for out in journal["outcomes"]:
        if out["attempt_id"] in outcome_by_id:
            raise ValueError("Duplicate outcomes")
        outcome_by_id[out["attempt_id"]] = out
    if set(outcome_by_id) - {a["attempt_id"] for a in attempts}:
        raise ValueError("Outcome has no attempt")
    for a in attempts:
        if a["request_id"] not in by_request or a["kind"] not in ("submit", "lookup"):
            raise ValueError("Attempt has no request or has an invalid kind")
        by_request[a["request_id"]].append(a)
    results, violations = [], []
    acceptance_owners = {}
    initial_http_errors = transport_errors = submissions = successful_responses = pending = 0
    observed_by_key = {}
    for row in observation["orders"]:
        key = (row["customer"], row["idempotency_key"])
        observed_by_key.setdefault(key, []).append(row)
    for request in requests:
        intent = OrderIntent(**{k: request[k] for k in OrderIntent.__dataclass_fields__})
        matching = observed_by_key.get((intent.customer, intent.idempotency_key), ())
        local_violations, confirmations, domains = [], [], {request["clock_id"]}
        acknowledged, sent, missing_outcomes = False, False, False
        admission, direct_receipt_seen = None, False
        for a in by_request[intent.request_id]:
            domains.add(a["clock_id"])
            sent |= a["kind"] == "submit"
            out = outcome_by_id.get(a["attempt_id"])
            if a["kind"] == "submit":
                submissions += 1
            if out is None:
                pending += 1
                missing_outcomes = True
                continue
            if type(out["ended_ns"]) is not int or out["ended_ns"] < a["started_ns"]:
                raise ValueError("Invalid attempt duration")
            status = out["status"]
            if status is not None and (type(status) is not int or not 100 <= status <= 599):
                raise ValueError("Invalid outcome HTTP status")
            success = type(status) is int and 200 <= status < 300
            acknowledged |= success
            if a["kind"] == "submit":
                transport_errors += status is None
                initial_http_errors += status is not None and not success
                successful_responses += success
            if success:
                bound = measured_receipt(out["receipt"], request, kind=a["kind"], status=status)
                if out["error"] or bound is None:
                    local_violations.append("INVALID_SUCCESS_RECEIPT")
                else:
                    acceptance, confirmed = bound
                    if acceptance is not None:
                        owner = acceptance_owners.setdefault(acceptance, intent.request_id)
                        if (owner != intent.request_id or direct_receipt_seen or admission not in (None, acceptance)
                                or (a["kind"] == "lookup" and admission is None)):
                            local_violations.append("DURABLE_ACCEPTANCE_MISMATCH")
                            continue
                        admission = acceptance
                    elif admission is not None:
                        local_violations.append("DURABLE_ACCEPTANCE_MISMATCH")
                        continue
                    else:
                        direct_receipt_seen = True
                    if confirmed is not None:
                        confirmations.append((a["clock_id"], out["ended_ns"], confirmed["order_id"]))
        if len(matching) > 1:
            local_violations.append("DUPLICATE_BUSINESS_RESULT")
        if matching:
            row = matching[0]
            if not receipt_matches({k: row.get(k) for k in
                                    ("order_id", "customer", "idempotency_key", "amount", "result")}, request):
                local_violations.append("BUSINESS_RESULT_MISMATCH")
            if (type(row.get("work_items")) is not int or row["work_items"] != 1
                    or type(row.get("done_items")) is not int or row["done_items"] != 1):
                local_violations.append("BUSINESS_EFFECT_MISMATCH")
            if any(c[2] != row["order_id"] for c in confirmations):
                local_violations.append("RECEIPT_ORDER_MISMATCH")
        elif acknowledged and observation["complete"]:
            local_violations.append("ACKNOWLEDGED_RESULT_MISSING")
        known = observation["complete"]
        if local_violations:
            resolution = "VIOLATION"
        elif not known:
            resolution = "UNKNOWN"
        elif not sent:
            resolution = "UNKNOWN"
        elif matching and confirmations:
            resolution = "CONFIRMED"
        elif matching:
            resolution = "UNRESOLVED_COMMIT"
        elif not sent or missing_outcomes:
            resolution = "UNKNOWN"
        else:
            resolution = "NOT_COMMITTED"
        elapsed = None
        if resolution == "CONFIRMED" and len(domains) == 1:
            first_confirmation = min(c[1] for c in confirmations)
            if first_confirmation < request["created_ns"]:
                raise ValueError("Confirmation precedes intent")
            elapsed = (first_confirmation - request["created_ns"]) / 1_000_000
        results.append({"request_id": intent.request_id, "resolution": resolution,
                        "total_completion_ms": elapsed, "violations": sorted(set(local_violations))})
        violations.extend(local_violations)
    integrity = ("VIOLATION" if violations else
                 "SATISFIED" if requests and observation["complete"]
                 and not any(r["resolution"] == "UNKNOWN" for r in results) else "UNKNOWN")
    return {"version": 1, "scope": scope, "data_integrity": integrity,
            "service_continuity": "NOT_QUALIFIED", "qualification_issued": False,
            "authorizes_execution": False, "requests": results,
            "counts": {"logical_requests": len(requests), "submission_attempts": submissions,
                       "successful_submission_responses": successful_responses,
                       "http_error_attempts": initial_http_errors,
                       "transport_error_attempts": transport_errors, "unfinished_attempts": pending,
                       "confirmed_requests": sum(r["resolution"] == "CONFIRMED" for r in results),
                       "unresolved_commits": sum(r["resolution"] == "UNRESOLVED_COMMIT" for r in results),
                       "not_committed_requests": sum(r["resolution"] == "NOT_COMMITTED" for r in results)}}
