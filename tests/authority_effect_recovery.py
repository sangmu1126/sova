"""Run a durable local test effect and settle a lost acknowledgement."""

from datetime import timedelta
from hashlib import sha256
import subprocess
import sys

import pytest

from sova.adapters.postgres_effects import PostgresEffectJournal
from sova.application.effects import EffectExecutor, UncertainEffect
from sova.application.execution_recovery import ExecutionRecovery
from sova.domain.contracts import ContractError, EffectObservation, EffectStatus, canonical_json
from sova.domain.execution import ExecutionMode, QuiescenceProof, pending_digest
from sova.domain.handoff_authority import EffectOutcome, HandoffState
from sova.ports.execution import RecoveryRequired
from support import permit_for


_COMMIT_THEN_EXIT = """
import os
from pathlib import Path
import sys

with Path(sys.argv[1]).open("a", encoding="ascii") as artifact:
    artifact.write("staged\\n")
    artifact.flush()
    os.fsync(artifact.fileno())
os._exit(44)
"""


class LocalStageArtifact:
    """The test subprocess performs one synchronous write without replying."""

    def __init__(self, command, path):
        self.adapter_id = command.adapter_id
        self.intent = command.intent_fingerprint
        self.path = path
        self.process_exits, self.readbacks = [], 0

    def validate(self, command):
        if command.action != "stage_target" or command.intent_fingerprint != self.intent:
            raise ContractError("The test artifact is bound to one stage_target intent")

    def apply(self, command):
        result = subprocess.run([sys.executable, "-c", _COMMIT_THEN_EXIT, str(self.path)],
                                timeout=5, check=False, stdin=subprocess.DEVNULL)
        self.process_exits.append(result.returncode)
        if result.returncode != 44:
            raise ContractError("Test subprocess did not reach the lost-acknowledgement boundary")
        raise ConnectionError("Test subprocess did not return an acknowledgement")

    def readback(self, command, now):
        self.readbacks += 1
        content = self.path.read_bytes()
        status = EffectStatus.APPLIED if content == b"staged\n" else EffectStatus.UNKNOWN
        return EffectObservation(command.scope, command.fingerprint, status, now,
                                 canonical_json({"artifact_sha256": sha256(content).hexdigest()}))


def qualify_resumed_effect(handoff, ownership, lease, command, resumed, artifact_path):
    revision, plan, coordinator = (handoff[key] for key in ("revision", "plan", "coordinator"))
    authority, lifecycle = handoff["store"], handoff["lifecycle"]
    app, operation = command.scope.application_id, command.operation_id
    adapter = LocalStageArtifact(command, artifact_path)

    def executor(current_lease):
        journal = PostgresEffectJournal(ownership, current_lease)
        return EffectExecutor(journal, authorize=journal.authorize,
                              before_dispatch=lambda issued: coordinator.require_current_dispatch(revision, plan, issued))

    worker = executor(lease)
    assert worker.journal.get(command).status == EffectStatus.PREPARED
    with pytest.raises(UncertainEffect):
        worker.execute(command, permit_for(command), adapter)
    assert adapter.process_exits == [44] and adapter.readbacks == 0
    assert artifact_path.read_bytes() == b"staged\n"
    unknown = worker.journal.get(command)
    assert unknown.status == EffectStatus.UNKNOWN
    held = coordinator.advance_from_ledger(revision, plan, effect=unknown, actor_id="replacement-worker")
    assert held.state == HandoffState.SAFE_HOLD and held.next_operation == resumed.next_operation
    with pytest.raises(UncertainEffect, match="cannot be replayed"):
        worker.execute(command, permit_for(command), adapter)

    ownership.retire_after_uncertainty(lease, command)
    with pytest.raises(RecoveryRequired):
        ownership.acquire(app, operation, "unverified-successor")
    with lifecycle.transaction() as conn:
        pending = ownership.pending(conn, app)
        observed_at, = conn.execute("SELECT clock_timestamp()").fetchone()
    assert pending == (command.fingerprint,)
    # The independent fixture checks a joined subprocess and a synchronous file
    # write. This qualification does not issue a remote worker settlement proof.
    observation = {"process_exits": adapter.process_exits, "artifact": sha256(artifact_path.read_bytes()).hexdigest()}
    proof = QuiescenceProof(
        lease.tenant_id, app, operation, lease.epoch, pending_digest(pending),
        sha256(canonical_json(observation).encode()).hexdigest(), observed_at, observed_at + timedelta(minutes=1),
    )

    def authenticate(candidate):
        if (candidate != proof or adapter.process_exits != [44] or artifact_path.read_bytes() != b"staged\n"):
            raise ContractError("Local test subprocess settlement does not match")

    recovery = ExecutionRecovery(ownership, authenticate_proof=authenticate).acquire(proof, "local-observer")
    assert recovery.mode == ExecutionMode.RECONCILE
    observer = executor(recovery)
    with pytest.raises(ContractError, match="epoch cannot mutate"):
        observer.execute(command, permit_for(command), adapter)
    settled = observer.reconcile(command, permit_for(command), adapter)
    assert settled.command == command and settled.status == EffectStatus.APPLIED
    assert settled.observation.command_digest == command.fingerprint
    assert adapter.readbacks == 1 and adapter.process_exits == [44]
    ownership.release(recovery)

    for obligation_id in handoff["ops"][held.next_operation]["required_evidence"]:
        handoff["prove"](obligation_id)
    advanced = coordinator.reconcile(
        revision, plan, outcome=EffectOutcome.EFFECT_CONFIRMED, actor_id="local-observer",
    )
    assert advanced.state == HandoffState.TARGET_PREPARED and advanced.next_operation == resumed.next_operation + 1
    assert authority.current(app, advanced.unit_digest) == advanced
    assert handoff["witness"].latest(app, advanced.unit_digest) == advanced.document
    with pytest.raises(ContractError, match="another plan step"):
        coordinator.advance_from_ledger(revision, plan, effect=settled, actor_id="local-observer")

    following = ownership.acquire(app, operation, "following-worker")
    duplicate = plan.command(command.step_id, operation_id=operation, epoch=following.epoch)
    assert executor(following).execute(duplicate, permit_for(duplicate), adapter) == settled
    ownership.release(following)
    recorded = artifact_path.read_bytes().splitlines()
    assert recorded == [b"staged"] and adapter.process_exits == [44] and adapter.readbacks == 1
    with lifecycle.transaction() as conn:
        events = conn.execute(
            """SELECT status FROM sova_control.effect_events
            WHERE tenant_id=%s AND application_id=%s AND idempotency_key=%s ORDER BY revision""",
            (lease.tenant_id, app, command.idempotency_key),
        ).fetchall()
    statuses = [status for status, in events]
    assert statuses == [str(status) for status in (
        EffectStatus.PREPARED, EffectStatus.IN_FLIGHT, EffectStatus.UNKNOWN, EffectStatus.APPLIED,
    )]
    return {
        "effect_journal_statuses": statuses,
        "subprocess_exit": adapter.process_exits[0],
        "applied_artifacts": len(recorded),
        "readbacks": adapter.readbacks,
        "authority_state": str(advanced.state),
        "authority_step_delta": advanced.next_operation - resumed.next_operation,
        "replay_blocked_during_uncertainty": True,
        "recovery_lease_mutation_denied": True,
        "historical_receipt_reused": True,
    }
