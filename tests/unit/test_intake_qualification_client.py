"""Keep HTTP attempt counts independent from pending-order waiters."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
import qualification_linux_intake as linux_intake

from qualification_intake_client import (
    OFFERS_PER_CALLBACK_LIMIT,
    launch_offered_slots,
    linux_cpu_cgroup,
    linux_cpu_counters,
    observe_collection_windows,
    observe_intake,
    poll_status_batches,
    readback_first_uploads,
)


def test_intake_reads_linux_cpu_counters_from_owned_client(tmp_path):
    thread, group = (tmp_path / name for name in ("schedstat", "cpu.stat"))
    assert linux_cpu_counters(thread=thread, group=group) == {}
    thread.write_text("1001 203 14\n")
    group.write_text("usage_usec 1213\nnr_periods 20\nnr_throttled 3\nthrottled_usec 21\n")
    assert linux_cpu_counters(thread=thread, group=group) == {
        "event_loop_run_ns": 1001, "event_loop_wait_ns": 203, "event_loop_scheduling_periods": 14,
        "cgroup_usage_us": 1213, "cgroup_throttled_periods": 3, "cgroup_throttled_us": 21,
    }
    thread.write_text("malformed counters\n")
    group.write_text("usage_usec -1213\nnr_throttled 3\nthrottled_usec unknown\n")
    assert linux_cpu_counters(thread=thread, group=group) == {"cgroup_throttled_periods": 3}


def test_collection_overlap_is_clipped_and_eviction_is_unavailable(monkeypatch):
    import qualification_intake_client

    hooks = SimpleNamespace(callbacks=[])
    monkeypatch.setattr(qualification_intake_client, "gc", hooks)
    clock = iter([2_000_000, 4_000_000, 6_000_000, 9_000_000, 11_000_000, 13_000_000])
    with observe_collection_windows(clock=lambda: next(clock), limit=2) as overlap:
        callback, = hooks.callbacks
        callback("stop", {})  # collection started before registration
        for _ in range(2):
            callback("start", {})
            callback("stop", {})
        assert overlap(3_000_000, 8_000_000) == 3
        callback("start", {})
        callback("stop", {})
        assert overlap(3_000_000, 8_000_000) is None
        assert overlap(4_000_000, 12_000_000) == 4
        assert overlap(9_000_000, 11_000_000) == 0
    assert hooks.callbacks == []


@pytest.mark.parametrize(("text", "relative"), [
    ("0::/\n", "cpu.stat"), ("0::/user.slice/run.scope\n", "user.slice/run.scope/cpu.stat"),
    ("0::/../host\n", None), ("2:cpu:/test\n", None),
])
def test_intake_selects_only_its_unified_linux_cgroup(tmp_path, text, relative):
    membership = tmp_path / "cgroup"
    membership.write_text(text)
    assert linux_cpu_cgroup(membership=membership, root=tmp_path) == (tmp_path / relative if relative else None)


@pytest.mark.parametrize("last, message", [((5, 40_000), None), ((70_000_000, 80_000_000), "no common offset"),
                                          ((0, 40_000_000), "uncertainty exceeds 30 ms")])
def test_linux_clock_calibration_keeps_all_samples_and_never_expands_the_bound(tmp_path, monkeypatch, last, message):
    requested = []

    def sample(directory, shard, phase, probe, phase_deadline):
        assert directory == tmp_path and (shard, phase) == (0, "before")
        assert phase_deadline > linux_intake.time.monotonic_ns()
        requested.append(probe)
        return (0, 40_000_000) if probe < 5 else last

    monkeypatch.setattr(linux_intake, "_clock_sample", sample)
    if message:
        with pytest.raises(RuntimeError, match=message):
            linux_intake.client_clock_offsets(tmp_path, 1, "before")
        assert len(requested) == (6 if message == "no common offset" else 12)
    else:
        assert linux_intake.client_clock_offsets(tmp_path, 1, "before") == [last]
        assert requested == list(range(6))


def test_offered_slots_use_absolute_shard_times_while_first_request_is_pending():
    async def exercise():
        loop = asyncio.get_running_loop()
        release = asyncio.Event()
        rows = []
        start = loop.time() + .01
        slots = range(1, 7, 2)

        async def submit(number, due, awake):
            rows.append((number, due, awake, loop.time()))
            if number == 1:
                await release.wait()
            elif number == 5:
                release.set()

        async with asyncio.timeout(2), asyncio.TaskGroup() as group:
            await launch_offered_slots(group, submit, slots, start=start, interval=.01)
        assert [row[0] for row in rows] == list(slots)
        assert all(due == start + number * .01 and due <= awake <= launched
                   for number, due, awake, launched in rows)

    asyncio.run(exercise())


def test_overdue_offers_dispatch_in_bounded_groups_without_rescheduling_slots():
    async def exercise():
        loop = asyncio.get_running_loop()
        start, interval = loop.time() - 10, 0.0625
        slots = range(2 * OFFERS_PER_CALLBACK_LIMIT + 2)
        batches, pending, launched = [], [], []

        def record_batch():
            batches.append(len(pending))
            pending.clear()

        class MeasuredTasks:
            def create_task(self, coroutine):
                if not pending:
                    loop.call_soon(record_batch)
                pending.append(None)
                tasks.create_task(coroutine)

        async def submit(number, due, awake):
            assert due == start + interval * number
            assert due <= awake <= loop.time()
            launched.append(number)

        async with asyncio.timeout(2), asyncio.TaskGroup() as tasks:
            await launch_offered_slots(MeasuredTasks(), submit, slots, start=start, interval=interval)
        assert launched == list(slots)
        assert batches == [OFFERS_PER_CALLBACK_LIMIT, OFFERS_PER_CALLBACK_LIMIT, 2]

    asyncio.run(exercise())


def test_first_upload_breakdown_uses_the_same_timestamp_as_the_journal(monkeypatch):
    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def post(self, url, *, extensions, **kwargs):
            trace = extensions["trace"]
            await trace("http11.send_request_headers.started", {})
            await trace("http11.send_request_body.complete", {})
            await trace("http11.send_request_body.complete", {})
            return httpx.Response(400, json={"error": "test refusal"})

    async def exercise():
        loop = asyncio.get_running_loop()
        clock_reads, recorded = [], []

        def timestamp():
            clock_reads.append(round(loop.time() * 1_000_000_000) + 10_000_000)
            return clock_reads[-1]

        journal = SimpleNamespace(begin_offered=lambda *args, **kwargs: "attempt", upload_timestamp=timestamp,
                                  finish=lambda attempt, **kwargs: recorded.append(kwargs["upload_sent_ns"]))
        timings, _ = await observe_intake("https://localhost", tls=True, headers={}, count=1, interval=.0625,
                                          accepted=lambda: None, confirmed=lambda order: None, journal=journal)
        timing = timings["cutover-000"]
        assert len(clock_reads) == 1 and recorded == clock_reads
        assert timing["first_upload_delay_ms"] == pytest.approx(
            timing["launch_delay_ms"] + timing["first_upload_from_launch_ms"], abs=.001, rel=0,
        )
        assert timing["first_upload_http_send_ms"] >= 9

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    asyncio.run(exercise())


def test_native_first_upload_readback_uses_exact_times_and_first_attempts():
    offers = [{"request_id": key, "clock_id": key, "offered_ns": 1_000_000} for key in ("on-time", "late")]
    attempts = [{"request_id": key, "clock_id": key, "started_ns": 2_000_000, "kind": "submit", "attempt_id": key}
                for key in ("on-time", "late")]
    attempts.append(attempts[1] | {"attempt_id": "retry", "started_ns": 64_000_000})
    uploads = [{"attempt_id": "late", "sent_ns": 63_500_001}, {"attempt_id": "on-time", "sent_ns": 63_500_000}]
    journal = {"offers": offers, "attempts": attempts, "uploads": uploads}
    assert readback_first_uploads(journal, count=2, interval_ns=62_500_000) == {
        "within_interval": 1, "maximum_delay_ns": 62_500_001,
    }
    with pytest.raises(ValueError, match="observed first upload"):
        readback_first_uploads(journal | {"uploads": [uploads[1], {"attempt_id": "retry", "sent_ns": 64_000_001}]},
                               count=2, interval_ns=62_500_000)
    with pytest.raises(ValueError, match="same clock"):
        readback_first_uploads(journal | {"offers": [offers[0] | {"clock_id": "another"}, offers[1]]},
                               count=2, interval_ns=62_500_000)


def test_batch_counts_one_dispatched_request_if_its_first_waiter_cancels():
    async def exercise():
        first, second = "a" * 32, "b" * 32
        started, release = asyncio.Event(), asyncio.Event()
        attempts = []
        body = {"orders": [{"acceptance_id": key, "customer": "buyer"} for key in (first, second)]}

        async def respond(request):
            assert json.loads(request.content) == {"acceptance_ids": [first, second]}
            started.set()
            await release.wait()
            return httpx.Response(200, json=body)

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False) as client:
            queue = asyncio.Queue()
            first_waiter, second_waiter = (asyncio.get_running_loop().create_future() for _ in range(2))
            queue.put_nowait((first, "first", first_waiter))
            queue.put_nowait((second, "second", second_waiter))
            poller = asyncio.create_task(poll_status_batches(
                queue, client, "https://intake.fixture", {"x-order-customer": "buyer"}, attempts.append,
            ))
            try:
                await asyncio.wait_for(started.wait(), timeout=2)
                assert attempts == ["first"]
                first_waiter.cancel()
                release.set()
                response, row = await asyncio.wait_for(second_waiter, timeout=2)
                assert response.status_code == 200 and row["acceptance_id"] == second
            finally:
                poller.cancel()
                await asyncio.gather(poller, return_exceptions=True)

    asyncio.run(exercise())
