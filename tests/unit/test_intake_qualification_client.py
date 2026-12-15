"""Keep HTTP attempt counts independent from pending-order waiters."""

import asyncio
import json

import httpx

from qualification_intake_client import launch_offered_slots, linux_cpu_counters, poll_status_batches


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
