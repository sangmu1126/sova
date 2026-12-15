"""Authority witness on a locally run S3-compatible store with Object Lock.

The store enforces compliance-mode retention itself: these tests try to
delete, shorten, hide and rewrite witnessed entries for real. Every entry is
locked for an hour in a disposable container; nothing outside it is touched.
"""

from contextlib import closing
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
from uuid import uuid4

from authority_effect_recovery import qualify_resumed_effect
from authority_restore_support import register_restore_observer
from authority_write_transport import interrupted_witness_put
from botocore.exceptions import ClientError, ConnectionClosedError, ReadTimeoutError
from handoff_support import admitted_handoff
import psycopg
from psycopg.types.json import Jsonb
import pytest

from sova.adapters.postgres_effects import PostgresEffectJournal
from sova.adapters.postgres_execution import PostgresExecutionOwnership
from sova.adapters.postgres_operations import PostgresOperationRepository
from sova.adapters.s3_authority_witness import S3ObjectLockAuthorityWitness
from sova.domain.contracts import ContractError, EffectStatus, canonical_json
from sova.domain.handoff_authority import (
    ROLLBACK_RECOVERY,
    AuthorityRollbackDetected,
    EffectOutcome,
    HandoffState,
)
from sova.domain.operations import OperationRequest
from sova.ports.operations import LeaseLost
from sova.service.config import LedgerConfig

pytestmark = pytest.mark.s3
APP, UNIT = "orders", "a" * 64
HOUR = timedelta(hours=1)


@pytest.fixture
def store(s3_stores):
    client = s3_stores["root"]("target")
    bucket = "witness-" + uuid4().hex[:12]
    client.create_bucket(Bucket=bucket, ObjectLockEnabledForBucket=True)
    return client, bucket


def witness(store, **kwargs):
    client, bucket = store
    w = S3ObjectLockAuthorityWitness(client, bucket, tenant_id="tenant-a", retention=HOUR,
                                     **kwargs)
    w.require_locked_bucket()
    return w


def versions(store):
    client, bucket = store
    return client.list_object_versions(Bucket=bucket).get("Versions", [])


def test_entries_chain_and_cannot_be_deleted_or_shortened(store):
    w = witness(store)
    assert w.latest(APP, UNIT) is None
    for revision in (1, 2, 3):
        w.append(APP, UNIT, "transition", {"revision": revision})
    assert w.latest(APP, UNIT) == {"revision": 3}
    client, bucket = store
    first = sorted(versions(store), key=lambda v: v["Key"])[0]
    with pytest.raises(ClientError, match="AccessDenied"):
        client.delete_object(Bucket=bucket, Key=first["Key"], VersionId=first["VersionId"])
    with pytest.raises(ClientError, match="AccessDenied"):
        client.put_object_retention(
            Bucket=bucket, Key=first["Key"], VersionId=first["VersionId"],
            Retention={"Mode": "COMPLIANCE",
                       "RetainUntilDate": datetime.now(UTC) + timedelta(minutes=1)})
    assert w.latest(APP, UNIT) == {"revision": 3}


def test_a_hidden_tail_stops_the_witness(store):
    w = witness(store)
    w.append(APP, UNIT, "opened", {"revision": 1})
    w.append(APP, UNIT, "transition", {"revision": 2})
    client, bucket = store
    latest = sorted(v["Key"] for v in versions(store))[-1]
    client.delete_object(Bucket=bucket, Key=latest)  # a delete marker, not a deletion
    with pytest.raises(ContractError, match="hidden"):
        w.latest(APP, UNIT)
    with pytest.raises(ContractError, match="hidden"):
        w.append(APP, UNIT, "transition", {"revision": 3})


def test_an_incomplete_listing_cannot_return_an_older_authority_record(store, monkeypatch):
    w = witness(store)
    w.append(APP, UNIT, "opened", {"revision": 1})
    w.append(APP, UNIT, "transition", {"revision": 2})
    client, bucket = store
    assert w.latest(APP, UNIT) == {"revision": 2}

    class PrematurelyTerminatedListing:
        def paginate(self, **params):
            first = client.list_object_versions(MaxKeys=1, **params)
            assert first["Name"] == bucket and first["IsTruncated"] is True
            assert len(first["Versions"]) == 1
            yield first

    monkeypatch.setattr(client, "get_paginator", lambda _operation: PrematurelyTerminatedListing())
    with pytest.raises(ContractError, match="before its final page"):
        w.latest(APP, UNIT)
    with pytest.raises(ContractError, match="before its final page"):
        w.append(APP, UNIT, "transition", {"revision": 3})
    assert len(versions(store)) == 2


def test_a_rewritten_entry_stops_the_witness(store):
    w = witness(store)
    w.append(APP, UNIT, "opened", {"revision": 1})
    client, bucket = store
    key = versions(store)[0]["Key"]
    client.put_object(Bucket=bucket, Key=key, Body=b'{"record": {"revision": 9}}')
    with pytest.raises(ContractError, match="rewritten"):
        w.latest(APP, UNIT)


def test_a_concurrent_append_is_refused_not_overwritten(store):
    first, second = witness(store), witness(store)
    first.append(APP, UNIT, "opened", {"revision": 1})
    original = first._chain

    def raced(application_id, unit_digest):
        chain = original(application_id, unit_digest)
        second.append(APP, UNIT, "transition", {"revision": 2, "by": "second"})
        return chain

    first._chain = raced
    with pytest.raises(ContractError, match="append refused"):
        first.append(APP, UNIT, "transition", {"revision": 2, "by": "first"})
    assert witness(store).latest(APP, UNIT) == {"revision": 2, "by": "second"}


def configured_witness(postgres_database, bucket, endpoint, ca_file=None):
    access, secret = os.environ["SOVA_TEST_S3_ROOT"].split(":", 1)
    settings = {"endpoint": endpoint, "addressing_style": "path", "retention_seconds": 3600,
                "access_key_id": access, "secret_access_key": secret}
    if ca_file is not None:
        settings["ca_file"] = str(ca_file)
    return LedgerConfig(
        database_url=postgres_database[0], registry_verifier_version="fixture-registry",
        evidence_verifier="fixture-verifier", evidence_issuer="fixture-issuer",
        witness=f"s3://{bucket}", witness_s3=settings,
    ).witness_for()


def write_connection_receipt(phase, receipt):
    if directory := os.environ.get("SOVA_TEST_QUALIFICATION_ARTIFACTS"):
        with (Path(directory) / f"authority-connection-loss-{phase}.json").open("x") as output:
            json.dump(receipt, output, sort_keys=True)
            output.write("\n")


@pytest.mark.postgres
def test_a_lost_witness_put_reply_commits_matching_authority_once(
    postgres_database, now, store, monkeypatch,
):
    client, bucket = store
    endpoint = client.meta.endpoint_url
    ca_file = os.environ["SOVA_TEST_S3_CA_FILE"] if endpoint.startswith("https://") else None
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost,::1")
    factory = configured_witness(postgres_database, bucket, endpoint, ca_file)
    handoff = admitted_handoff(postgres_database, now, witness_for=factory)
    writer = handoff["witness"].write_client
    writes = []
    requests = []

    def count_request(**_):
        requests.append("PUT")

    def lose_reply(parsed, **_):
        writes.append(parsed["VersionId"])
        raise ConnectionClosedError(endpoint_url=endpoint)

    writer.meta.events.register("before-send.s3.PutObject", count_request)
    writer.meta.events.register("after-call.s3.PutObject", lose_reply)
    assert writer.meta.config.retries["total_max_attempts"] == 1
    opened = handoff["coordinator"].open(
        handoff["revision"], handoff["plan"], actor_id="coordinator",
    )
    assert requests == ["PUT"]
    assert len(writes) == 1
    assert [version["VersionId"] for version in versions(store)] == writes
    assert handoff["witness"].latest(handoff["app"], opened.unit_digest) == opened.document
    history = handoff["store"].history(handoff["app"], opened.unit_digest)
    assert [(revision, action) for revision, action, _, _ in history] == [(1, "opened")]


@pytest.mark.postgres
@pytest.mark.parametrize("forward", [True, False], ids=["after-storage", "before-storage"])
def test_a_closed_witness_tls_connection_settles_only_a_retained_write(
    postgres_database, now, store, monkeypatch, tmp_path, forward,
):
    client, bucket = store
    endpoint = client.meta.endpoint_url
    upstream_ca = os.environ["SOVA_TEST_S3_CA_FILE"] if endpoint.startswith("https://") else None
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost,::1")
    factory = configured_witness(postgres_database, bucket, endpoint, upstream_ca)
    handoff = admitted_handoff(postgres_database, now, witness_for=factory)
    unit = json.loads(handoff["revision"].canonical)["unit"]["unit_digest"]
    witnessed = handoff["witness"]
    original_writer = witnessed.write_client
    sdk_errors = []

    def observe(caught_exception, attempts, **_):
        sdk_errors.append((type(caught_exception), attempts))

    with (
        closing(witnessed.client),
        closing(original_writer),
        interrupted_witness_put(endpoint, bucket, tmp_path, forward=forward, upstream_ca=upstream_ca)
        as (fault_endpoint, fault_ca, requests, replies, dropped_reads),
    ):
        fault_client = configured_witness(postgres_database, bucket, fault_endpoint, fault_ca)(handoff["tenant"])
        with closing(fault_client.client), closing(fault_client.write_client) as writer:
            writer.meta.events.register("needs-retry.s3.PutObject", observe)
            witnessed.write_client = writer
            if forward:
                opened = handoff["coordinator"].open(
                    handoff["revision"], handoff["plan"], actor_id="coordinator",
                )
                assert len(replies) == 1
                status, version = replies[0]
                assert status == 200 and version not in {None, "", "null"}
                retained = versions(store)
                assert [row["VersionId"] for row in retained] == [version]
                assert handoff["store"].current(handoff["app"], unit) == opened
                assert witnessed.latest(handoff["app"], unit) == opened.document
            else:
                with pytest.raises(ContractError, match="append could not be confirmed"):
                    handoff["coordinator"].open(
                        handoff["revision"], handoff["plan"], actor_id="coordinator",
                    )
                retained = versions(store)
                assert replies == [] and retained == []
                assert handoff["store"].current(handoff["app"], unit) is None
            assert requests == ["PUT"]
            assert dropped_reads == []
            assert sdk_errors == [(ConnectionClosedError, 1)]
            history = handoff["store"].history(handoff["app"], unit)
            assert [(rev, action) for rev, action, _, _ in history] == ([(1, "opened")] if forward else [])
            write_connection_receipt("after-storage" if forward else "before-storage", {
                "fault": "tls_socket_closed_before_final_http_response",
                "downstream_put_requests": len(requests),
                "sdk_error_type": sdk_errors[0][0].__name__,
                "sdk_attempts": sdk_errors[0][1],
                "store_http_status": replies[0][0] if replies else None,
                "retained_versions": len(retained),
                "postgres_decisions": len(history),
            })


@pytest.mark.postgres
def test_a_witness_readback_outage_requires_recovery_after_connectivity_returns(
    postgres_database, now, store, monkeypatch, tmp_path,
):
    client, bucket = store
    endpoint = client.meta.endpoint_url
    upstream_ca = os.environ["SOVA_TEST_S3_CA_FILE"] if endpoint.startswith("https://") else None
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost,::1")
    factory = configured_witness(postgres_database, bucket, endpoint, upstream_ca)
    handoff = admitted_handoff(postgres_database, now, witness_for=factory)
    app = handoff["app"]
    revision, plan, coordinator = (handoff[key] for key in ("revision", "plan", "coordinator"))
    unit = json.loads(revision.canonical)["unit"]["unit_digest"]
    direct = handoff["witness"]
    authority = handoff["store"]
    lifecycle = handoff["lifecycle"]
    approval_id = handoff["approval_id"]
    approval = lifecycle.get_approval(app, approval_id)
    operation = "witness-outage-recovery"
    PostgresOperationRepository(lifecycle).submit(OperationRequest(
        handoff["tenant"], app, operation, plan.plan_id, plan.fingerprint,
        approval_id, approval.revision, "operator", "witness-outage-qualification",
    ))
    ownership = PostgresExecutionOwnership(lifecycle)
    old_lease = ownership.acquire(app, operation, "old-worker", lease_seconds=180)
    opened = coordinator.open(revision, plan, actor_id="coordinator")
    old_command = coordinator.next_command(revision, plan, operation_id=operation, epoch=old_lease.epoch)

    with (
        closing(direct.client), closing(direct.write_client),
        interrupted_witness_put(endpoint, bucket, tmp_path, forward=True, upstream_ca=upstream_ca,
                                drop_confirmation=True)
        as (fault_endpoint, fault_ca, requests, replies, dropped_reads),
    ):
        fault = configured_witness(postgres_database, bucket, fault_endpoint, fault_ca)(handoff["tenant"])
        with closing(fault.client), closing(fault.write_client):
            authority.witness = fault
            try:
                with pytest.raises(ContractError, match="append could not be confirmed") as unavailable:
                    coordinator.apply_effect(
                        revision, plan, operation_id=old_command.step_id,
                        outcome=EffectOutcome.EFFECT_UNKNOWN, actor_id="coordinator",
                    )
                assert isinstance(unavailable.value.__cause__, ConnectionClosedError)
                assert requests == ["PUT"] and len(dropped_reads) >= 1
                assert len(replies) == 1 and replies[0][0] == 200
                before_recovery = authority.history(app, unit)
                assert [(rev, action) for rev, action, _, _ in before_recovery] == [(opened.revision, "opened")]
            finally:
                authority.witness = direct

        retained = versions(store)
        assert len(retained) == 2
        assert replies[0][1] in {row["VersionId"] for row in retained}
        with pytest.raises(AuthorityRollbackDetected):
            authority.current(app, unit)
        previous = direct.latest(app, unit)
        assert previous is not None
        with lifecycle.transaction() as conn:
            ownership.require_current(conn, old_lease)
        recovered = authority.recover(app, unit, revision, actor_id="recovery")
        assert recovered.state == HandoffState.SAFE_HOLD and recovered.reason == ROLLBACK_RECOVERY
        assert recovered.epoch == previous["epoch"] + 1 and recovered.revision == previous["revision"] + 1
        assert authority.current(app, unit) == recovered
        with pytest.raises(LeaseLost):
            ownership.renew(old_lease)
        with pytest.raises(ContractError, match="does not allow a new command"):
            coordinator.next_command(revision, plan, operation_id=operation, epoch=old_lease.epoch)
        outcome = EffectOutcome.EFFECT_NOT_APPLIED
        with pytest.raises(ContractError, match="Fresh signed rollback settlement"):
            coordinator.reconcile(revision, plan, outcome=outcome, actor_id="coordinator")

        attest = register_restore_observer(coordinator, handoff["connect"], recovered, plan)
        attest(EffectOutcome.EFFECT_CONFIRMED)
        with pytest.raises(ContractError, match="Fresh signed rollback settlement"):
            coordinator.reconcile(revision, plan, outcome=outcome, actor_id="coordinator")
        attest(outcome, observed_at=authority.rollback_hold_started(recovered) - timedelta(seconds=1))
        with pytest.raises(ContractError, match="Fresh signed rollback settlement"):
            coordinator.reconcile(revision, plan, outcome=outcome, actor_id="coordinator")
        assert authority.current(app, unit) == recovered
        attest(outcome)
        resumed = coordinator.reconcile(revision, plan, outcome=outcome, actor_id="coordinator")
        assert resumed.state == opened.state and resumed.next_operation == opened.next_operation
        assert resumed.epoch == recovered.epoch
        assert authority.current(app, unit) == resumed and direct.latest(app, unit) == resumed.document
        handoff["complete_feeds"]()

        with pytest.raises(LeaseLost):
            PostgresEffectJournal(ownership, old_lease).reserve(old_command)
        new_lease = ownership.acquire(app, operation, "replacement-worker")
        assert new_lease.epoch > old_lease.epoch and new_lease.token != old_lease.token
        new_journal = PostgresEffectJournal(ownership, new_lease)
        with pytest.raises(ContractError, match="epoch cannot mutate"):
            new_journal.reserve(old_command)
        with lifecycle.transaction() as conn:
            assert ownership.pending(conn, app) == ()
        replacement = coordinator.next_command(revision, plan, operation_id=operation, epoch=new_lease.epoch)
        assert replacement.step_id == old_command.step_id and replacement.fencing_epoch == new_lease.epoch
        coordinator.require_current_dispatch(revision, plan, replacement)
        assert new_journal.reserve(replacement).status == EffectStatus.PREPARED
        assert [(rev, action) for rev, action, _, _ in authority.history(app, unit)] == [
            (opened.revision, "opened"), (recovered.revision, "recovery_incarnation"),
            (resumed.revision, "reconciled"),
        ]
        assert len(versions(store)) == 4
        effect_receipt = qualify_resumed_effect(
            handoff, ownership, new_lease, replacement, resumed, postgres_database,
        )
        assert len(versions(store)) == 6
        write_connection_receipt("readback-outage", {
            "fault": "tls_socket_closed_during_write_and_confirmation",
            "downstream_put_requests": len(requests),
            "confirmation_connections_closed": len(dropped_reads),
            "store_http_status": replies[0][0],
            "retained_versions_before_recovery": len(retained),
            "postgres_transitions_before_recovery": len(before_recovery) - 1,
            "recovered_state": str(recovered.state),
            "recovery_epoch_delta": recovered.epoch - previous["epoch"],
            "missing_proof_denied": True,
            "different_outcome_proof_denied": True,
            "proof_before_hold_denied": True,
            "fresh_signed_proof_resumed_same_step": True,
            "old_lease_current_before_recovery": True,
            "old_lease_denied": True,
            "old_command_under_replacement_lease_denied": True,
            "replacement_command_prepared": True,
            "resumed_effect": effect_receipt,
        })


def test_a_preexisting_locked_entry_without_append_metadata_is_read_and_extended(store):
    w = witness(store)
    client, bucket = store
    entry = {"tenant_id": "tenant-a", "application_id": APP, "unit_digest": UNIT,
             "action": "opened", "record": {"revision": 1}, "seq": 1, "prev": "0" * 64}
    client.put_object(
        Bucket=bucket, Key=w._prefix(APP, UNIT) + "000000000001.json",
        Body=canonical_json(entry).encode(), ObjectLockMode="COMPLIANCE",
        ObjectLockRetainUntilDate=datetime.now(UTC) + HOUR,
    )
    assert w.latest(APP, UNIT) == {"revision": 1}
    w.append(APP, UNIT, "transition", {"revision": 2})
    assert w.latest(APP, UNIT) == {"revision": 2}
    assert len(versions(store)) == 2


@pytest.mark.parametrize("concurrent_write", [False, True], ids=["absent", "identical-competing-write"])
def test_an_ambiguous_append_requires_its_own_retained_version(store, monkeypatch, concurrent_write):
    client, _ = store
    first, other = witness(store), witness(store)
    put = client.put_object
    payload = {"revision": 1}
    attempts = 0

    def uncertain(**kwargs):
        nonlocal attempts
        attempts += 1
        if concurrent_write:
            with monkeypatch.context() as other_writer:
                other_writer.setattr(client, "put_object", put)
                other.append(APP, UNIT, "opened", payload)
        raise ReadTimeoutError(endpoint_url=client.meta.endpoint_url)

    message = "identity does not match" if concurrent_write else "could not be confirmed"
    with monkeypatch.context() as lost_reply:
        lost_reply.setattr(client, "put_object", uncertain)
        with pytest.raises(ContractError, match=message):
            first.append(APP, UNIT, "opened", payload)
    assert attempts == 1
    assert first.latest(APP, UNIT) == (payload if concurrent_write else None)
    assert len(versions(store)) == int(concurrent_write)


def test_unlocked_storage_or_entries_are_not_a_witness(s3_stores, store):
    client = s3_stores["root"]("target")
    plain = "plain-" + uuid4().hex[:12]
    client.create_bucket(Bucket=plain)
    with pytest.raises(ContractError, match="without Object Lock"):
        S3ObjectLockAuthorityWitness(client, plain, tenant_id="tenant-a",
                                     retention=HOUR).require_locked_bucket()
    w = witness(store)
    w.append(APP, UNIT, "opened", {"revision": 1})
    _, previous, _ = w._chain(APP, UNIT)
    _, bucket = store
    client.put_object(  # a well-formed next entry, written without a lock
        Bucket=bucket, Key=w._prefix(APP, UNIT) + "000000000002.json",
        Body=json.dumps({"tenant_id": "tenant-a", "seq": 2, "prev": previous,
                         "record": {"revision": 2}}).encode())
    with pytest.raises(ContractError, match="not locked"):
        w.latest(APP, UNIT)


def test_listing_and_append_apply_the_same_capacity_limit(store):
    w = witness(store, max_entries=1)
    w.append(APP, UNIT, "opened", {"revision": 1})
    with pytest.raises(ContractError, match="longer than its bound"):
        w.append(APP, UNIT, "transition", {"revision": 2})
    assert w.latest(APP, UNIT) == {"revision": 1}
    assert len(versions(store)) == 1


def test_a_compliance_reader_rejects_a_governance_only_record(store):
    witness(store, mode="GOVERNANCE").append(APP, UNIT, "opened", {"revision": 1})
    with pytest.raises(ContractError, match="requires compliance-mode retention"):
        witness(store).latest(APP, UNIT)


@pytest.mark.parametrize("field,value", [
    ("application_id", "other-app"), ("unit_digest", "b" * 64),
    ("tenant_id", "other-tenant"), ("seq", True), ("record", []),
])
def test_record_requires_exact_scope_and_shape(store, field, value):
    w = witness(store)
    client, bucket = store
    entry = {"tenant_id": "tenant-a", "application_id": APP, "unit_digest": UNIT,
             "action": "opened", "record": {"revision": 1}, "seq": 1, "prev": "0" * 64}
    entry[field] = value
    client.put_object(Bucket=bucket, Key=w._prefix(APP, UNIT) + "000000000001.json",
                      Body=canonical_json(entry).encode(), ObjectLockMode="COMPLIANCE",
                      ObjectLockRetainUntilDate=datetime.now(UTC) + HOUR)
    with pytest.raises(ContractError, match="chain is broken"):
        w.latest(APP, UNIT)


def test_locked_non_object_is_rejected_instead_of_raising_an_unexpected_error(store):
    w = witness(store)
    client, bucket = store
    client.put_object(Bucket=bucket, Key=w._prefix(APP, UNIT) + "000000000001.json",
                      Body=b'[{"revision":1}]', ObjectLockMode="COMPLIANCE",
                      ObjectLockRetainUntilDate=datetime.now(UTC) + HOUR)
    with pytest.raises(ContractError, match="chain is broken"):
        w.latest(APP, UNIT)


def test_append_compares_retained_body_and_stops_on_disagreement(store, monkeypatch):
    w = witness(store)
    read = w._locked_body

    def inconsistent_read(key, version):
        _, mode, lock_until, append_id = read(key, version)
        return b'{}', mode, lock_until, append_id

    with monkeypatch.context() as stub:
        stub.setattr(w, "_locked_body", inconsistent_read)
        with pytest.raises(ContractError, match="differs after append"):
            w.append(APP, UNIT, "opened", {"revision": 1})
    assert w.latest(APP, UNIT) == {"revision": 1}


def test_a_retained_version_read_failure_leaves_the_write_unconfirmed(store, monkeypatch):
    w = witness(store)
    client, _ = store

    def lose_version_read(**_):
        raise ReadTimeoutError(endpoint_url=client.meta.endpoint_url)

    with monkeypatch.context() as fault:
        fault.setattr(client, "get_object", lose_version_read)
        with pytest.raises(ContractError, match="append could not be confirmed") as unconfirmed:
            w.append(APP, UNIT, "opened", {"revision": 1})
        assert isinstance(unconfirmed.value.__cause__, ReadTimeoutError)

    assert len(versions(store)) == 1
    assert w.latest(APP, UNIT) == {"revision": 1}


def test_oversized_locked_record_is_refused(store):
    w = witness(store)
    client, bucket = store
    client.put_object(Bucket=bucket, Key=w._prefix(APP, UNIT) + "000000000001.json",
                      Body=b"x" * 262145, ObjectLockMode="COMPLIANCE",
                      ObjectLockRetainUntilDate=datetime.now(UTC) + HOUR)
    with pytest.raises(ContractError, match="exceeds its size bound"):
        w.latest(APP, UNIT)


def test_a_latest_entry_past_its_retention_is_not_trusted(store):
    w = witness(store)
    w.append(APP, UNIT, "opened", {"revision": 1})
    later = witness(store, clock=lambda: datetime.now(UTC) + HOUR + timedelta(minutes=5))
    with pytest.raises(ContractError, match="no longer locked"):
        later.latest(APP, UNIT)
    with pytest.raises(ContractError):
        S3ObjectLockAuthorityWitness(store[0], store[1], tenant_id="tenant-a",
                                     retention=timedelta(minutes=5))


@pytest.mark.postgres
def test_a_restored_authority_database_is_caught_by_the_locked_witness(
        postgres_database, now, store):
    """AT-33 with the witness on locked object storage instead of a file."""
    h = admitted_handoff(postgres_database, now, witness_for=lambda tenant: (
        S3ObjectLockAuthorityWitness(store[0], store[1], tenant_id=tenant, retention=HOUR)))
    h["coordinator"].open(h["revision"], h["plan"], actor_id="coordinator")
    for op in h["ops"]:
        if op["kind"] == "copy_content":
            break
        for obligation_id in op["required_evidence"]:
            h["prove"](obligation_id)
        h["coordinator"].apply_effect(h["revision"], h["plan"],
                                      operation_id=op["operation_id"],
                                      outcome=EffectOutcome.EFFECT_CONFIRMED,
                                      actor_id="coordinator")
    unit = json.loads(h["revision"].canonical)["unit"]["unit_digest"]
    latest = h["witness"].latest(h["app"], unit)
    old = next(r for rev, _, _, r in h["store"].history(h["app"], unit) if rev == 2)
    with psycopg.connect(postgres_database[0]) as conn:  # point-in-time restore
        conn.execute(
            "UPDATE sova_control.handoff_authority SET revision=%s,state=%s,document=%s "
            "WHERE tenant_id=%s AND unit_digest=%s",
            (old.revision, str(old.state), Jsonb(old.document), h["tenant"], unit))
    with pytest.raises(AuthorityRollbackDetected):
        h["coordinator"].next_command(h["revision"], h["plan"], operation_id="op", epoch=1)
    recovered = h["store"].recover(h["app"], unit, h["revision"], actor_id="recovery")
    assert recovered.state == HandoffState.SAFE_HOLD and recovered.reason == ROLLBACK_RECOVERY
    assert recovered.epoch == latest["epoch"] + 1
    assert h["witness"].latest(h["app"], unit) == recovered.document
