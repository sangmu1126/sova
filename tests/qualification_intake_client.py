"""A fixed-rate HTTPS intake client, optionally isolated in its own process."""

import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack, ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from functools import partial
import gc
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
from platform import python_version
import re
import ssl
import sys
from threading import get_ident
import time

import httpx

from sova.qualification.http_orders import _intake_receipt
from sova.qualification.requests import MAX_STATUS_IDS, OrderIntent, RequestJournal


FIRST_ATTEMPT_EVENTS = {
    "sova.writer_transport.entered": "writer_transport_entered",
    "connection.connect_tcp.started": "tcp_started",
    "connection.connect_tcp.complete": "tcp_complete",
    "connection.start_tls.started": "tls_started",
    "connection.start_tls.complete": "tls_complete",
    "http11.send_request_headers.started": "headers_started",
    "http2.send_request_headers.started": "headers_started",
    "http11.send_request_headers.complete": "headers_complete",
    "http2.send_request_headers.complete": "headers_complete",
    "http11.send_request_body.started": "body_started",
    "http2.send_request_body.started": "body_started",
    "http11.send_request_body.complete": "body_complete",
    "http2.send_request_body.complete": "body_complete",
    "http11.receive_response_headers.started": "response_headers_started",
    "http2.receive_response_headers.started": "response_headers_started",
    "http11.receive_response_headers.complete": "response_headers_complete",
    "http2.receive_response_headers.complete": "response_headers_complete",
}

MISSED_UPLOAD_SAMPLE_LIMIT = 32


def retain_missed_uploads(timings, interval_ms):
    """Keep unobserved sends first, then the longest observed delays."""
    missed = [
        row for row in timings
        if row["first_upload_delay_ms"] is None or row["first_upload_delay_ms"] > interval_ms
    ]
    missed.sort(key=lambda row: (
        row["first_upload_delay_ms"] is not None,
        -(row["first_upload_delay_ms"] or 0),
        row["offered_slot"],
    ))
    return missed[:MISSED_UPLOAD_SAMPLE_LIMIT]


def elapsed_ms(start, end):
    return max(0, (end - start) * 1000) if start is not None and end is not None else None


class MeasuredWriterTransport(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request):
        if trace := request.extensions.get("trace"):
            await trace("sova.writer_transport.entered", {})
        return await super().handle_async_request(request)


@dataclass(slots=True)
class WriterSlotUse:
    released_at: float | None = None


@contextmanager
def observe_collection_windows(*, clock=time.monotonic_ns, limit=256):
    """Retain a bounded history of GC time on the registering thread."""
    windows = deque(maxlen=limit)
    thread = get_ident()
    started = None
    discarded_until = 0

    def record(phase, _info):
        nonlocal started, discarded_until
        if get_ident() != thread:
            return
        if phase == "start":
            started = clock()
        elif phase == "stop" and started is not None:
            finished = clock()
            if len(windows) == windows.maxlen:
                discarded_until = windows[0][1]
            windows.append((started, finished))
            started = None

    def overlap_ms(start_ns, end_ns):
        if start_ns < discarded_until:
            return None
        return sum(max(0, min(end_ns, stop) - max(start_ns, start)) for start, stop in windows) / 1_000_000

    gc.callbacks.append(record)
    try:
        yield overlap_ms
    finally:
        gc.callbacks.remove(record)


def readback_first_uploads(journal, *, count, interval_ns):
    """Rebuild native trial counts from observed first sends in the frozen journal."""
    offers = {row["request_id"]: row for row in journal["offers"]}
    uploads = {row["attempt_id"]: row["sent_ns"] for row in journal["uploads"]}
    first = {}
    for row in journal["attempts"]:
        if row["kind"] == "submit":
            first.setdefault(row["request_id"], row)
    if not (0 < count == len(offers) == len(uploads) == len(journal["offers"]) == len(journal["uploads"])
            and offers.keys() == first.keys() and uploads.keys() == {row["attempt_id"] for row in first.values()}):
        raise ValueError("Native timing requires one offer and observed first upload per order")
    delays = []
    for request_id, attempt in first.items():
        offer = offers[request_id]
        sent = uploads[attempt["attempt_id"]]
        if not (offer["clock_id"] == attempt["clock_id"] and 0 <= offer["offered_ns"] <= attempt["started_ns"] <= sent):
            raise ValueError("The native first upload must follow its recorded offer and attempt on the same clock")
        delays.append(sent - offer["offered_ns"])
    return {"within_interval": sum(delay <= interval_ns for delay in delays), "maximum_delay_ns": max(delays)}


def linux_cpu_cgroup(*, membership=Path("/proc/self/cgroup"), root=Path("/sys/fs/cgroup")):
    try:
        with membership.open() as source:
            groups = source.read(4096).splitlines()
    except OSError:
        return None
    for field in groups:
        if field.startswith("0::/"):
            group = PurePosixPath(field[3:])
            if group.root == "/" and ".." not in group.parts:
                return root.joinpath(*group.parts[1:], "cpu.stat")
    return None


def linux_thread_cpu_counters(thread=Path("/proc/thread-self/schedstat")):
    try:
        with thread.open() as source:
            fields = source.read(256).split()
        if len(fields) == 3 and all(re.fullmatch(r"[0-9]{1,20}", value) for value in fields):
            return dict(zip(("run_ns", "wait_ns", "scheduling_periods"), map(int, fields), strict=True))
    except OSError:
        pass
    return {}


def cpu_counter_delta(before, after):
    return {key: after[key] - value for key, value in before.items() if after.get(key, -1) >= value}


def linux_cpu_counters(*, thread=Path("/proc/thread-self/schedstat"), group=None):
    counters = {"event_loop_" + key: value for key, value in linux_thread_cpu_counters(thread).items()}
    group = linux_cpu_cgroup() if group is None else group
    if group is None:
        return counters
    try:
        with group.open() as source:
            lines = source.read(4096).splitlines()
        names = {"usage_usec": "cgroup_usage_us", "nr_throttled": "cgroup_throttled_periods",
                 "throttled_usec": "cgroup_throttled_us"}
        for line in lines:
            fields = line.split()
            if len(fields) == 2 and fields[0] in names and re.fullmatch(r"[0-9]{1,20}", fields[1]):
                counters[names[fields[0]]] = int(fields[1])
    except OSError:
        pass
    return counters


def retry_delay(response, default):
    value = response.headers.get("retry-after", "")
    return min(4, max(1, int(value))) if value.isascii() and value.isdecimal() and len(value) <= 2 else default


async def launch_offered_slots(tasks, submit, slots, *, start, interval, offer_dispatch=None):
    """Offer each registered slot on one absolute timer, independent of completions."""
    task_options = {} if offer_dispatch is None else {"eager_start": offer_dispatch == "eager"}
    loop = asyncio.get_running_loop()
    numbers = iter(slots)
    first = next(numbers, None)
    if first is None:
        return
    offered = loop.create_future()

    def offer(number, due):
        nonlocal timer
        if offered.done():
            return
        awake = loop.time()
        if awake < due:
            timer = loop.call_at(due, offer, number, due)
            return
        tasks.create_task(submit(number, due, awake), **task_options)
        following = next(numbers, None)
        if following is None:
            offered.set_result(None)
        else:
            next_due = start + interval * following
            timer = loop.call_at(next_due, offer, following, next_due)

    first_due = start + interval * first
    timer = loop.call_at(first_due, offer, first, first_due)
    try:
        await offered
    finally:
        timer.cancel()


@dataclass(frozen=True, slots=True)
class StatusLookup:
    acceptance: str
    order: str
    future: asyncio.Future
    intent: OrderIntent | None = None


def response_fields(kind, response, body, intent, acceptance=None):
    status = response.status_code if response is not None else None
    receipt, error = None, None
    if status is None:
        error = "transport_error"
    elif 200 <= status < 300:
        receipt = _intake_receipt(body, intent, status, kind, response.headers, acceptance)
        if receipt is None:
            error = "invalid_receipt"
    return {"status": status, "error": error, "receipt": receipt}


async def poll_status_batches(queue, reader, entry, headers, on_request, *, wait_ms=25,
                              journal=None, journal_call=None):
    while True:
        first = await queue.get()
        if first.future.done():
            continue
        group = [first]
        try:
            async with asyncio.timeout(wait_ms / 1000):
                while len(group) < MAX_STATUS_IDS:
                    pending = await queue.get()
                    if not pending.future.done():
                        group.append(pending)
        except TimeoutError:
            pass
        group = [lookup for lookup in group if not lookup.future.done()]
        if not group:
            continue
        keys = [lookup.acceptance for lookup in group]
        if journal is not None:
            attempts = await journal_call(journal.begin_lookups, tuple(lookup.order for lookup in group))
        response, orders = None, {}
        try:
            on_request(group[0].order, len(keys))
            response = await reader.post(entry + "/order-intake/status", headers=headers, json={"acceptance_ids": keys})
            if response.status_code == 200:
                body = response.json()
                items = body["orders"] if type(body) is dict and set(body) == {"orders"} else None
                if type(items) is not list or any(type(item) is not dict for item in items):
                    raise ValueError("Exact order status response required")
                orders = {item["acceptance_id"]: item for item in items}
                if (len(orders) != len(items) or orders.keys() - set(keys)
                        or any(item.get("customer") != headers["x-order-customer"] for item in items)):
                    raise ValueError("Unbound order status response")
        except (httpx.TransportError, KeyError, TypeError, ValueError):
            orders = {}
        if journal is not None:
            outcomes = [(attempt, response_fields("lookup", response, orders.get(lookup.acceptance),
                                                  lookup.intent, lookup.acceptance))
                        for attempt, lookup in zip(attempts, group, strict=True)]
            await journal_call(journal.finish_lookups, outcomes)
        for lookup in group:
            if not lookup.future.done():
                lookup.future.set_result((response, orders.get(lookup.acceptance)))


async def observe_intake(entry, *, tls, headers, count, interval, accepted, confirmed,
                         shard=0, client_count=1, synchronize_start=None, batch_status=False, prewarm_writer=False,
                         single_writer_connection=False, prewarm_writer_pool=False, status_start_delay_ms=0,
                         status_batch_wait_ms=None, journal=None, journal_worker=None, collection_overlap=None,
                         writer_keepalive_seconds=5, writer_slots=None, journal_collection_overlap=None, edge_protocol=None,
                         offer_dispatch=None):
    if offer_dispatch is not None and (
            offer_dispatch not in ("queued", "eager") or sys.version_info < (3, 14)
            or journal is None or journal_worker is None):
        raise ValueError("Explicit offer dispatch requires Python 3.14 or newer and a dedicated durable journal worker")
    dispatch_observation = ({"offer_dispatch": offer_dispatch, "client_python_version": python_version()}
                            if offer_dispatch is not None else {})
    if type(status_start_delay_ms) is not int or not 0 <= status_start_delay_ms <= 500:
        raise ValueError("Bounded initial status polling delay required")
    if status_batch_wait_ms is not None and (not batch_status or type(status_batch_wait_ms) is not int
                                             or not 1 <= status_batch_wait_ms <= 500):
        raise ValueError("A bounded status batching wait requires batched polling")
    if writer_slots is not None and (single_writer_connection or type(writer_slots) is not int
                                     or not 1 <= writer_slots <= 16 // client_count):
        raise ValueError("Writer slots must fit the client connection budget and select a single connection mode")
    if journal_collection_overlap is not None and (journal is None or journal_worker is None):
        raise ValueError("Journal scheduler sampling requires the dedicated journal worker")
    writer_connection_limit = writer_slots or (1 if single_writer_connection else 16 // client_count)
    if edge_protocol is not None:
        if edge_protocol not in ("http1", "http2") or writer_slots is None or not prewarm_writer or prewarm_writer_pool:
            raise ValueError("The protocol trial requires an explicitly bounded warmed writer")
        writer_connection_limit = 1
    wire = {"http1": "HTTP/1.1", "http2": "HTTP/2"}.get(edge_protocol)
    if prewarm_writer_pool and (not prewarm_writer or writer_connection_limit < 2):
        raise ValueError("Whole-pool prewarming requires multiple HTTPS writer connections")
    if type(writer_keepalive_seconds) is not int or not 5 <= writer_keepalive_seconds <= 60 or (
            writer_keepalive_seconds != 5 and not prewarm_writer_pool):
        raise ValueError("Extended writer keep-alive requires a prewarmed writer pool and a 5 to 60 second bound")
    writer_limits = httpx.Limits(max_connections=writer_connection_limit,
                                 max_keepalive_connections=writer_connection_limit, keepalive_expiry=writer_keepalive_seconds)
    writer_transport = {}
    if edge_protocol is not None:
        writer_transport["transport"] = MeasuredWriterTransport(
            verify=tls, trust_env=False, limits=writer_limits, http2=edge_protocol == "http2",
        )
    async with (
        httpx.AsyncClient(verify=tls, trust_env=False, timeout=3, limits=writer_limits,
                          http2=edge_protocol == "http2", **writer_transport) as writer,
        httpx.AsyncClient(verify=tls, trust_env=False, timeout=3,
                          limits=httpx.Limits(max_connections=8 // client_count)) as reader,
    ):
        loop = asyncio.get_running_loop()
        interval_ns = round(interval * 1_000_000_000)
        timings = {}
        writer_calls_in_progress = 0
        writer_admission = asyncio.BoundedSemaphore(writer_slots) if writer_slots is not None else nullcontext()
        holding_slots = {}
        queue = asyncio.Queue() if batch_status else None

        async def journal_call(method, *args, observe_delivery=None, **kwargs):
            if journal_worker is None:
                return method(*args, **kwargs)
            result = loop.run_in_executor(journal_worker, partial(method, *args, **kwargs))
            if observe_delivery is not None:
                # Register before awaiting so the event loop timestamps the result before waking this task.
                result.add_done_callback(observe_delivery)
            return await result

        def count_status_request(order, ids=1):
            timings[order]["status_http_requests"] += 1
            timings[order]["status_http_requested_ids"] += ids
            if ids > 1:
                timings[order]["status_http_multi_order_requests"] += 1

        async def lookup(acceptance_uri, order, intent):
            if queue is None:
                count_status_request(order)
                try:
                    response = await reader.get(entry + acceptance_uri, headers=headers)
                    return response, response.json() if response.status_code == 200 else None
                except httpx.TransportError:
                    return None, None
            key = acceptance_uri.removeprefix("/order-intake/")
            future = loop.create_future()
            queue.put_nowait(StatusLookup(key, order, future, intent))
            return await future

        async def user_order(number, offered_at, awake):
            nonlocal writer_calls_in_progress
            started = loop.time()
            offered_ns = start_ns + number * interval_ns
            key = f"cutover-{number:03d}"
            statuses, refused = [], []
            admitted = None
            first_attempt_events = {}
            writer_called_at = None
            writer_slot_acquired_at = None
            initial_slot_holders = ()
            initial_holder_overlap_ms = None
            other_writer_calls_at_first_post = None
            sent_ns = None
            first_journal_commit_ms = None
            first_journal_thread_cpu_ms = None
            first_journal_wake_to_enqueue_ms = None
            first_journal_queue_ms = None
            first_journal_transaction_wall_ms = None
            first_journal_before_commit_ms = None
            first_journal_sqlite_commit_ms = None
            first_journal_commit_thread_cpu_ms = None
            first_journal_resume_ms = None
            journal_worker_after_commit_ms = None
            journal_worker_to_loop_ms = None
            journal_loop_to_task_ms = None
            first_journal_runnable_wait_ms = None
            first_journal_worker_gc_ms = None
            intent = OrderIntent(key, "load-test", key, "12.34") if journal is not None else None

            async def trace_first_attempt(event, _details):
                nonlocal sent_ns
                if stage := FIRST_ATTEMPT_EVENTS.get(event):
                    if journal is not None and stage == "body_complete":
                        if sent_ns is None:
                            # Observe the transport event on its original clock without
                            # waiting for the worker that owns the SQLite connection.
                            sent_ns = (journal.upload_timestamp() if journal_worker is None
                                       else time.monotonic_ns())
                            first_attempt_events[stage] = sent_ns / 1_000_000_000
                    else:
                        first_attempt_events.setdefault(stage, loop.time())

            async def record_response(attempt_id, kind, response, body, acceptance=None, upload=None):
                await journal_call(journal.finish, attempt_id, upload_sent_ns=upload,
                                   **response_fields(kind, response, body, intent, acceptance))

            def begin_first_attempt():
                boundary_ns = None
                boundary_cpu_ns = None

                def measure_commit_boundary():
                    nonlocal boundary_ns, boundary_cpu_ns
                    boundary_ns = time.monotonic_ns()
                    boundary_cpu_ns = time.thread_time_ns()

                scheduler_before = linux_thread_cpu_counters() if journal_collection_overlap is not None else {}
                started_ns = time.monotonic_ns()
                started_cpu_ns = time.thread_time_ns()
                attempt_id = journal.begin_offered(intent, offered_ns=offered_ns, before_commit=measure_commit_boundary)
                committed_ns = time.monotonic_ns()
                committed_cpu_ns = time.thread_time_ns()
                runnable_wait_ms = worker_gc_ms = None
                if journal_collection_overlap is not None:
                    waited_ns = cpu_counter_delta(scheduler_before, linux_thread_cpu_counters()).get("wait_ns")
                    if waited_ns is not None:
                        runnable_wait_ms = waited_ns / 1_000_000
                    worker_gc_ms = journal_collection_overlap(started_ns, committed_ns)
                worker_return_ns = time.monotonic_ns() if journal_collection_overlap is not None else None
                return (attempt_id, started_ns, boundary_ns, committed_ns,
                        (committed_cpu_ns - started_cpu_ns) / 1_000_000,
                        (committed_cpu_ns - boundary_cpu_ns) / 1_000_000, runnable_wait_ms, worker_gc_ms,
                        worker_return_ns)

            delivered_ns = None

            def observe_journal_delivery(_result):
                nonlocal delivered_ns
                delivered_ns = time.monotonic_ns()

            for attempt in range(3):
                attempt_id = None
                if journal is not None:
                    if attempt == 0:
                        queued_ns = time.monotonic_ns()
                        if journal_worker is not None:
                            first_journal_wake_to_enqueue_ms = (queued_ns - round(awake * 1_000_000_000)) / 1_000_000
                        on_delivery = observe_journal_delivery if journal_collection_overlap is not None else None
                        (attempt_id, began_ns, boundary_ns, committed_ns, first_journal_thread_cpu_ms,
                         first_journal_commit_thread_cpu_ms, first_journal_runnable_wait_ms,
                         first_journal_worker_gc_ms, worker_return_ns) = await journal_call(
                            begin_first_attempt, observe_delivery=on_delivery,
                        )
                        resumed_ns = time.monotonic_ns()
                        first_journal_commit_ms = (resumed_ns - queued_ns) / 1_000_000
                        first_journal_transaction_wall_ms = (committed_ns - began_ns) / 1_000_000
                        first_journal_before_commit_ms = (boundary_ns - began_ns) / 1_000_000
                        first_journal_sqlite_commit_ms = (committed_ns - boundary_ns) / 1_000_000
                        if journal_worker is not None:
                            first_journal_queue_ms = (began_ns - queued_ns) / 1_000_000
                            first_journal_resume_ms = (resumed_ns - committed_ns) / 1_000_000
                        if worker_return_ns is not None:
                            if delivered_ns is None or not committed_ns <= worker_return_ns <= delivered_ns <= resumed_ns:
                                raise RuntimeError("Native journal delivery must be observed before intake can resume")
                            journal_worker_after_commit_ms = (worker_return_ns - committed_ns) / 1_000_000
                            journal_worker_to_loop_ms = (delivered_ns - worker_return_ns) / 1_000_000
                            journal_loop_to_task_ms = (resumed_ns - delivered_ns) / 1_000_000
                    else:
                        attempt_id = await journal_call(journal.begin, key)
                try:
                    if attempt == 0:
                        writer_called_at = loop.time()
                        other_writer_calls_at_first_post = writer_calls_in_progress
                        if writer_slots is not None and writer_admission.locked():
                            # Keep holders present on arrival, excluding callers already in the queue.
                            initial_slot_holders = tuple(holding_slots.values())
                    writer_calls_in_progress += 1
                    slot_use = None
                    try:
                        async with writer_admission:
                            if writer_slots is not None:
                                if attempt == 0:
                                    writer_slot_acquired_at = loop.time()
                                    initial_holder_overlap_ms = max((
                                        elapsed_ms(writer_called_at, writer_slot_acquired_at
                                                   if use.released_at is None else use.released_at)
                                        for use in initial_slot_holders
                                    ), default=0)
                                slot_use = WriterSlotUse()
                                holding_slots[number] = slot_use
                            response = await writer.post(
                                entry + "/order-intake", headers=headers | {"idempotency-key": key},
                                json={"customer": "load-test", "amount": "12.34"},
                                extensions={"trace": trace_first_attempt} if attempt == 0 else None,
                            )
                    finally:
                        if slot_use is not None:
                            slot_use.released_at = loop.time()
                            del holding_slots[number]
                        writer_calls_in_progress -= 1
                    if wire is not None and response.http_version != wire:
                        raise RuntimeError("Writer protocol differs from the enrolled TLS edge")
                    statuses.append(response.status_code)
                    if journal is not None:
                        body = None
                        if response.status_code in (200, 202):
                            try:
                                body = response.json()
                            except ValueError:
                                pass
                        await record_response(attempt_id, "submit", response, body, upload=sent_ns if attempt == 0 else None)
                    if response.status_code in (200, 202):
                        admitted = response
                        break
                    try:
                        reason = response.json().get("error")
                    except (ValueError, AttributeError):
                        reason = None
                    refused.append(reason if reason in {
                        "order intake capacity reached", "order intake wait exceeded", "order acceptance unconfirmed",
                    } else "unknown")
                    if response.status_code != 503:
                        break
                    paused = retry_delay(response, 1)
                except httpx.TransportError:
                    statuses.append(None)
                    if journal is not None:
                        await record_response(attempt_id, "submit", None, None, upload=sent_ns if attempt == 0 else None)
                    paused = 1
                if attempt < 2:
                    await asyncio.sleep(paused + (number % 11) / 50)
            first_sent_at = first_attempt_events.get("body_complete")
            headers_at = first_attempt_events.get("headers_started")
            headers_complete = first_attempt_events.get("headers_complete")
            body_started = first_attempt_events.get("body_started")
            tcp_at = first_attempt_events.get("tcp_started")
            transport_start = tcp_at if tcp_at is not None else headers_at
            writer_transport_entered = first_attempt_events.get("writer_transport_entered")
            timing = {
                **dispatch_observation,
                "offered_slot": number,
                "writer_connection_limit": writer_connection_limit,
                "writer_keepalive_seconds": writer_limits.keepalive_expiry,
                "other_writer_calls_at_first_post": other_writer_calls_at_first_post,
                "accepted": admitted is not None, "attempt_statuses": statuses, "refusals": refused,
                "launch_delay_ms": elapsed_ms(offered_at, started),
                "scheduler_wake_delay_ms": elapsed_ms(offered_at, awake),
                "wake_to_launch_ms": elapsed_ms(awake, started),
                "first_upload_delay_ms": (sent_ns - offered_ns) / 1_000_000 if sent_ns is not None
                else elapsed_ms(offered_at, first_sent_at),
                "first_upload_from_launch_ms": elapsed_ms(started, first_sent_at),
                "first_upload_tcp_started": tcp_at is not None,
                "first_journal_commit_ms": first_journal_commit_ms,
                "first_journal_thread_cpu_ms": first_journal_thread_cpu_ms,
                "first_journal_wake_to_enqueue_ms": first_journal_wake_to_enqueue_ms,
                "first_journal_queue_ms": first_journal_queue_ms,
                "first_journal_transaction_wall_ms": first_journal_transaction_wall_ms,
                "first_journal_before_commit_ms": first_journal_before_commit_ms,
                "first_journal_sqlite_commit_ms": first_journal_sqlite_commit_ms,
                "first_journal_commit_thread_cpu_ms": first_journal_commit_thread_cpu_ms,
                "first_journal_resume_ms": first_journal_resume_ms,
                "journal_worker_after_commit_ms": journal_worker_after_commit_ms,
                "journal_worker_to_loop_ms": journal_worker_to_loop_ms,
                "journal_loop_to_task_ms": journal_loop_to_task_ms,
                "first_journal_runnable_wait_ms": first_journal_runnable_wait_ms,
                "first_journal_worker_gc_ms": first_journal_worker_gc_ms,
                "first_upload_launch_to_transport_ms": elapsed_ms(started, transport_start),
                "first_upload_launch_to_client_call_ms": elapsed_ms(started, writer_called_at),
                "first_upload_client_call_to_transport_ms": elapsed_ms(writer_called_at, transport_start),
                "first_upload_writer_slot_wait_ms": elapsed_ms(writer_called_at, writer_slot_acquired_at),
                "first_upload_writer_slot_to_transport_ms": elapsed_ms(writer_slot_acquired_at, transport_start),
                "first_upload_writer_slot_to_transport_entry_ms": elapsed_ms(writer_slot_acquired_at, writer_transport_entered),
                "first_upload_transport_entry_to_wire_start_ms": elapsed_ms(writer_transport_entered, transport_start),
                "first_upload_writer_initial_slot_holders": len(initial_slot_holders) if writer_slots is not None else None,
                "first_upload_writer_initial_holder_overlap_ms": initial_holder_overlap_ms,
                "first_upload_tcp_ms": elapsed_ms(tcp_at, first_attempt_events.get("tcp_complete")),
                "first_upload_tls_ms": elapsed_ms(first_attempt_events.get("tls_started"),
                                                  first_attempt_events.get("tls_complete")),
                "first_upload_http_send_ms": elapsed_ms(headers_at, first_sent_at),
                "first_upload_http_headers_ms": elapsed_ms(headers_at, headers_complete),
                "first_upload_http_body_gap_ms": elapsed_ms(headers_complete, body_started),
                "first_upload_http_body_ms": elapsed_ms(body_started, first_sent_at),
                "first_response_headers_ms": elapsed_ms(first_attempt_events.get("response_headers_started"),
                                                        first_attempt_events.get("response_headers_complete")),
            }
            if collection_overlap is not None and sent_ns is not None and sent_ns - offered_ns > interval_ns:
                launched_ns = round(started * 1_000_000_000)
                timing["event_loop_gc_before_launch_ms"] = collection_overlap(offered_ns, launched_ns)
                timing["event_loop_gc_after_launch_ms"] = collection_overlap(launched_ns, sent_ns)
            timings[key] = timing
            if admitted is None:
                return key, None

            acknowledged = loop.time()
            accepted()
            timing["elapsed_ms"] = round((acknowledged - started) * 1000, 2)
            acceptance_uri = admitted.headers["location"]
            if not re.fullmatch(r"/order-intake/[a-f0-9]{32}", acceptance_uri):
                raise ValueError("The accepted order must reference one local status path")
            deadline = started + 110
            unavailable_polls = 0
            failed_polls = 0
            pause = retry_delay(admitted, 1) + status_start_delay_ms / 1000
            timing["status_http_requests"] = 0
            timing["status_http_requested_ids"] = 0
            timing["status_http_multi_order_requests"] = 0
            while deadline - loop.time() > pause:
                await asyncio.sleep(pause)
                attempt_id = (await journal_call(journal.begin, key, kind="lookup")
                              if journal is not None and queue is None else None)
                try:
                    async with asyncio.timeout_at(deadline):
                        response, report = await lookup(acceptance_uri, key, intent)
                except TimeoutError:
                    if attempt_id is not None:
                        await record_response(attempt_id, "lookup", None, None)
                    unavailable_polls += 1
                    break
                if attempt_id is not None:
                    await record_response(attempt_id, "lookup", response, report,
                                          acceptance=acceptance_uri.removeprefix("/order-intake/"))
                retry = retry_delay(response, 1) if response is not None else 1
                if (type(report) is dict and report.get("idempotency_key") == key
                        and report.get("customer") == "load-test"
                        and acceptance_uri == "/order-intake/" + str(report.get("acceptance_id"))
                        and report.get("state") in ("accepted", "confirmed", "review")):
                    failed_polls, pause = 0, retry
                    if report["state"] == "accepted":
                        continue
                    completed = loop.time()
                    timing["completion_wait_ms"] = round((completed - started) * 1000, 2)
                    timing["completion_from_offer_ms"] = max(0, (completed - offered_at) * 1000)
                    timing["completion_after_ack_ms"] = (completed - acknowledged) * 1000
                    timing["unavailable_status_polls"] = unavailable_polls
                    if report["state"] == "confirmed":
                        confirmed(report)
                    return key, report
                unavailable_polls += 1
                failed_polls += 1
                pause = max(retry, 2 ** min(failed_polls, 2)) + (number % 11) / 50
            timing["unavailable_status_polls"] = unavailable_polls
            return key, None

        if prewarm_writer_pool:
            handshakes = 0

            async def trace_prewarm(event, _details):
                nonlocal handshakes
                if event == "connection.start_tls.complete":
                    handshakes += 1

            async with AsyncExitStack() as probes:
                readiness = []
                # Keep each response open until all writer leases are occupied.
                for expected in range(1, writer_connection_limit + 1):
                    response = await probes.enter_async_context(writer.stream(
                        "GET", entry + "/healthz", extensions={"trace": trace_prewarm},
                    ))
                    connection_tokens = response.headers.get("connection", "").lower().replace(" ", "").split(",")
                    if response.status_code != 200 or handshakes != expected or "close" in connection_tokens:
                        raise RuntimeError("The writer pool could not establish a distinct TLS connection per probe")
                    readiness.append(response)
                for response in readiness:
                    await response.aread()
                    if response.json() != {"status": "ok"}:
                        raise RuntimeError("A prewarmed writer probe did not report ready")
        elif prewarm_writer:
            # This read uses the writer's existing connection limit and no order data.
            readiness = await writer.get(entry + "/healthz")
            if wire is not None and readiness.http_version != wire:
                raise RuntimeError("The prewarmed writer did not negotiate the registered protocol")
            if readiness.status_code != 200 or readiness.json() != {"status": "ok"}:
                raise RuntimeError("The intake writer's HTTPS connection could not be readied")
        start = await synchronize_start() if synchronize_start is not None else loop.time()
        start_ns = round(start * 1_000_000_000)
        final = {}

        async def complete_order(number, offered_at, awake):
            key, result = await user_order(number, offered_at, awake)
            if result is not None:
                final[key] = result

        async with asyncio.TaskGroup() as status_tasks:
            batcher = status_tasks.create_task(poll_status_batches(
                queue, reader, entry, headers, count_status_request, wait_ms=status_batch_wait_ms or 25,
                journal=journal, journal_call=journal_call,
            )) if batch_status else None
            try:
                async with asyncio.TaskGroup() as tasks:
                    await launch_offered_slots(tasks, complete_order, range(shard, count, client_count),
                                               start=start, interval=interval, offer_dispatch=offer_dispatch)
            finally:
                if batcher is not None:
                    batcher.cancel()
        return timings, final


async def answer_clock_probes(directory, shard, phase, until):
    deadline = time.monotonic() + 20
    answered = set()
    while not until.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError("The Linux load clock boundary was not published")
        for request in directory.glob(f"clock-{shard}-{phase}-*.request"):
            if request not in answered:
                sample = time.monotonic_ns()
                staging = request.with_suffix(".response.tmp")
                staging.write_text(str(sample))
                staging.replace(request.with_suffix(".response"))
                answered.add(request)
        await asyncio.sleep(.002)


def main():
    config = json.load(sys.stdin)
    directory = Path(config.pop("events_directory"))
    tls = ssl.create_default_context(cafile=config.pop("ca_file"))
    shard, client_count = config["shard"], config["client_count"]
    clock = config.pop("schedule_clock", "native")
    cpu = config.pop("reserved_native_cpu", None)
    journal_cpu = config.pop("reserved_journal_cpu", None)
    profile_digest = config.pop("journal_profile_digest", None)
    exclusive_wal = config.pop("exclusive_journal_wal", False)
    defer_wal_checkpoint = config.pop("defer_wal_checkpoint", False)
    wal_page_bytes = config.pop("journal_wal_page_bytes", None)
    offload_journal = config.pop("offload_journal", False)
    measure_journal_worker = config.pop("measure_journal_worker", False)
    if type(shard) is not int or type(client_count) is not int or client_count not in (1, 2, 4) or not 0 <= shard < client_count:
        raise ValueError("Invalid independent intake client partition")
    if type(exclusive_wal) is not bool or (exclusive_wal and (profile_digest is None or clock != "native")):
        raise ValueError("Exclusive WAL requires a native upload journal")
    if type(defer_wal_checkpoint) is not bool or (defer_wal_checkpoint and not exclusive_wal):
        raise ValueError("Deferred checkpointing requires a dedicated WAL journal")
    if wal_page_bytes is not None and not exclusive_wal:
        raise ValueError("The journal page size requires dedicated WAL")
    if type(offload_journal) is not bool or (offload_journal and (profile_digest is None or clock != "native")):
        raise ValueError("Journal worker requires a native upload journal")
    if type(measure_journal_worker) is not bool or (measure_journal_worker and (not offload_journal or sys.platform != "linux")):
        raise ValueError("Journal scheduler sampling requires the native Linux journal worker")
    if journal_cpu is not None and (cpu is None or not offload_journal or type(journal_cpu) is not int or journal_cpu < 0):
        raise ValueError("An explicit journal CPU requires a native client reservation and offloading")
    journal_cpus = None
    if cpu is not None:
        native_cpus = os.sched_getaffinity(0) if sys.platform == "linux" else set()
        if (clock != "native" or sys.platform != "linux" or type(cpu) is not int
                or cpu < 0 or cpu in native_cpus):
            raise ValueError("Client CPU must be reserved outside the native server CPU set")
        if journal_cpu in native_cpus:
            raise ValueError("Reserved journal CPU must be outside the native server CPU set")
        if offload_journal:
            journal_cpus = native_cpus if journal_cpu is None else {journal_cpu}
        os.sched_setaffinity(0, {cpu})
        if os.sched_getaffinity(0) != {cpu}:
            raise RuntimeError("The native client CPU reservation was not applied")
    scheduled = directory / (f"start-{shard}.monotonic" if clock == "linux-container" else "start.monotonic")

    async def synchronize_start():
        ready = directory / f"client-{shard}.ready"
        if clock == "linux-container" and sys.platform == "linux":
            namespace = os.readlink("/proc/self/ns/time")
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            sample = {"clock_domain": sha256(f"{boot}/{namespace}".encode()).hexdigest()}
            staging = ready.with_suffix(".ready.tmp")
            with staging.open("x") as stream:
                json.dump(sample, stream)
            staging.replace(ready)
            await answer_clock_probes(directory, shard, "before", scheduled)
        elif clock == "native":
            if cpu is None:
                ready.touch(exist_ok=False)
            else:
                staging = ready.with_suffix(".ready.tmp")
                with staging.open("x") as stream:
                    json.dump(sorted(os.sched_getaffinity(0)), stream)
                staging.replace(ready)
        else:
            raise ValueError("The load generator must use its declared clock domain")
        deadline = time.monotonic() + 10
        while not scheduled.exists():
            if time.monotonic() >= deadline:
                raise TimeoutError("The shared launch deadline was not published")
            await asyncio.sleep(.012)
        start = float(scheduled.read_text())
        if clock == "linux-container" and not .05 < start - time.monotonic() <= 3:
            raise RuntimeError("The shared Linux launch was not in the assigned future window")
        return start

    marked_fence_acceptance = False
    marked_source_confirmation = False

    def accepted():
        nonlocal marked_fence_acceptance
        if not marked_fence_acceptance and (directory / "fenced").exists():
            (directory / "accepted-while-fenced").touch(exist_ok=True)
            marked_fence_acceptance = True

    def confirmed(report):
        nonlocal marked_source_confirmation
        if not marked_source_confirmation and report.get("served_by") == "source":
            (directory / "source-confirmed").touch(exist_ok=True)
            marked_source_confirmation = True

    async def run():
        measure_cpu = sys.platform == "linux"
        before = linux_cpu_counters() if measure_cpu else {}
        journal_cpu_delta = {}
        headers = config["headers"]
        mode = wal_state = None
        collections = observe_collection_windows() if profile_digest is not None and clock == "native" else nullcontext()
        with ExitStack() as owned_journal, collections as collection_overlap:
            worker = capture = None
            journal_collection_overlap = None
            if profile_digest is not None:
                create = partial(RequestJournal.create, directory / f"client-{shard}.sqlite",
                                 run_id=headers["x-qualification-run"], tenant_id=headers["x-qualification-tenant"],
                                 profile_digest=profile_digest, capture_uploads=True, exclusive_wal=exclusive_wal,
                                 defer_wal_checkpoint=defer_wal_checkpoint, wal_page_bytes=wal_page_bytes)
                if offload_journal:
                    worker = owned_journal.enter_context(ThreadPoolExecutor(max_workers=1))
                    if journal_cpus is not None:
                        worker.submit(os.sched_setaffinity, 0, journal_cpus).result()
                        if worker.submit(os.sched_getaffinity, 0).result() != journal_cpus:
                            raise RuntimeError("The journal worker CPU reservation was not applied")
                    capture = worker.submit(create).result()
                    owned_journal.callback(lambda: worker.submit(capture.close).result())
                    if measure_journal_worker:
                        worker_collections = observe_collection_windows()
                        journal_collection_overlap = worker.submit(worker_collections.__enter__).result()
                        owned_journal.callback(lambda: worker.submit(worker_collections.__exit__, None, None, None).result())
                    mode = worker.submit(lambda: capture.db.execute("PRAGMA journal_mode").fetchone()[0]).result()
                else:
                    capture = create()
                    owned_journal.callback(capture.close)
                    mode = capture.db.execute("PRAGMA journal_mode").fetchone()[0]
                if mode != ("wal" if exclusive_wal else "delete"):
                    raise RuntimeError("The client opened an unexpected durable journal mode")
            if worker is not None and measure_cpu:
                journal_before = worker.submit(linux_thread_cpu_counters).result()
            outcome = await observe_intake(**config, tls=tls, accepted=accepted, confirmed=confirmed,
                                           synchronize_start=synchronize_start, journal=capture,
                                           journal_worker=worker, collection_overlap=collection_overlap,
                                           journal_collection_overlap=journal_collection_overlap)
            if worker is not None and measure_cpu:
                journal_after = worker.submit(linux_thread_cpu_counters).result()
                journal_cpu_delta = cpu_counter_delta(journal_before, journal_after)
            if journal_cpus is not None and worker.submit(os.sched_getaffinity, 0).result() != journal_cpus:
                raise RuntimeError("The journal worker CPU placement changed during the trial")
            if exclusive_wal:
                wal_state = (capture.wal_checkpoint_state() if worker is None
                             else worker.submit(capture.wal_checkpoint_state).result())
        if offload_journal:
            with (directory / f"client-{shard}.journal-worker").open("x") as output:
                json.dump(sorted(journal_cpus) if journal_cpus is not None else None, output)
        if mode is not None:
            with (directory / f"client-{shard}.journal-mode").open("x") as output:
                output.write(mode)
        if wal_state is not None:
            with (directory / f"client-{shard}.journal-wal").open("x") as output:
                json.dump(wal_state, output)
        if cpu is not None and os.sched_getaffinity(0) != {cpu}:
            raise RuntimeError("The native client CPU reservation changed during the trial")
        if measure_cpu:
            delta = cpu_counter_delta(before, linux_cpu_counters())
            delta.update({"journal_worker_" + key: value for key, value in journal_cpu_delta.items()})
            with (directory / f"client-{shard}.cpu-counters").open("x") as output:
                json.dump(delta, output, sort_keys=True)
        if clock == "linux-container":
            (directory / f"client-{shard}.work-complete").touch(exist_ok=False)
            await answer_clock_probes(directory, shard, "after", directory / "clock-finished")
        return outcome

    outcome = asyncio.run(run())
    json.dump(outcome, sys.stdout)


if __name__ == "__main__":
    main()
