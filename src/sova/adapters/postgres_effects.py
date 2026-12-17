"""Shared effect journal guarded by app ownership in every write transaction."""

from dataclasses import asdict
from datetime import datetime
from math import ceil

from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from sova.domain.contracts import (
    ContractError,
    EffectCommand,
    EffectObservation,
    EffectRecord,
    EffectStatus,
    ResourceScope,
    utc,
)
from sova.domain.execution import ExecutionMode
from sova.ports.effects import EffectConflict


_TRANSITIONS = {
    EffectStatus.PREPARED: {EffectStatus.IN_FLIGHT, EffectStatus.NOT_APPLIED},
    EffectStatus.IN_FLIGHT: {
        EffectStatus.APPLIED,
        EffectStatus.NOT_APPLIED,
        EffectStatus.UNKNOWN,
    },
    EffectStatus.UNKNOWN: {EffectStatus.UNKNOWN, EffectStatus.APPLIED},
}


def _handoff_admission_times(conn, plan, bounds, *, operation_id=None):
    operation_id = plan.plan_id if operation_id is None else operation_id
    steps = {step.step_id: step.action for step in plan.steps if step.action in bounds}
    if len(steps) != len(bounds) or set(steps.values()) != bounds:
        raise ContractError("The plan must have exactly one effect for each write-window bound")
    rows = conn.execute(
        """SELECT e.command_document,e.fingerprint,a.recorded_at
        FROM sova_control.effects e JOIN sova_control.effect_events a
          USING (tenant_id,application_id,idempotency_key)
        WHERE e.tenant_id=%s AND e.application_id=%s AND e.operation_id=%s
          AND e.status='confirmed_applied' AND e.command_document->>'step_id'=ANY(%s::text[])
          AND ((e.command_document->>'action' IN ('pause_admission','activate_target') AND a.status='in_flight' AND a.revision=2)
            OR (e.command_document->>'action' IN ('fence_source_writes','commit_route') AND a.status='confirmed_applied'
              AND a.revision=e.revision AND a.observation_document=e.observation_document))
        LIMIT 3""",
        (plan.tenant_id, plan.application_id, operation_id, list(steps)),
    ).fetchall()
    times = {}
    for document, fingerprint, at in rows:
        command = EffectCommand.from_document(document)
        expected = plan.command(command.step_id, operation_id=operation_id, epoch=command.fencing_epoch)
        if command.fingerprint != fingerprint or expected.fingerprint != fingerprint or command.action in times:
            raise ContractError("The durable handoff timestamps have ambiguous scope")
        times[command.action] = at
    if set(times) != bounds:
        raise ContractError("The durable handoff timestamps are incomplete")
    return times


def read_handoff_pause_start(conn, plan):
    """The DB dispatch timestamp of the confirmed pause, even before routing."""
    return _handoff_admission_times(conn, plan, {"pause_admission"})["pause_admission"]


def read_handoff_source_fence(conn, plan, *, operation_id=None):
    return _handoff_admission_times(conn, plan, {"fence_source_writes"}, operation_id=operation_id)["fence_source_writes"]


def read_handoff_activation_start(conn, plan):
    return _handoff_admission_times(conn, plan, {"activate_target"})["activate_target"]


def read_handoff_admission_window(conn, plan, *, operation_id=None):
    """Read both write-window bounds from the control database's durable events."""
    times = _handoff_admission_times(conn, plan, {"pause_admission", "commit_route"}, operation_id=operation_id)
    return times["pause_admission"], times["commit_route"]


def _confirmed_handoff_rows(conn, plan, step_ids):
    rows = conn.execute(
        """SELECT e.fingerprint,e.command_document,e.status,e.revision,e.observation_document,a.recorded_at
        FROM sova_control.effects e JOIN sova_control.effect_events a
          USING (tenant_id,application_id,idempotency_key,revision)
        WHERE e.tenant_id=%s AND e.application_id=%s AND e.operation_id=%s
          AND e.command_document->>'step_id'=ANY(%s::text[])
          AND e.status='confirmed_applied' AND a.status=e.status
          AND a.observation_document=e.observation_document LIMIT %s""",
        (plan.tenant_id, plan.application_id, plan.plan_id, sorted(step_ids), len(step_ids) + 1),
    ).fetchall()
    confirmed = {}
    for row in rows:
        fingerprint, document, _, _, observation, recorded_at = row
        effect = PostgresEffectJournal._decode(row)
        command = effect.command
        expected = plan.command(command.step_id, operation_id=plan.plan_id, epoch=command.fencing_epoch)
        if (command.step_id in confirmed or command.fingerprint != fingerprint or expected.fingerprint != fingerprint
                or observation["status"] != EffectStatus.APPLIED or observation["command_digest"] != fingerprint
                or observation["scope"] != document["scope"]):
            raise ContractError("Durable handoff confirmation does not match the approved plan")
        confirmed[command.step_id] = effect, observation, utc(recorded_at)
    return confirmed


def read_confirmed_handoff_steps(conn, plan, step_ids):
    """Read exact plan steps supported by their latest durable confirmation."""
    return {step: (effect.command.fingerprint, observation, max(effect.observation.observed_at, at))
            for step, (effect, observation, at) in _confirmed_handoff_rows(conn, plan, step_ids).items()}


def read_confirmed_handoff_effects(conn, plan, step_ids):
    """Return the complete confirmed effect records for independent verification."""
    return {step: effect for step, (effect, _, _) in _confirmed_handoff_rows(conn, plan, step_ids).items()}


def read_handoff_write_timeline(conn, plan, admission_window):
    """Observed dispatch and confirmation on the control DB clock for a completed cutover."""
    actions = {"pause_admission", "fence_source_writes", "apply_final_changes", "copy_content",
               "verify_final_state", "activate_target", "commit_route"}
    steps = [step for step in plan.steps if step.action in actions]
    step_ids = {step.step_id for step in steps}
    if not steps or (steps[0].action, steps[-1].action) != ("pause_admission", "commit_route"):
        raise ContractError("The write timeline requires a complete cutover plan")
    confirmations = _confirmed_handoff_rows(conn, plan, step_ids)
    if set(confirmations) != step_ids:
        raise ContractError("The write timeline has unconfirmed steps")
    fingerprints = [confirmations[step.step_id][0].command.fingerprint for step in steps]
    rows = conn.execute(
        """SELECT e.fingerprint,a.recorded_at
        FROM sova_control.effects e JOIN sova_control.effect_events a
          USING (tenant_id,application_id,idempotency_key)
        WHERE e.tenant_id=%s AND e.application_id=%s AND e.operation_id=%s
          AND e.fingerprint=ANY(%s::text[]) AND e.status='confirmed_applied'
          AND a.status='in_flight' AND a.revision=2
        LIMIT %s""", (plan.tenant_id, plan.application_id, plan.plan_id, fingerprints, len(steps) + 1),
    ).fetchall()
    dispatched = {fingerprint: utc(at) for fingerprint, at in rows}
    if len(rows) != len(steps) or set(dispatched) != set(fingerprints):
        raise ContractError("The write timeline has missing or ambiguous dispatches")

    start, end = map(utc, admission_window)
    if dispatched[fingerprints[0]] != start or confirmations[steps[-1].step_id][2] != end:
        raise ContractError("The write timeline differs from the durable pause and route bounds")
    timeline = []
    previous = start
    for step, fingerprint in zip(steps, fingerprints, strict=True):
        dispatch = dispatched[fingerprint]
        _, _, confirmed = confirmations[step.step_id]
        if not previous <= dispatch <= confirmed <= end:
            raise ContractError("The write timeline has invalid event order")
        timeline.append({"action": step.action, "command_sha256": fingerprint,
                         "dispatched_at": dispatch.isoformat(), "confirmed_at": confirmed.isoformat(),
                         "dispatch_to_confirmation_ms": ceil((confirmed - dispatch).total_seconds() * 1000)})
        previous = confirmed
    return {"state": "observed", "clock": "control_database", "steps": timeline}


class PostgresEffectJournal:
    def __init__(self, ownership, lease):
        self.ownership, self.lease = ownership, lease
        self.lifecycle = ownership.lifecycle
        if lease.tenant_id != ownership.tenant_id:
            raise ContractError("Effect journal tenant mismatch")

    def recovery_command(self, step_id):
        """Read the original issued command, including its mutation epoch."""
        with self.lifecycle.transaction() as conn:
            grant, _ = self.ownership.require_current(conn, self.lease)
            if self.lease.mode != ExecutionMode.RECONCILE:
                raise ContractError("A recovery lease is required to inspect an issued command")
            rows = conn.execute("""SELECT fingerprint,command_document FROM sova_control.effects
                WHERE tenant_id=%s AND application_id=%s AND operation_id=%s
                  AND fingerprint=ANY(%s::text[]) AND command_document->>'step_id'=%s
                  AND status IN ('in_flight','unknown') LIMIT 2""",
                (self.lease.tenant_id, self.lease.application_id, self.lease.operation_id, grant[7], step_id)).fetchall()
            if len(rows) != 1:
                raise ContractError("Recovery proof must identify one issued command for the current step")
            fingerprint, document = rows[0]
            command = EffectCommand.from_document(document)
            if command.fingerprint != fingerprint or command.fencing_epoch >= self.lease.epoch:
                raise ContractError("Issued command identity or mutation epoch is invalid")
            return command

    def require_command(self, conn, command, *, mutation):
        row, database_now = self.ownership.require_current(conn, self.lease)
        if (
            command.scope.tenant_id,
            command.scope.application_id,
            command.operation_id,
        ) != (self.lease.tenant_id, self.lease.application_id, self.lease.operation_id):
            raise ContractError("Command is outside execution ownership")
        operation = conn.execute(
            """SELECT plan_digest,approval_id,approval_revision,plan_id FROM sova_control.operations
            WHERE tenant_id=%s AND application_id=%s AND operation_id=%s""",
            (self.lease.tenant_id, self.lease.application_id, self.lease.operation_id),
        ).fetchone()
        if not operation or operation[0] != command.plan_digest:
            raise ContractError("Command plan does not match operation")
        plan = self.lifecycle._get_plan(conn, self.lease.application_id, operation[3])
        expected = plan.command(
            command.step_id,
            operation_id=command.operation_id,
            epoch=command.fencing_epoch,
        )
        if expected.fingerprint != command.fingerprint:
            raise ContractError("Command differs from the stored approved plan step")
        if mutation:
            if (
                self.lease.mode != ExecutionMode.MUTATE
                or command.fencing_epoch != self.lease.epoch
            ):
                raise ContractError("Execution mode or epoch cannot mutate")
            self.ownership.require_operation(
                conn, self.lease.application_id, self.lease.operation_id
            )
            approved = self.lifecycle._get_approval(
                conn, self.lease.application_id, operation[1]
            )
            if approved.revoked or approved.revision != operation[2]:
                raise ContractError("Operation approval revoked or changed")
            # A slow/skewed application clock cannot extend a DB-backed grant.
            approved.approval.require_valid(plan, database_now)
        elif command.fencing_epoch > self.lease.epoch:
            raise ContractError("Cannot inspect a future execution epoch")
        return row

    def authorize(self, command, permit, now, mutation):
        with self.lifecycle.transaction() as conn:
            row = self.require_command(conn, command, mutation=mutation)
            if not mutation and self.lease.mode != ExecutionMode.RECONCILE:
                raise ContractError(
                    "Uncertain effects require a verified recovery lease"
                )
            if (
                not mutation
                and self.lease.mode == ExecutionMode.RECONCILE
                and command.fingerprint not in row[7]
            ):
                raise ContractError("Recovery proof does not include this effect")

    def _row(self, conn, command):
        row = conn.execute(
            """SELECT fingerprint,command_document,status,revision,observation_document,
            environment_id,resource_id,operation_id FROM sova_control.effects
            WHERE tenant_id=%s AND application_id=%s AND idempotency_key=%s""",
            (self.lease.tenant_id, self.lease.application_id, command.idempotency_key),
        ).fetchone()
        if not row:
            return None
        stored = EffectCommand.from_document(row[1])
        if (
            stored.fingerprint != row[0]
            or stored.scope.tenant_id != self.lease.tenant_id
            or stored.scope.application_id != self.lease.application_id
            or (
                stored.scope.environment_id,
                stored.scope.resource_id,
                stored.operation_id,
            )
            != (row[5], row[6], row[7])
            or stored.idempotency_key != command.idempotency_key
        ):
            raise ContractError("Stored effect integrity mismatch")
        if stored.fingerprint != command.fingerprint:
            # Reuse only completed receipts under a strictly newer epoch and
            # otherwise identical intent. Never restamp or replay unknown work.
            if not (
                row[2] == str(EffectStatus.APPLIED)
                and stored.fencing_epoch < command.fencing_epoch
                and stored.intent_fingerprint == command.intent_fingerprint
            ):
                raise EffectConflict("Idempotency key has different effect input")
        return row

    @staticmethod
    def _decode(row):
        observation = None
        if row[4]:
            data = row[4]
            observation = EffectObservation(
                ResourceScope(**data["scope"]),
                data["command_digest"],
                EffectStatus(data["status"]),
                datetime.fromisoformat(data["observed_at"]),
                data["evidence_json"],
            )
        return EffectRecord(
            EffectCommand.from_document(row[1]),
            EffectStatus(row[2]),
            row[3],
            observation,
        )

    def _event(self, conn, command, revision, status, observation=None):
        conn.execute(
            """INSERT INTO sova_control.effect_events
            (tenant_id,application_id,idempotency_key,revision,status,observation_document)
            VALUES(%s,%s,%s,%s,%s,%s)""",
            (
                self.lease.tenant_id,
                self.lease.application_id,
                command.idempotency_key,
                revision,
                str(status),
                Jsonb(observation) if observation else None,
            ),
        )

    def reserve(self, command):
        with self.lifecycle.transaction() as conn:
            self.require_command(conn, command, mutation=True)
            row = self._row(conn, command)
            if row:
                return self._decode(row)
            try:
                conn.execute(
                    """INSERT INTO sova_control.effects
                    (tenant_id,application_id,environment_id,resource_id,operation_id,idempotency_key,
                     fingerprint,command_document,status,revision)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'prepared',1)""",
                    (
                        self.lease.tenant_id,
                        self.lease.application_id,
                        command.scope.environment_id,
                        command.scope.resource_id,
                        command.operation_id,
                        command.idempotency_key,
                        command.fingerprint,
                        Jsonb(command.document),
                    ),
                )
            except UniqueViolation as error:
                raise EffectConflict("Unresolved effect holds resource") from error
            self._event(conn, command, 1, EffectStatus.PREPARED)
            return self._decode(self._row(conn, command))

    def get(self, command):
        with self.lifecycle.transaction() as conn:
            self.require_command(conn, command, mutation=False)
            row = self._row(conn, command)
            if not row:
                raise EffectConflict("Effect not registered")
            return self._decode(row)

    def transition(
        self, command, expected_revision, expected_status, status, observation=None
    ):
        if type(expected_revision) is not int or expected_revision < 1:
            raise ContractError("Positive effect revision required")
        if (
            not isinstance(expected_status, EffectStatus)
            or not isinstance(status, EffectStatus)
            or status not in _TRANSITIONS.get(expected_status, set())
        ):
            raise ContractError("Invalid effect transition")
        if observation is not None and (
            not isinstance(observation, EffectObservation)
            or observation.scope != command.scope
            or observation.command_digest != command.fingerprint
            or observation.status != status
        ):
            raise ContractError("Effect evidence binding mismatch")
        if status == EffectStatus.APPLIED and observation is None:
            raise ContractError("Applied effect needs evidence")
        data = None
        if observation:
            data = {
                **asdict(observation),
                "observed_at": observation.observed_at.isoformat(),
                "status": str(observation.status),
            }
        with self.lifecycle.transaction() as conn:
            # Completion is bookkeeping, not a new provider call. A still-live
            # owner may record an issued effect after approval revocation/hold.
            # Only the dispatch transition requires a currently valid approval.
            grant = self.require_command(
                conn, command, mutation=status == EffectStatus.IN_FLIGHT
            )
            if (
                self.lease.mode == ExecutionMode.MUTATE
                and command.fencing_epoch != self.lease.epoch
            ):
                raise ContractError("Old epoch cannot complete an effect")
            if self.lease.mode == ExecutionMode.RECONCILE:
                if command.fingerprint not in grant[7] or not (
                    (
                        expected_status
                        in (EffectStatus.IN_FLIGHT, EffectStatus.UNKNOWN)
                        and status in (EffectStatus.APPLIED, EffectStatus.UNKNOWN)
                    )
                    or (
                        expected_status == EffectStatus.PREPARED
                        and status == EffectStatus.NOT_APPLIED
                    )
                ):
                    raise ContractError(
                        "Recovery lease permits only bound readback or unissued cancellation"
                    )
            self._row(conn, command)
            changed = conn.execute(
                """UPDATE sova_control.effects SET status=%s,revision=revision+1,observation_document=%s
                WHERE tenant_id=%s AND application_id=%s AND idempotency_key=%s
                  AND fingerprint=%s AND revision=%s AND status=%s RETURNING revision""",
                (
                    str(status),
                    Jsonb(data) if data else None,
                    self.lease.tenant_id,
                    self.lease.application_id,
                    command.idempotency_key,
                    command.fingerprint,
                    expected_revision,
                    str(expected_status),
                ),
            ).fetchone()
            if not changed:
                raise EffectConflict("Effect revision or owner changed")
            self._event(conn, command, changed[0], status, data)
            return self._decode(self._row(conn, command))
