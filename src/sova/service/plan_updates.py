"""Change notifications for one plan. Detailed status stays on the status API."""

import asyncio
from hashlib import sha256
from time import monotonic

from psycopg import Error as PostgresError
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, StreamingResponse

from sova.domain.contracts import ContractError, canonical_json
from sova.ports.plans import RecordNotFound, RepositoryConflict


UPDATE_SECONDS = 1.0
STREAM_SECONDS = 20.0


class PlanUpdateStream(StreamingResponse):
    def __init__(self, content, slots):
        super().__init__(content, media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})
        self.slots = slots

    async def __call__(self, scope, receive, send):
        if not self.slots.acquire(blocking=False):
            unavailable = JSONResponse({"error": "Plan live update capacity reached"}, status_code=503,
                                       headers={"Retry-After": "4", "Cache-Control": "no-store"})
            await unavailable(scope, receive, send)
            return
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.slots.release()


def marker(detail, execution):
    if type(execution) is not dict or "state" not in execution or detail["authorizes_execution"] is not False:
        raise ContractError("Current plan change observation unavailable")
    fields = ("state", "scope", "epoch", "next_operation", "owner_environment", "reason", "activation_possible", "recovery")
    value = {"plan": detail["plan_digest"], "unit": detail["unit_digest"], "approvals": detail["approvals"],
             "execution": {field: execution[field] for field in fields if field in execution},
             "history_size": len(execution.get("history", ()))}
    return sha256(canonical_json(value, limit=131072).encode()).hexdigest()


async def notifications(read, previous):
    end = monotonic() + STREAM_SECONDS
    while monotonic() < end:
        try:
            current = await run_in_threadpool(read)
        except (ContractError, RecordNotFound, RepositoryConflict, PostgresError, OSError):
            return
        if monotonic() >= end:
            return
        if current != previous:
            previous = current
            yield f"id: {current}\nevent: plan-update\ndata: {{}}\n\n"
        else:
            yield ": current\n\n"
        await asyncio.sleep(UPDATE_SECONDS)
