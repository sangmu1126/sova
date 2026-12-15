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


def marker(lifecycle, application, plan, *, plan_digest, unit_digest):
    """Read only change markers; full witness and effect validation stays on status reads."""
    with lifecycle.transaction() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL statement_timeout='750ms'")
        conn.execute("SET LOCAL lock_timeout='400ms'")
        row = conn.execute("""SELECT jsonb_build_array(
            p.digest, h.plan_digest, h.revision, x.operation_id, x.epoch, x.mode, x.valid_until > statement_timestamp(),
            (SELECT jsonb_agg(to_jsonb(a) ORDER BY a.created_at DESC,a.approval_id) FROM (
                SELECT approval_id,revision,revoked_at,created_at
                FROM sova_control.approvals
                WHERE (tenant_id,application_id,plan_id)=(p.tenant_id,p.application_id,p.plan_id)
                ORDER BY created_at DESC,approval_id LIMIT 20
            ) a),
            (SELECT jsonb_agg(to_jsonb(o) ORDER BY o.operation_id) FROM (
                SELECT operation_id,revision,status,security_hold
                FROM sova_control.operations
                WHERE (tenant_id,application_id,plan_id)=(p.tenant_id,p.application_id,p.plan_id)
                ORDER BY operation_id LIMIT 20
            ) o),
            (SELECT jsonb_agg(to_jsonb(e) ORDER BY e.environment_id,e.resource_id) FROM (
                SELECT environment_id,resource_id,fingerprint,revision,status
                FROM sova_control.effects WHERE (tenant_id,application_id)=(p.tenant_id,p.application_id)
                AND status IN ('prepared','in_flight','unknown')
                ORDER BY environment_id,resource_id LIMIT 257
            ) e),
            (SELECT jsonb_build_array(count(*),max(recorded_at)) FROM sova_control.security_hold_events
                WHERE (tenant_id,application_id)=(p.tenant_id,p.application_id))
        ) FROM sova_control.plans p
        LEFT JOIN sova_control.handoff_authority h ON (h.tenant_id,h.application_id,h.unit_digest)=(p.tenant_id,p.application_id,%s)
        LEFT JOIN sova_control.app_execution x ON (x.tenant_id,x.application_id)=(p.tenant_id,p.application_id)
        WHERE (p.tenant_id,p.application_id,p.plan_id,p.digest)=(%s,%s,%s,%s)""",
            (unit_digest, lifecycle.tenant_id, application, plan, plan_digest)).fetchone()
    if row is None:
        raise ContractError("Selected plan binding changed")
    return sha256(canonical_json({"change": row[0]}, limit=131072).encode()).hexdigest()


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
