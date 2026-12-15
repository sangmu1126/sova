"""Reserve AI dispatch at most once. Ambiguous provider sends are never replayed."""

from sova_security.adapters.postgres_session import ScopedPostgresSession

from sova.adapters.postgres_governance_evidence import security_hold_snapshot
from sova.adapters.postgres_plans import PostgresLifecycleRepository
from sova.domain import ai_dispatch_evidence
from sova.domain.contracts import ContractError, ResourceScope, digest, identifier, utc
from sova.ports.plans import RepositoryConflict


MAX_RESERVED_INPUT_BYTES = 262144


class PostgresAIDispatch:
    def __init__(self, connect):
        self.connect = connect

    def _require_current_protection(self, conn, scope, policy, endpoint):
        lifecycle = PostgresLifecycleRepository(self.connect, tenant_id=scope.tenant_id)
        holds, released_at = security_hold_snapshot(conn, lifecycle, scope.application_id)
        if holds:
            raise ContractError("An active security hold blocks AI dispatch and response delivery")
        if released_at is not None and min(utc(policy.issued_at), utc(endpoint.observed_at)) <= released_at:
            raise ContractError("AI policy and endpoint evidence must follow the latest security hold release")

    def reserve(self, scope, *, request_id, endpoint, policy, daily_limit, output_tokens=512,
                daily_token_limit=None, unresolved_limit=None, input_bytes=None, daily_input_byte_limit=None):
        if type(daily_limit) is not int or not 1 <= daily_limit <= 10000:
            raise ContractError("Bounded AI application daily dispatch count required")
        if daily_token_limit is None:
            daily_token_limit = daily_limit * 512
        if (type(output_tokens) is not int or not 1 <= output_tokens <= 512
                or type(daily_token_limit) is not int or not 1 <= daily_token_limit <= 5120000
                or (unresolved_limit is not None and (type(unresolved_limit) is not int or not 1 <= unresolved_limit <= 64))):
            raise ContractError("Bounded AI application dispatch budgets required")
        if ((input_bytes is not None and (type(input_bytes) is not int or not 0 <= input_bytes <= MAX_RESERVED_INPUT_BYTES))
                or (daily_input_byte_limit is not None and (type(daily_input_byte_limit) is not int
                    or not 1 <= daily_input_byte_limit <= daily_limit * MAX_RESERVED_INPUT_BYTES or input_bytes is None))):
            raise ContractError("Bounded AI input byte reservation required")
        key = (scope.tenant_id, scope.application_id)
        with ScopedPostgresSession(self.connect, tenant_id=scope.tenant_id).transaction() as conn:
            conn.execute("SET LOCAL lock_timeout TO '2s'")
            conn.execute("SET LOCAL statement_timeout TO '2s'")
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                         ("sova-ai-text:" + ":".join(key),))
            self._require_current_protection(conn, scope, policy, endpoint)
            duplicate = conn.execute(
                "SELECT 1 FROM sova_control.ai_text_dispatches WHERE tenant_id=%s AND application_id=%s AND request_id=%s",
                (*key, request_id),
            ).fetchone()
            if duplicate:
                raise RepositoryConflict("AI request already reserved")
            used, reserved_tokens, reserved_input_bytes, unresolved, budgeted_at = conn.execute(
                """WITH time AS MATERIALIZED (
                       SELECT clock_timestamp() AS now
                   ), bounds AS (
                       SELECT now, date_trunc('day', now, 'UTC') AS day, now - interval '60 seconds' AS recent FROM time
                   )
                   SELECT count(*) FILTER (WHERE d.reserved_at>=b.day),
                          coalesce(sum(coalesce(d.reserved_output_tokens,512))
                              FILTER (WHERE d.reserved_at>=b.day), 0),
                          coalesce(sum(coalesce(d.reserved_input_bytes,%s))
                              FILTER (WHERE d.reserved_at>=b.day), 0),
                          count(*) FILTER (WHERE d.reserved_at>=b.recent AND v.request_id IS NULL), b.now
                   FROM bounds b LEFT JOIN sova_control.ai_text_dispatches d
                     ON d.tenant_id=%s AND d.application_id=%s AND d.reserved_at>=least(b.day,b.recent)
                   LEFT JOIN sova_control.ai_text_validations v
                     ON (v.tenant_id,v.application_id,v.request_id)=(d.tenant_id,d.application_id,d.request_id)
                   GROUP BY b.now""",
                (MAX_RESERVED_INPUT_BYTES, *key),
            ).fetchone()
            if used >= daily_limit:
                raise ContractError("AI application daily dispatch limit reached")
            if reserved_tokens + output_tokens > daily_token_limit:
                raise ContractError("AI application daily output reservation reached")
            if daily_input_byte_limit is not None and reserved_input_bytes + input_bytes > daily_input_byte_limit:
                raise ContractError("AI application daily input byte reservation reached")
            if unresolved_limit is not None and unresolved >= unresolved_limit:
                raise ContractError("AI application has too many unresolved dispatch reservations")
            conn.execute(
                """INSERT INTO sova_control.ai_text_dispatches
                (tenant_id,application_id,request_id,environment_id,endpoint_id,policy_digest,deployment_revision,
                 reserved_output_tokens,reserved_input_bytes,reserved_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (*key, request_id, scope.environment_id, endpoint.endpoint_id, policy.fingerprint,
                 endpoint.deployment_revision, output_tokens, input_bytes, budgeted_at),
            )

    def current_dispatch_time(self, scope, *, request_id, endpoint, policy):
        if endpoint.scope != scope or policy.scope != scope:
            raise ContractError("AI dispatch authorization crosses its reserved scope")
        with ScopedPostgresSession(self.connect, tenant_id=scope.tenant_id).transaction() as conn:
            conn.execute("SET LOCAL statement_timeout TO '2s'")
            self._require_current_protection(conn, scope, policy, endpoint)
            row = conn.execute("""SELECT reserved_at,clock_timestamp()
                FROM sova_control.ai_text_dispatches
                WHERE tenant_id=%s AND application_id=%s AND request_id=%s AND environment_id=%s
                  AND endpoint_id=%s AND policy_digest=%s AND deployment_revision=%s""",
                (scope.tenant_id, scope.application_id, request_id, scope.environment_id, endpoint.endpoint_id,
                 policy.fingerprint, endpoint.deployment_revision)).fetchone()
        if row is None:
            raise ContractError("Control database cannot verify the AI dispatch reservation")
        reserved, current = map(utc, row)
        if not max(reserved, policy.issued_at, endpoint.observed_at) <= current < min(policy.valid_until, endpoint.valid_until):
            raise ContractError("Control database reports expired or future AI authorization")
        return current

    def begin_provider_attempt(self, scope, *, request_id, endpoint, policy):
        """Authorize one possible provider send. A committed mark is not a delivery receipt."""
        if endpoint.scope != scope or policy.scope != scope:
            raise ContractError("AI provider attempt crosses its reserved scope")
        not_before = max(utc(endpoint.observed_at), utc(policy.issued_at))
        not_after = min(utc(endpoint.valid_until), utc(policy.valid_until))
        with ScopedPostgresSession(self.connect, tenant_id=scope.tenant_id).transaction() as conn:
            conn.execute("SET LOCAL statement_timeout TO '2s'")
            self._require_current_protection(conn, scope, policy, endpoint)
            row = conn.execute(
                """WITH checked_at AS MATERIALIZED (SELECT clock_timestamp() AS at)
                   INSERT INTO sova_control.ai_provider_attempts
                       (tenant_id,application_id,request_id,authorized_at)
                   SELECT d.tenant_id,d.application_id,d.request_id,t.at
                   FROM sova_control.ai_text_dispatches d CROSS JOIN checked_at t
                   WHERE (d.tenant_id,d.application_id,d.request_id)=(%s,%s,%s)
                     AND d.environment_id=%s AND d.endpoint_id=%s
                     AND d.policy_digest=%s AND d.deployment_revision=%s
                     AND d.reserved_at<=t.at AND %s<=t.at AND t.at<%s
                     AND NOT EXISTS (SELECT 1 FROM sova_control.ai_text_validations v
                         WHERE (v.tenant_id,v.application_id,v.request_id)=(d.tenant_id,d.application_id,d.request_id))
                   ON CONFLICT DO NOTHING RETURNING authorized_at""",
                (scope.tenant_id, scope.application_id, request_id, scope.environment_id, endpoint.endpoint_id,
                 policy.fingerprint, endpoint.deployment_revision, not_before, not_after),
            ).fetchone()
            if row is None:
                raise ContractError("AI provider attempt is already recorded or lacks current authorization")
        return utc(row[0])

    def record_validated(self, scope, *, request_id, endpoint, policy):
        if endpoint.scope != scope or policy.scope != scope:
            raise ContractError("AI response validation crosses request scope")
        not_before = max(utc(endpoint.observed_at), utc(policy.issued_at))
        deadline = min(utc(endpoint.valid_until), utc(policy.valid_until))
        with ScopedPostgresSession(self.connect, tenant_id=scope.tenant_id).transaction() as conn:
            conn.execute("SET LOCAL statement_timeout TO '2s'")
            self._require_current_protection(conn, scope, policy, endpoint)
            row = conn.execute(
                """WITH checked_at AS MATERIALIZED (SELECT clock_timestamp() AS at)
                   INSERT INTO sova_control.ai_text_validations
                       (tenant_id,application_id,request_id,validated_at)
                   SELECT d.tenant_id,d.application_id,d.request_id,t.at
                   FROM sova_control.ai_text_dispatches d
                   JOIN sova_control.ai_provider_attempts a USING (tenant_id,application_id,request_id)
                   CROSS JOIN checked_at t
                   WHERE d.tenant_id=%s AND d.application_id=%s AND d.request_id=%s
                     AND d.environment_id=%s
                     AND d.endpoint_id=%s AND d.policy_digest=%s AND d.deployment_revision=%s
                     AND d.reserved_at <= a.authorized_at AND %s <= a.authorized_at
                     AND a.authorized_at <= t.at AND t.at < %s
                   ON CONFLICT DO NOTHING RETURNING validated_at""",
                (scope.tenant_id, scope.application_id, request_id, scope.environment_id, endpoint.endpoint_id,
                 policy.fingerprint, endpoint.deployment_revision, not_before, deadline),
            ).fetchone()
            if row is None:
                raise ContractError("AI response validation requires its current reservation and provider attempt")
            return utc(row[0])

    def read_receipt(self, scope, request_id):
        request = identifier(request_id, "AI request", limit=256)
        with ScopedPostgresSession(self.connect, tenant_id=scope.tenant_id).transaction() as conn:
            conn.execute("SET LOCAL statement_timeout TO '2s'")
            return next(iter(self._read_receipts(conn, scope, (request,))), None)

    @staticmethod
    def _read_receipts(conn, scope, requests):
        rows = conn.execute(
            """SELECT d.request_id, d.reserved_at, v.validated_at, d.policy_digest, d.deployment_revision,
                      d.reserved_output_tokens, d.reserved_input_bytes, attempt.authorized_at, clock_timestamp()
               FROM sova_control.ai_text_dispatches d LEFT JOIN sova_control.ai_text_validations v
                 USING (tenant_id, application_id, request_id)
               LEFT JOIN sova_control.ai_provider_attempts attempt USING (tenant_id, application_id, request_id)
               WHERE d.tenant_id=%s AND d.application_id=%s AND d.request_id=ANY(%s::text[])
                 AND d.environment_id=%s AND d.endpoint_id=%s""",
            (scope.tenant_id, scope.application_id, list(requests), scope.environment_id, scope.resource_id),
        ).fetchall()
        for request, reserved, validated, policy, deployment, output_tokens, input_bytes, attempted, now in rows:
            if not utc(reserved) <= utc(attempted or reserved) <= utc(validated or now) <= utc(now):
                raise ContractError("Invalid persisted AI receipt timestamps")
            yield {"request_id": request, "environment_id": scope.environment_id, "endpoint_id": scope.resource_id,
                   "reserved_at": utc(reserved).isoformat(), "validated_at": utc(validated).isoformat() if validated else None,
                   "policy_digest": digest(policy), "deployment_revision": digest(deployment),
                   "reserved_output_tokens": output_tokens, "reserved_input_bytes": input_bytes,
                   "provider_attempt_authorized_at": utc(attempted).isoformat() if attempted else None,
                   "state": "validated" if validated else "reserved", "delivery_confirmed": False}


def read_program_ai_dispatch(conn, program, policy):
    target = program.target_scope
    requests = ai_dispatch_evidence.request_ids(program, policy)
    scope = ResourceScope(target.tenant_id, target.application_id, target.environment_id, policy["endpoint_id"])
    try:
        rows = tuple(PostgresAIDispatch._read_receipts(conn, scope, requests))
        return ai_dispatch_evidence.summarize_receipts(rows, program, policy)
    except ContractError:
        return None
