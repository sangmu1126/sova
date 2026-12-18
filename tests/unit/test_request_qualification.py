from contextlib import closing
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import httpx
import pytest

from sova.qualification.http_orders import OrderHttpClient
from sova.qualification.__main__ import main
from sova.qualification.client_completion import _first_upload_timing, matches_offer_schedule
from sova.domain.migration_program import CLIENT_COMPLETION_METHOD, _within_client_completion_budget, public_first_upload_overage
from sova.qualification.requests import MAX_STATUS_IDS, OrderIntent, RequestJournal, reconcile


@pytest.mark.parametrize("elapsed_ns,maximum_us,misses", [(62_500_000, 62_500, 0), (62_500_001, 62_501, 1)])
def test_fractional_first_upload_deadline_is_exact(elapsed_ns, maximum_us, misses):
    request = {"request_id": "one"}
    attempt = {"request_id": "one", "attempt_id": "submit", "clock_id": "client", "started_ns": 0, "kind": "submit"}
    journal = {"scope": {"version": 2}, "requests": [request | {"clock_id": "client"}], "attempts": [attempt],
               "offers": [request | {"clock_id": "client", "offered_ns": 0}],
               "uploads": [{"attempt_id": "submit", "sent_ns": elapsed_ns}]}
    outcomes = {"submit": {"ended_ns": elapsed_ns}}
    assert _first_upload_timing(journal, {"one": attempt}, outcomes, 1, 62_500, unit_ns=1000) == (maximum_us, misses)
    assert _first_upload_timing(journal, {"one": attempt}, outcomes, 1, 63) == (63, 0)

    profile = {"sha256": "a" * 64, "scheduled_requests": 1, "max_first_upload_delay_us": 62_500}
    failure = {"report_sha256": "b" * 64, "first_upload_overage": {
        "workload_profile_sha256": profile["sha256"], "completed_requests": 1,
        "late_requests": misses, "maximum_delay_us": maximum_us,
    }}
    summary = public_first_upload_overage(failure, {"client_workload_profile": profile})
    assert summary == ({"completed_requests": 1, "late_requests": 1,
                        "maximum_delay_ms": 62.501, "budget_ms": 62.5} if misses else None)


def test_registered_offer_schedule_binds_every_number_and_partition():
    offers = [{"request_id": f"cutover-{slot:03d}", "clock_id": f"shard-{slot % 2}",
               "offered_ns": 9_000_000_000 + slot * 62_500_000} for slot in range(5)]
    def matches(rows):
        return matches_offer_schedule(rows, 5, interval_us=62_500, clients=2)

    assert matches(offers[::-1])
    assert not matches(offers[:-1] + [offers[0]])
    assert not matches(offers[:-1] + [offers[-1] | {"offered_ns": offers[-1]["offered_ns"] + 1}])
    assert not matches(offers[:-1] + [offers[-1] | {"request_id": "cutover-0004"}])
    assert not matches(offers[:-1] + [offers[-1] | {"clock_id": "shard-1"}])
    assert not matches([row | {"clock_id": "shard-0"} for row in offers])


def test_governed_timing_summary_requires_the_verified_slot_count():
    profile = {"sha256": "a" * 64, "scheduled_requests": 2, "max_first_upload_delay_us": 62_500,
               "offer_schedule": {"interval_us": 62_500, "client_processes": 2}}
    availability = {"client_workload_profile": profile, "latency_budget_ref": "fixed-rate",
                    "max_client_completion_wait_ms": 15_000, "max_write_admission_pause_ms": 5_000}
    observation = {"method": CLIENT_COMPLETION_METHOD, "latency_budget_ref": "fixed-rate", "report_sha256": "b" * 64,
                   "scheduled": 2, "first_attempt_accepted": 2, "client_confirmed": 2, "database_reconciled": 2,
                   "maximum_completion_ms": 200, "write_admission_pause_ms": 5,
                   "workload_profile_sha256": profile["sha256"], "maximum_first_upload_delay_us": 62_500}
    assert not _within_client_completion_budget(observation, availability)
    assert not _within_client_completion_budget(observation | {"verified_offer_slots": True}, availability)
    assert _within_client_completion_budget(observation | {"verified_offer_slots": 2}, availability)
    late = {"workload_profile_sha256": profile["sha256"], "completed_requests": 2,
            "maximum_delay_us": 62_501, "late_requests": 1}
    failure = {"report_sha256": "b" * 64, "first_upload_overage": late}
    assert public_first_upload_overage(failure, availability) is None
    assert public_first_upload_overage(failure | {"first_upload_overage": late | {"verified_offer_slots": 2}}, availability)


INTENT = OrderIntent("request-1", "customer-1", "key-1", "12.50")
RECEIPT = {"order_id": 100, "customer": "customer-1", "idempotency_key": "key-1",
           "amount": "12.50", "result": "confirmed"}
ORDER = dict(RECEIPT, work_items=1, done_items=1)


@pytest.fixture
def journal(tmp_path):
    j = RequestJournal.create(tmp_path / "requests.sqlite", run_id="run-1", tenant_id="tenant-1",
                              profile_digest="a" * 64)
    yield j
    j.close()


def observation(journal, rows=None, *, complete=True):
    return {"scope": dict(journal.scope), "complete": complete,
            "orders": deepcopy([ORDER] if rows is None else rows)}


def success(journal, *, kind="submit"):
    journal.request(INTENT)
    a = journal.begin(INTENT.request_id, kind=kind)
    journal.finish(a, status=201 if kind == "submit" else 200, receipt=RECEIPT)


def test_records_survive_reopening_and_do_not_overwrite_intent(journal):
    success(journal)
    path = journal.path
    reopened = RequestJournal(path)
    try:
        assert reopened.snapshot() == journal.snapshot()
        with pytest.raises(ValueError, match="another intent"):
            reopened.request(OrderIntent("request-1", "customer-1", "key-1", "50"))
        with pytest.raises(FileExistsError):
            RequestJournal.create(path, run_id="run-1", tenant_id="tenant-1", profile_digest="a" * 64)
    finally:
        reopened.close()


def test_journal_is_append_only_and_does_not_follow_symlinks(journal, tmp_path):
    success(journal)
    with pytest.raises(sqlite3.IntegrityError, match="append only"):
        journal.db.execute("DELETE FROM outcomes")
    journal.db.rollback()
    alias = tmp_path / "alias"
    alias.symlink_to(journal.path)
    with pytest.raises(ValueError, match="regular"):
        RequestJournal(alias)


def test_lookup_batch_rolls_back_on_missing_intent_or_wrong_attempt_kind(journal):
    journal.request(INTENT)
    submit = journal.begin(INTENT.request_id)
    with pytest.raises(ValueError, match="Intent must be persisted"):
        journal.begin_lookups((INTENT.request_id, "absent"))
    assert [row["attempt_id"] for row in journal.snapshot()["attempts"]] == [submit]
    lookup, = journal.begin_lookups((INTENT.request_id,))
    with pytest.raises(ValueError, match="Only lookup attempts"):
        journal.finish_lookups([(lookup, {"status": 200}), (submit, {"status": 200})])
    assert journal.snapshot()["outcomes"] == []
    journal.finish_lookups([(lookup, {"status": 200})])
    assert [row["attempt_id"] for row in journal.snapshot()["outcomes"]] == [lookup]


def test_full_lookup_batch_uses_one_read_per_transaction_and_preserves_receipt_binding(journal):
    intents = [OrderIntent(f"order-{index:02d}", "customer", f"key-{index:02d}", "12.50")
               for index in reversed(range(MAX_STATUS_IDS))]
    for intent in intents:
        journal.request(intent)
        journal.begin(intent.request_id)

    reads = []
    journal.db.set_trace_callback(lambda statement: reads.append(statement) if statement.startswith("SELECT") else None)
    try:
        lookups = journal.begin_lookups(tuple(intent.request_id for intent in intents))
        assert len(reads) == 1
        reads.clear()
        receipts = [dict(RECEIPT, order_id=index, customer=intent.customer, idempotency_key=intent.idempotency_key)
                    for index, intent in enumerate(intents, start=1)]
        misbound = receipts.copy()
        misbound[-1] = receipts[0]
        with pytest.raises(ValueError, match="Receipt does not match"):
            journal.finish_lookups([(attempt, {"status": 200, "receipt": receipt})
                                    for attempt, receipt in zip(lookups, misbound, strict=True)])
        assert len(reads) == 1
        assert journal.db.execute("SELECT count(*) FROM outcomes").fetchone()[0] == 0
        reads.clear()

        journal.finish_lookups([(attempt, {"status": 200, "receipt": receipt})
                                for attempt, receipt in zip(lookups, receipts, strict=True)])
        assert len(reads) == 1
    finally:
        journal.db.set_trace_callback(None)
    report = journal.snapshot()
    assert [row["request_id"] for row in report["attempts"] if row["kind"] == "lookup"] == [
        intent.request_id for intent in intents
    ]
    assert [row["receipt"] for row in report["outcomes"]] == receipts


@pytest.mark.parametrize("value", [True, 12.5, "NaN", "Infinity", "-1", "0", "1.001", "1e2", "01", "9" * 20])
def test_invalid_money_is_not_coerced(value):
    with pytest.raises(ValueError):
        OrderIntent("r", "c", "k", value)


def test_the_same_business_key_cannot_change_amount(journal):
    journal.request(INTENT)
    with pytest.raises(ValueError, match="another amount"):
        journal.request(OrderIntent("another-request", "customer-1", "key-1", "13"))


def test_normal_receipt_matches_independent_business_result(journal):
    success(journal)
    report = reconcile(journal.snapshot(), observation(journal))
    assert report["data_integrity"] == "SATISFIED"
    assert report["requests"][0]["resolution"] == "CONFIRMED"
    assert report["requests"][0]["total_completion_ms"] >= 0
    assert report["qualification_issued"] is False
    assert report["authorizes_execution"] is False
    assert report["service_continuity"] == "NOT_QUALIFIED"


def test_durable_admission_and_final_readback_must_bind_the_same_id(journal):
    acceptance = "a" * 32
    accepted = {"acceptance_id": acceptance, "customer": INTENT.customer, "idempotency_key": INTENT.idempotency_key,
                "state": "accepted", "expires_at": "2026-12-15T03:00:00Z"}
    seen = []

    def replies(request):
        seen.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(202, json=accepted, headers={"Location": "/order-intake/" + acceptance})
        if len(seen) == 2:
            return httpx.Response(200, json=accepted)
        return httpx.Response(200, json=accepted | {"state": "confirmed", "receipt": RECEIPT, "served_by": "target"})

    with httpx.Client(transport=httpx.MockTransport(replies)) as transport:
        client = OrderHttpClient("http://localhost", bearer_token="fixture-token", journal=journal,
                                 client=transport, durable_intake=True)
        assert client.submit(INTENT) == 202
        assert client.lookup(INTENT) == 200
        pending = reconcile(journal.snapshot(), observation(journal))
        assert pending["requests"][0]["resolution"] == "UNRESOLVED_COMMIT"
        assert client.lookup(INTENT) == 200
    inquiry = ("GET", "/order-intake/" + acceptance)
    assert seen == [("POST", "/order-intake"), inquiry, inquiry]
    snapshot = journal.snapshot()
    assert reconcile(snapshot, observation(journal))["counts"]["confirmed_requests"] == 1
    for replacement in (snapshot["outcomes"][-1]["receipt"] | {"acceptance_id": "b" * 32}, RECEIPT):
        tampered = deepcopy(snapshot)
        tampered["outcomes"][-1]["receipt"] = replacement
        assert reconcile(tampered, observation(journal))["requests"][0]["violations"] == ["DURABLE_ACCEPTANCE_MISMATCH"]


def test_durable_client_does_not_reinterpret_a_different_location_as_admission(journal):
    accepted = {"acceptance_id": "a" * 32, "customer": INTENT.customer, "idempotency_key": INTENT.idempotency_key,
                "state": "accepted", "expires_at": "2026-12-15T03:00:00Z"}
    request = httpx.MockTransport(lambda _: httpx.Response(202, json=accepted,
                                  headers={"Location": "https://other.invalid/order-intake/" + "a" * 32}))
    with httpx.Client(transport=request) as transport:
        client = OrderHttpClient("http://localhost", bearer_token="fixture-token", journal=journal,
                                 client=transport, durable_intake=True)
        assert client.submit(INTENT) == 202
        with pytest.raises(ValueError, match="One observed durable submission receipt"):
            client.lookup(INTENT)
    outcome, = journal.snapshot()["outcomes"]
    assert outcome["error"] == "invalid_receipt" and outcome["receipt"] is None


@pytest.mark.parametrize("change,reason", [
    (lambda rows: rows.clear(), "ACKNOWLEDGED_RESULT_MISSING"),
    (lambda rows: rows.append(dict(rows[0])), "DUPLICATE_BUSINESS_RESULT"),
    (lambda rows: rows[0].update(amount="100"), "BUSINESS_RESULT_MISMATCH"),
    (lambda rows: rows[0].update(amount="12.501"), "BUSINESS_RESULT_MISMATCH"),
    (lambda rows: rows[0].update(work_items=2), "BUSINESS_EFFECT_MISMATCH"),
    (lambda rows: rows[0].update(done_items=0), "BUSINESS_EFFECT_MISMATCH"),
    (lambda rows: rows[0].update(result=None), "BUSINESS_RESULT_MISMATCH"),
    (lambda rows: rows[0].update(order_id=101), "RECEIPT_ORDER_MISMATCH"),
])
def test_missing_duplicate_or_changed_result_is_detected(journal, change, reason):
    success(journal)
    observed = observation(journal)
    change(observed["orders"])
    report = reconcile(journal.snapshot(), observed)
    assert report["data_integrity"] == "VIOLATION"
    assert reason in report["requests"][0]["violations"]


def test_commit_without_response_stays_unresolved_until_client_lookup(journal):
    journal.request(INTENT)
    journal.finish(journal.begin(INTENT.request_id), error="transport_error")
    report = reconcile(journal.snapshot(), observation(journal))
    assert report["requests"][0]["resolution"] == "UNRESOLVED_COMMIT"
    assert report["counts"]["transport_error_attempts"] == 1
    success(journal, kind="lookup")
    report = reconcile(journal.snapshot(), observation(journal))
    assert report["requests"][0]["resolution"] == "CONFIRMED"
    assert report["counts"]["successful_submission_responses"] == 0
    assert report["counts"]["transport_error_attempts"] == 1


def test_retry_preserves_first_error_and_full_completion_time(tmp_path):
    clock_value = [1_000_000]
    journal = RequestJournal.create(tmp_path / "j", run_id="r", tenant_id="t", profile_digest="a" * 64,
                                    clock=lambda: clock_value[0])
    try:
        journal.request(INTENT)
        first = journal.begin(INTENT.request_id)
        clock_value[0] += 5_000_000
        journal.finish(first, status=503)
        clock_value[0] += 100_000_000
        second = journal.begin(INTENT.request_id)
        clock_value[0] += 2_000_000
        journal.finish(second, status=201, receipt=RECEIPT)
        report = reconcile(journal.snapshot(), observation(journal))
        assert report["counts"]["submission_attempts"] == 2
        assert report["counts"]["http_error_attempts"] == 1
        assert report["requests"][0]["total_completion_ms"] == 107
    finally:
        journal.close()


def test_process_restart_does_not_invent_a_cross_clock_duration(journal):
    journal.request(INTENT)
    journal.begin(INTENT.request_id)  # crash before receiving or journalling the reply
    reopened = RequestJournal(journal.path)
    try:
        success(reopened, kind="lookup")
        report = reconcile(reopened.snapshot(), observation(reopened))
        assert report["requests"][0]["resolution"] == "CONFIRMED"
        assert report["requests"][0]["total_completion_ms"] is None
        assert report["counts"]["unfinished_attempts"] == 1
    finally:
        reopened.close()


def test_incomplete_observation_does_not_turn_missing_data_into_a_verdict(journal):
    success(journal)
    report = reconcile(journal.snapshot(), observation(journal, [], complete=False))
    assert report["data_integrity"] == "UNKNOWN"
    assert report["requests"][0]["resolution"] == "UNKNOWN"


def test_empty_run_does_not_pass(journal):
    report = reconcile(journal.snapshot(), observation(journal, []))
    assert report["data_integrity"] == "UNKNOWN"


@pytest.mark.parametrize("field", ["tenant_id", "run_id", "profile_digest"])
def test_another_scope_is_rejected(journal, field):
    success(journal)
    observed = observation(journal)
    observed["scope"][field] = "other"
    with pytest.raises(ValueError, match="exact run"):
        reconcile(journal.snapshot(), observed)


def test_a_second_customer_cannot_be_used_as_a_receipt(journal):
    journal.request(INTENT)
    a = journal.begin(INTENT.request_id)
    with pytest.raises(ValueError, match="Receipt"):
        journal.finish(a, status=200, receipt=dict(RECEIPT, customer="other"))
    journal.finish(a, status=200, error="invalid_receipt")
    assert reconcile(journal.snapshot(), observation(journal))["data_integrity"] == "VIOLATION"


def test_duplicate_outcomes_are_not_last_writer_wins(journal):
    success(journal)
    snapshot = journal.snapshot()
    snapshot["outcomes"].append(dict(snapshot["outcomes"][0]))
    with pytest.raises(ValueError, match="Duplicate outcomes"):
        reconcile(snapshot, observation(journal))


def test_a_timeout_can_have_committed_and_never_leaks_its_error(journal):
    def transport(request):
        assert len(journal.snapshot()["attempts"]) == 1  # durably saved before sending
        raise httpx.ReadTimeout("password=secret-at-private-host", request=request)
    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        sender = OrderHttpClient("https://orders.example", bearer_token="secret-token", journal=journal,
                                 client=client)
        assert sender.submit(INTENT) is None
    serialized = json.dumps(journal.snapshot())
    assert "secret" not in serialized and "private-host" not in serialized
    assert reconcile(journal.snapshot(), observation(journal))["requests"][0]["resolution"] == "UNRESOLVED_COMMIT"


@pytest.mark.parametrize("exclusive_wal", [False, True])
@pytest.mark.parametrize("pre_recorded", [False, True])
def test_first_offered_attempt_is_atomic_and_durable(tmp_path, exclusive_wal, pre_recorded):
    clock = [1_000_000]
    journal = RequestJournal.create(tmp_path / "offered.sqlite", run_id="r", tenant_id="t",
                                    profile_digest="a" * 64, clock=lambda: clock[0], capture_uploads=True,
                                    exclusive_wal=exclusive_wal)
    try:
        for query in ("SELECT 1 FROM attempts WHERE request_id=? AND kind='submit' LIMIT 1",
                      """SELECT request_id FROM requests WHERE request_id=?
                         AND NOT EXISTS (SELECT 1 FROM attempts WHERE request_id=requests.request_id)"""):
            details = [row[3] for row in journal.db.execute("EXPLAIN QUERY PLAN " + query, (INTENT.request_id,))]
            assert any("SEARCH attempts USING COVERING INDEX attempts_by_request_kind" in detail for detail in details)
        with pytest.raises(ValueError, match="must follow its registered offer"):
            journal.begin_offered(INTENT, offered_ns=2_000_000)
        snapshot = journal.snapshot()
        assert not (snapshot["requests"] or snapshot["offers"] or snapshot["attempts"])
        clock[0] = 3_000_000
        if pre_recorded:
            journal.request(INTENT)
        clock[0] = 4_000_000
        statements = []
        journal.db.set_trace_callback(statements.append)
        attempt = journal.begin_offered(INTENT, offered_ns=2_000_000)
        assert statements.count("COMMIT") == 1
        assert not any(statement.startswith(("SELECT clock_id,created_ns FROM requests",
                                             "SELECT clock_id,offered_ns FROM offers")) for statement in statements)
        prechecks = ("SELECT customer,idempotency_key,amount,clock_id,created_ns FROM requests",
                     "SELECT amount FROM requests WHERE customer=")
        assert any(statement.startswith(prechecks) for statement in statements) == pre_recorded
        with pytest.raises(ValueError, match="only be recorded once"):
            journal.begin_offered(INTENT, offered_ns=2_000_000)
        assert journal.db.execute("PRAGMA synchronous").fetchone()[0] == 2
        assert journal.db.execute("PRAGMA journal_mode").fetchone()[0] == ("wal" if exclusive_wal else "delete")
        if exclusive_wal:
            with closing(sqlite3.connect(journal.path, timeout=0)) as concurrent:
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    concurrent.execute("SELECT count(*) FROM requests").fetchone()
    finally:
        journal.close()
    reopened = RequestJournal(journal.path, read_only=True)
    try:
        snapshot = reopened.snapshot()
        assert len(snapshot["requests"]) == len(snapshot["offers"]) == len(snapshot["attempts"]) == 1
        assert snapshot["attempts"][0]["attempt_id"] == attempt and not snapshot["outcomes"]
        assert snapshot["requests"][0]["created_ns"] == (3_000_000 if pre_recorded else 4_000_000)
        assert snapshot["attempts"][0]["started_ns"] == 4_000_000
    finally:
        reopened.close()


@pytest.mark.parametrize(("conflict", "reason"), [
    (OrderIntent("request-1", "customer-1", "key-1", "50"), "another intent"),
    (OrderIntent("request-2", "customer-1", "key-1", "50"), "another amount"),
    (OrderIntent("request-2", "customer-1", "key-1", "12.50"), "another logical request"),
])
def test_conflicting_first_offer_leaves_the_existing_intent_unchanged(tmp_path, conflict, reason):
    path = tmp_path / "offered.sqlite"
    with closing(RequestJournal.create(path, run_id="r", tenant_id="t", profile_digest="a" * 64,
                                       capture_uploads=True)) as journal:
        journal.request(INTENT)
        before = journal.snapshot()
        with pytest.raises(ValueError, match=reason):
            journal.begin_offered(conflict, offered_ns=0)
        assert journal.snapshot() == before
        journal.begin_offered(INTENT, offered_ns=0)
        assert len(journal.snapshot()["attempts"]) == 1


@pytest.mark.parametrize("defer_checkpoint", [False, True])
@pytest.mark.parametrize("page_bytes", [None, 1024, 4096])
def test_interrupted_exclusive_wal_is_not_signed_before_recovery(tmp_path, defer_checkpoint, page_bytes):
    from sova.domain.contracts import ContractError
    from sova.qualification.client_completion_runtime import snapshot_journals

    tmp_path.chmod(0o700)
    path = tmp_path / "interrupted.sqlite"
    writer = """
import os
import sys
from time import monotonic_ns
from sova.qualification.requests import OrderIntent, RequestJournal, wal_checkpoint_pages
journal_page = int(sys.argv[3]) or None
journal = RequestJournal.create(sys.argv[1], run_id="r", tenant_id="t", profile_digest="a" * 64,
                                capture_uploads=True, exclusive_wal=True, defer_wal_checkpoint=sys.argv[2] == "True",
                                wal_page_bytes=journal_page)
journal.begin_offered(OrderIntent("r", "c", "i", "12.34"), offered_ns=monotonic_ns())
state = journal.wal_checkpoint_state()
assert state["synchronous"] == 2
if journal_page is not None:
    assert state["page_bytes"] == journal_page
assert state["wal_bytes"] > 32 and (state["wal_bytes"] - 32) % (state["page_bytes"] + 24) == 0
if sys.argv[2] == "True":
    assert state["checkpoint_pages"] == wal_checkpoint_pages(state["page_bytes"])
os._exit(0)
"""
    source = Path(__file__).resolve().parents[2] / "src"
    subprocess.run([sys.executable, "-c", writer, str(path), str(defer_checkpoint), str(page_bytes or 0)],
                   check=True, timeout=10, env=os.environ | {"PYTHONPATH": str(source)})
    assert path.with_name(path.name + "-wal").is_file()
    with pytest.raises(ContractError, match="sealed as a standalone SQLite database"):
        snapshot_journals([path])
    with closing(sqlite3.connect(path)) as recovery:
        assert recovery.execute("SELECT count(*) FROM attempts").fetchone() == (1,)
        if page_bytes is not None:
            assert recovery.execute("PRAGMA page_size").fetchone() == (page_bytes,)
        assert recovery.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
    snapshot = snapshot_journals([path])
    assert len(snapshot["requests"]) == len(snapshot["offers"]) == len(snapshot["attempts"]) == 1
    assert not snapshot["outcomes"]


def test_checkpoint_option_requires_exclusive_wal_before_creating_a_file(tmp_path):
    path = tmp_path / "requests.sqlite"
    with pytest.raises(ValueError, match="dedicated WAL journal"):
        RequestJournal.create(path, run_id="r", tenant_id="t", profile_digest="a" * 64,
                              capture_uploads=True, defer_wal_checkpoint=True)
    assert not path.exists()


@pytest.mark.parametrize(("exclusive_wal", "page_bytes"), [(False, 1024), (True, 1025), (True, True)])
def test_page_size_option_rejects_incompatible_journal_before_creating_a_file(tmp_path, exclusive_wal, page_bytes):
    path = tmp_path / "requests.sqlite"
    with pytest.raises(ValueError, match="page size requires a new dedicated WAL journal"):
        RequestJournal.create(path, run_id="r", tenant_id="t", profile_digest="a" * 64,
                              capture_uploads=True, exclusive_wal=exclusive_wal, wal_page_bytes=page_bytes)
    assert not path.exists()


def test_upload_journal_keeps_the_registered_offer_and_transport_event(tmp_path):
    clock = [1_000_000]
    journal = RequestJournal.create(tmp_path / "uploads.sqlite", run_id="r", tenant_id="t", profile_digest="a" * 64,
                                    clock=lambda: clock[0], capture_uploads=True)
    try:
        with pytest.raises(ValueError, match="must follow its registered offer"):
            journal.request(INTENT)
            journal.begin(INTENT.request_id)
        journal.record_offer(INTENT, offered_ns=2_000_000)
        with pytest.raises(ValueError, match="only be recorded once"):
            journal.record_offer(INTENT, offered_ns=1_000_000)
        with pytest.raises(ValueError, match="must follow its registered offer"):
            journal.begin(INTENT.request_id)
        clock[0] = 3_000_000

        def response(request):
            trace = request.extensions["trace"]
            clock[0] = 5_000_000
            trace("http11.send_request_body.complete", {"ignored": "arbitrary"})
            clock[0] = 7_000_000
            return httpx.Response(201, json=RECEIPT)

        with httpx.Client(transport=httpx.MockTransport(response)) as transport:
            sender = OrderHttpClient("https://orders.example", bearer_token="fixture", journal=journal, client=transport)
            assert sender.submit(INTENT) == 201
        snapshot = journal.snapshot()
        assert snapshot["offers"] == [{"request_id": INTENT.request_id, "clock_id": journal.clock_id, "offered_ns": 2_000_000}]
        assert snapshot["uploads"] == [{"attempt_id": snapshot["attempts"][0]["attempt_id"], "sent_ns": 5_000_000}]
        assert snapshot["outcomes"][0]["ended_ns"] == 7_000_000
        with pytest.raises(sqlite3.IntegrityError, match="append only"):
            journal.db.execute("UPDATE uploads SET sent_ns=0")
        journal.db.rollback()
        assert reconcile(snapshot, observation(journal))["counts"]["confirmed_requests"] == 1
    finally:
        journal.close()
    reopened = RequestJournal(journal.path)
    try:
        assert reopened.snapshot() == snapshot
        with pytest.raises(ValueError, match="original clock domain"):
            reopened.begin(INTENT.request_id)
    finally:
        reopened.close()


@pytest.mark.parametrize("origin", ["http://10.0.0.1", "https://u:p@example.com", "https://example.com?token=x",
                                   "https://example.com/path", "file:///tmp/order"])
def test_plaintext_remote_or_credential_origins_are_rejected(journal, origin):
    with pytest.raises(ValueError):
        OrderHttpClient(origin, bearer_token="token", journal=journal)


@pytest.mark.parametrize("body", [b"not json", b"x" * 20000, b'{}'])
def test_broken_success_receipts_are_recorded_as_violations(journal, body):
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body))) as client:
        sender = OrderHttpClient("https://orders.example", bearer_token="token", journal=journal, client=client)
        assert sender.submit(INTENT) == 200
    assert reconcile(journal.snapshot(), observation(journal))["data_integrity"] == "VIOLATION"


def test_redirects_are_never_followed(journal):
    calls = []
    def transport(request):
        calls.append(str(request.url))
        return httpx.Response(307, headers={"location": "https://other.example"})
    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        sender = OrderHttpClient("https://orders.example", bearer_token="token", journal=journal, client=client)
        assert sender.submit(INTENT) == 307
    assert calls == ["https://orders.example/orders"]


def test_lookup_alone_cannot_confirm_an_order_from_before_the_run(journal):
    with pytest.raises(ValueError, match="Intent must be persisted"):
        journal.begin(INTENT.request_id, kind="lookup")
    journal.request(INTENT)
    with pytest.raises(ValueError, match="previously recorded"):
        journal.begin(INTENT.request_id, kind="lookup")
    recorded = journal.snapshot()
    assert recorded["attempts"] == []
    report = reconcile(recorded, observation(journal, []))
    assert report["data_integrity"] == "UNKNOWN"


def test_clock_regression_cannot_hide_waiting_between_retries(tmp_path):
    clock = [1000]
    j = RequestJournal.create(tmp_path / "j", run_id="r", tenant_id="t", profile_digest="a" * 64,
                              clock=lambda: clock[0])
    try:
        j.request(INTENT)
        a = j.begin(INTENT.request_id)
        clock[0] = 2000
        j.finish(a, status=503)
        clock[0] = 1500  # still after intent, but before the previous reply
        with pytest.raises(ValueError, match="regressed"):
            j.begin(INTENT.request_id)
    finally:
        j.close()


@pytest.mark.parametrize("field", ["work_items", "done_items"])
def test_boolean_counts_do_not_prove_one_business_effect(journal, field):
    success(journal)
    observed = observation(journal)
    observed["orders"][0][field] = True
    assert reconcile(journal.snapshot(), observed)["data_integrity"] == "VIOLATION"


@pytest.mark.parametrize("status,error", [(200, "transport_error"), (503, "invalid_receipt"), (None, None)])
def test_inconsistent_outcomes_are_not_persisted(journal, status, error):
    journal.request(INTENT)
    a = journal.begin(INTENT.request_id)
    with pytest.raises(ValueError):
        journal.finish(a, status=status, error=error)
    assert journal.snapshot()["outcomes"] == []


@pytest.mark.parametrize("rows,expected", [([ORDER], 0), ([], 2)])
def test_cli_reports_measurement_and_never_issues_qualification(journal, tmp_path, capsys, rows, expected):
    success(journal)
    path = tmp_path / "observed.json"
    path.write_text(json.dumps(observation(journal, rows)))
    assert main(["reconcile", "--journal", str(journal.path), "--observation", str(path)]) == expected
    result = json.loads(capsys.readouterr().out)
    assert result["service_continuity"] == "NOT_QUALIFIED"
    assert result["qualification_issued"] is False


def test_cli_rejects_duplicate_keys_without_disclosing_input(journal, tmp_path, capsys):
    path = tmp_path / "observed.json"
    path.write_text('{"private-value": 1, "private-value": 2}')
    assert main(["reconcile", "--journal", str(journal.path), "--observation", str(path)]) == 2
    output = capsys.readouterr()
    assert not output.out
    assert "private-value" not in output.err
    assert str(path) not in output.err


def test_an_alias_request_id_does_not_inflate_completed_business(journal):
    journal.request(INTENT)
    with pytest.raises(ValueError, match="another logical request"):
        journal.request(OrderIntent("alias", "customer-1", "key-1", "12.50"))
    assert len(journal.snapshot()["requests"]) == 1


def test_the_same_key_in_another_customer_is_a_different_business(journal):
    journal.request(INTENT)
    journal.request(OrderIntent("second-customer", "customer-2", "key-1", "12.50"))
    assert len(journal.snapshot()["requests"]) == 2


def test_observation_version_is_not_coerced_from_boolean(journal):
    success(journal)
    observed = observation(journal)
    observed["scope"]["version"] = True
    with pytest.raises(ValueError, match="exact run"):
        reconcile(journal.snapshot(), observed)


def test_cli_unresolved_commit_is_nonzero_even_when_the_data_exists(journal, tmp_path, capsys):
    journal.request(INTENT)
    journal.finish(journal.begin(INTENT.request_id), error="transport_error")
    path = tmp_path / "observed.json"
    path.write_text(json.dumps(observation(journal)))
    assert main(["reconcile", "--journal", str(journal.path), "--observation", str(path)]) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["data_integrity"] == "SATISFIED"
    assert report["requests"][0]["resolution"] == "UNRESOLVED_COMMIT"
