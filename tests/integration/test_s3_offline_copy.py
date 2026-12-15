"""Object-storage offline copy between two independent S3-compatible stores.

The source and target are separate stores (separate accounts, storage and
access policies), reached through separate clients, as two providers would
be. Writers are real accounts on each store; their access is decided by the
stores' own bucket-policy evaluation. Write probes are conditional writes that
cannot succeed: an allowed writer is told the object does not exist, a denied
one is refused, and nothing is ever written. No cloud resource is touched.
"""

from datetime import UTC, datetime
import hashlib
import json

from adapter_conformance import HandoffAdapterConformance, SEQUENCES, apply, command, readback
from botocore.exceptions import ClientError
import pytest
from s3_world import LARGE, S3World, canonical

from sova.adapters.s3_bucket_policy_access import S3BucketPolicyAccess
from sova.adapters.s3_offline_copy import S3OfflineCopyAdapter
from sova.domain.contracts import ContractError, EffectStatus

pytestmark = pytest.mark.s3


@pytest.fixture
def world(s3_stores):
    return S3World(s3_stores)


class TestS3OfflineCopyConformance(HandoffAdapterConformance):
    pass  # the module-level ``world`` fixture supplies the S3 world


def run(world, through="commit_route", strategy="offline-copy"):
    steps = SEQUENCES[strategy]
    for action in steps[:steps.index(through) + 1]:
        apply(world.adapter(), action)


def test_the_customers_own_policy_survives_the_handoff(world):
    run(world)
    statements = world.statements("source")
    assert statements["ApplicationAccess"] == canonical(world.base_policy["Statement"][0])
    assert {"SovaHandoffPauseAdmission", "SovaHandoffFenceWrites"} <= set(statements)
    target = world.statements("target")
    principal = world.principals["target"]
    assert target["SovaHandoffWriter"]["Principal"]["AWS"] in (
        [principal["app"]], principal["app"])
    assert target["SovaHandoffTargetNoAccess"]["Principal"]["AWS"] in (
        [principal["other"]], principal["other"])


def test_large_objects_tags_and_metadata_arrive_intact(world):
    run(world)
    target, bucket = world.root["target"], world.buckets["target"]
    large = target.get_object(Bucket=bucket, Key="exports/large.bin")
    assert large["ContentLength"] == LARGE
    assert hashlib.sha256(large["Body"].read()).hexdigest() == \
        hashlib.sha256(b"x" * LARGE).hexdigest()
    assert target.get_object_tagging(Bucket=bucket, Key="orders/0004.json")["TagSet"] == [
        {"Key": "class", "Value": "invoice"}]
    order = target.get_object(Bucket=bucket, Key="orders/0002.json")
    assert order["ContentType"] == "application/json"
    assert order["Metadata"] == {"customer": "c-2"}


def test_objects_removed_on_the_source_are_removed_on_the_target(world):
    run(world, "start_sync", "snapshot-cdc")
    world.s["as"]("source", "app").delete_object(Bucket=world.buckets["source"],
                                                 Key="orders/0003.json")
    run(world, "commit_route", "snapshot-cdc")
    with pytest.raises(ClientError):
        world.root["target"].head_object(Bucket=world.buckets["target"],
                                         Key="orders/0003.json")
    assert world.content("source") == world.content("target")


@pytest.mark.parametrize("action", ["start_sync", "copy_content", "apply_final_changes"])
def test_copy_refuses_a_target_whose_application_can_write_again(world, action):
    if action == "start_sync":
        apply(world.adapter(), "stage_target")
    else:
        run(world, "fence_source_writes")
    target, bucket = world.root["target"], world.buckets["target"]
    target.put_object(Bucket=bucket, Key="fixtures/target-kept.txt", Body=b"accepted target content")
    prior = world.content("target")
    world.side("target")[2].open_writer("app")
    assert world.can_write("target", "app")
    with pytest.raises(ContractError, match="Destination object write fence"):
        apply(world.adapter(), action)
    assert world.content("target") == prior


@pytest.mark.parametrize("action", ["copy_content", "apply_final_changes"])
def test_final_copy_refuses_a_source_that_can_write_again(world, action):
    run(world, "fence_source_writes", "snapshot-cdc" if action == "apply_final_changes" else "offline-copy")
    prior = world.content("target")
    world.reopen_source()
    world.business_write(99)
    assert world.can_write("source", "app")
    with pytest.raises(ContractError, match="Source object write fence"):
        apply(world.adapter(), action)
    assert world.content("target") == prior


def test_final_copy_preserves_an_unfinished_destination_upload(world):
    run(world, "fence_source_writes", "snapshot-cdc")
    client, bucket = world.root["target"], world.buckets["target"]
    key = "fixtures/destination-pending.bin"
    upload_id = client.create_multipart_upload(Bucket=bucket, Key=key)["UploadId"]
    prior = world.content("target")
    try:
        with pytest.raises(ContractError, match="Destination object uploads are still in progress"):
            apply(world.adapter(), "apply_final_changes")
        assert world.content("target") == prior
        assert any(row["UploadId"] == upload_id for row in
                   client.list_multipart_uploads(Bucket=bucket)["Uploads"])
    finally:
        client.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)


def test_object_difference_evidence_keeps_filenames_private(world):
    adapter = world.adapter()
    run(world, "copy_content")
    key = "fixtures/avoid-publishing-customer-filenames.txt"
    world.root["source"].put_object(Bucket=world.buckets["source"], Key=key, Body=b"fixture")
    result = adapter.readback(command(adapter.adapter_id, "verify_final_state"), datetime.now(UTC))
    assert result.status == EffectStatus.UNKNOWN
    assert result.evidence["differing"] == 1
    assert result.evidence["sha256"]["source"] != result.evidence["sha256"]["target"]
    assert key not in result.evidence_json and "first_differing" not in result.evidence


def test_repeated_objects_across_pages_do_not_establish_inventory_equality(world, monkeypatch):
    adapter = world.adapter()
    run(world, "copy_content")
    assert readback(adapter, "verify_final_state") == EffectStatus.APPLIED
    client = adapter.sides["source"][0]
    pager = client.get_paginator

    class RepeatedResults:
        def paginate(self, **params):
            local, = pager("list_objects_v2").paginate(**params)
            yield {**local, "IsTruncated": True}
            yield {**local, "Contents": local["Contents"][:1]}

    monkeypatch.setattr(client, "get_paginator", lambda name: RepeatedResults() if name == "list_objects_v2" else pager(name))
    result = adapter.readback(command(adapter.adapter_id, "verify_final_state"), datetime.now(UTC))
    assert result.status == EffectStatus.UNKNOWN
    assert result.evidence["reason"] == "object inventory incomplete or ambiguous"


@pytest.mark.parametrize("fault", ["absent", "truncated", "foreign_bucket"])
def test_incomplete_upload_list_does_not_establish_source_fence(world, monkeypatch, fault):
    run(world, "copy_content")
    adapter = world.adapter()
    source, bucket = adapter.sides["source"][:2]
    real = source.get_paginator
    empty, = real("list_multipart_uploads").paginate(Bucket=bucket)
    assert empty["IsTruncated"] is False and not empty.get("Uploads")

    class IncompleteResults:
        def paginate(self, **_):
            if fault == "truncated":
                yield {**empty, "IsTruncated": True}
            if fault == "foreign_bucket":
                yield {**empty, "Bucket": "different-bucket"}

    monkeypatch.setattr(source, "get_paginator", lambda name: IncompleteResults()
                        if name == "list_multipart_uploads" else real(name))
    assert readback(adapter, "fence_source_writes") == EffectStatus.UNKNOWN
    with pytest.raises(ContractError, match="Object inventory"):
        apply(adapter, "activate_target")
    assert not world.can_write("target", "app")


def test_object_versions_must_account_for_the_actual_current_objects(world, monkeypatch):
    run(world, "copy_content")
    adapter = world.adapter()
    source = adapter.sides["source"][0]
    real = source.get_paginator

    class IncompleteVersions:
        def paginate(self, **params):
            for page in real("list_object_versions").paginate(**params):
                yield {**page, "Versions": []}

    monkeypatch.setattr(source, "get_paginator", lambda name: IncompleteVersions()
                        if name == "list_object_versions" else real(name))
    result = adapter.readback(command(adapter.adapter_id, "verify_final_state"), datetime.now(UTC))
    assert result.status == EffectStatus.UNKNOWN
    assert result.evidence["reason"] == "object inventory incomplete or ambiguous"


def test_a_destination_without_object_tags_is_not_modified(world, monkeypatch):
    adapter = world.adapter()
    target, bucket = adapter.sides["target"][:2]
    run(world, "fence_source_writes")
    original = b"registered target canary"
    target.put_object(Bucket=bucket, Key="target-existing.txt", Body=original)
    monkeypatch.setattr(target, "supports_object_tags", False, raising=False)
    upload = target.upload_fileobj

    def refuse_tagged_objects(stream, destination, key, ExtraArgs):  # noqa: N803
        if ExtraArgs.get("Tagging"):
            raise ContractError("Destination has no tags")
        return upload(stream, destination, key, ExtraArgs=ExtraArgs)

    monkeypatch.setattr(target, "upload_fileobj", refuse_tagged_objects)
    with pytest.raises(ContractError, match="no tags"):
        apply(adapter, "copy_content")
    assert [row["Key"] for row in target.list_objects_v2(Bucket=bucket)["Contents"]] == ["target-existing.txt"]
    untouched = target.get_object(Bucket=bucket, Key="target-existing.txt")
    try:
        assert untouched["Body"].read() == original
    finally:
        untouched["Body"].close()


def test_object_legal_hold_cannot_create_or_copy_to_an_unprotected_bucket(world):
    source = world.root["source"]
    locked = world.buckets["source"] + "-locked"
    source.create_bucket(Bucket=locked, ObjectLockEnabledForBucket=True)
    source.put_object(Bucket=locked, Key="retained-record", Body=b"retained",
                      ObjectLockLegalHoldStatus="ON", ChecksumAlgorithm="SHA256")
    assert source.get_object_legal_hold(Bucket=locked, Key="retained-record")["LegalHold"] == {
        "Status": "ON"}
    world.buckets["source"] = locked
    adapter = world.adapter()
    with pytest.raises(ContractError, match="dedicated preservation"):
        apply(adapter, "stage_target")
    assert world.content("target") is None
    target, bucket = adapter.sides["target"][:2]
    target.create_bucket(Bucket=bucket)
    with pytest.raises(ContractError, match="dedicated preservation"):
        apply(adapter, "copy_content")
    assert target.list_objects_v2(Bucket=bucket)["KeyCount"] == 0
    result = adapter.readback(command(adapter.adapter_id, "verify_final_state"), datetime.now(UTC))
    assert result.status == EffectStatus.UNKNOWN
    assert result.evidence["reason"] == "Bucket retention requires a dedicated preservation path"


def test_retention_enabled_after_copy_prevents_activation(s3_stores):
    world = S3World(s3_stores, versioned=True)
    run(world, "verify_final_state")
    adapter = world.adapter()
    target, bucket = adapter.sides["target"][:2]
    target.put_object_lock_configuration(Bucket=bucket,
                                         ObjectLockConfiguration={"ObjectLockEnabled": "Enabled"})
    with pytest.raises(ContractError, match="dedicated preservation"):
        apply(adapter, "activate_target")
    assert not world.can_write("target", "app")
    assert readback(adapter, "verify_final_state") == EffectStatus.UNKNOWN
    assert readback(adapter, "activate_target") == EffectStatus.UNKNOWN
    assert adapter.route.get() == world.route_of("source")


@pytest.mark.parametrize("response", [{}, {"ObjectLockConfiguration": {"ObjectLockEnabled": "unknown"}}, 403])
def test_missing_or_unreadable_retention_does_not_replace_verified_copies(world, monkeypatch, response):
    run(world, "copy_content")
    adapter = world.adapter()
    source, bucket = adapter.sides["source"][:2]
    source.put_object(Bucket=bucket, Key="isolated-fixture", Body=b"latest")

    def read_retention(**_params):
        if response == 403:
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObjectLockConfiguration")
        return response

    monkeypatch.setattr(source, "get_object_lock_configuration", read_retention)
    with pytest.raises(ContractError, match="could not be established"):
        apply(adapter, "copy_content")
    assert world.content("source") != world.content("target")
    result = adapter.readback(command(adapter.adapter_id, "verify_final_state"), datetime.now(UTC))
    assert result.status == EffectStatus.UNKNOWN
    assert result.evidence["reason"] == "Bucket retention state could not be established"


def test_version_history_a_current_copy_would_lose_is_not_verified(s3_stores):
    world = S3World(s3_stores, versioned=True)
    app = s3_stores["as"]("source", "app")
    app.put_object(Bucket=world.buckets["source"], Key="orders/0001.json", Body=b"v2")
    run(world, "copy_content")
    # The target was created versioned like the source, and the bytes match.
    assert world.root["target"].get_bucket_versioning(
        Bucket=world.buckets["target"])["Status"] == "Enabled"
    assert world.content("source") == world.content("target")
    assert readback(world.adapter(), "verify_final_state") == EffectStatus.UNKNOWN
    world.accept_history_loss = True  # an explicit, contract-level decision
    assert readback(world.adapter(), "verify_final_state") == EffectStatus.APPLIED


def test_versioned_object_fingerprint_never_combines_content_and_tags_from_different_versions(s3_stores, monkeypatch):
    world = S3World(s3_stores, versioned=True)
    adapter = world.adapter()
    source, bucket = adapter.sides['source'][:2]
    key = 'orders/0004.json'
    previous = source.get_object(Bucket=bucket, Key=key)
    try:
        original_hash = hashlib.sha256(previous['Body'].read()).hexdigest()
    finally:
        previous['Body'].close()
    assert previous['VersionId'] != 'null'
    get_tags, observed = source.get_object_tagging, []

    def tag_read_with_concurrent_write(**request):
        observed.append(request.get('VersionId'))
        world.root['source'].put_object(Bucket=bucket, Key=key, Body=b'new version', Tagging='class=revised')
        return get_tags(**request)

    monkeypatch.setattr(source, 'get_object_tagging', tag_read_with_concurrent_write)
    fingerprint = adapter._object('source', key).fingerprint
    assert fingerprint['sha256'] == original_hash
    assert fingerprint['tags'] == [['class', 'invoice']]
    assert observed == [previous['VersionId']]
    assert get_tags(Bucket=bucket, Key=key)['TagSet'] == [{'Key': 'class', 'Value': 'revised'}]


@pytest.mark.parametrize('versioned', [True, False])
def test_copy_cannot_upload_new_content_with_a_previous_objects_tags(s3_stores, monkeypatch, versioned):
    world = S3World(s3_stores, versioned=versioned)
    adapter = world.adapter()
    source, source_bucket = adapter.sides['source'][:2]
    target, target_bucket = adapter.sides['target'][:2]
    key = 'orders/0004.json'
    initial = source.get_object(Bucket=source_bucket, Key=key)
    try:
        original = initial['Body'].read()
    finally:
        initial['Body'].close()
    run(world, 'fence_source_writes')
    fetch = source.get_object
    requests = []

    def replace_before_transfer(**request):
        if request['Key'] == key:
            requests.append(request)
            if len(requests) == 2:
                world.root['source'].put_object(Bucket=source_bucket, Key=key, Body=b'changed', Tagging='class=new')
        return fetch(**request)

    monkeypatch.setattr(source, 'get_object', replace_before_transfer)
    if versioned:
        apply(adapter, 'copy_content')
        copied = target.get_object(Bucket=target_bucket, Key=key)
        try:
            assert copied['Body'].read() == original
        finally:
            copied['Body'].close()
        assert target.get_object_tagging(Bucket=target_bucket, Key=key)['TagSet'] == [
            {'Key': 'class', 'Value': 'invoice'}]
        assert requests[-1]['VersionId'] == initial['VersionId']
    else:
        with pytest.raises(ClientError, match='PreconditionFailed|412'):
            apply(adapter, 'copy_content')
        with pytest.raises(ClientError, match='NoSuchKey'):
            target.get_object(Bucket=target_bucket, Key=key)
    assert requests[-1]['IfMatch'] == initial['ETag']


def test_a_writer_left_out_of_the_registration_is_not_fenced(s3_stores):
    """The probe tries every writer that really exists, as for PostgreSQL."""
    world = S3World(s3_stores)
    partial = S3OfflineCopyAdapter(
        "s3-offline-copy", source=world.side("source"), target=world.side("target"),
        app_principal="app", writer_principals=("app",), route=world._route)
    for action in ("stage_target", "pause_admission", "fence_source_writes"):
        apply(partial, action)
    assert readback(partial, "fence_source_writes") == EffectStatus.APPLIED
    assert world.can_write("source", "other")  # the batch account still writes


def test_unsupported_shapes_are_refused(s3_stores):
    world = S3World(s3_stores)
    with pytest.raises(ContractError):
        S3OfflineCopyAdapter("s3-offline-copy", source=("c", "b"), target=("c", "b", "a"),
                             app_principal="a", writer_principals=("a",), route=world._route)
    with pytest.raises(ContractError):  # the application must be a registered writer
        S3OfflineCopyAdapter("s3-offline-copy", source=("c", "b", "a"),
                             target=("c", "b", "a"), app_principal="a",
                             writer_principals=("b",), route=world._route)
    with pytest.raises(ContractError):  # policy statement names stay bounded
        S3BucketPolicyAccess(world.root["source"], world.buckets["source"]).deny(
            "bad name!", ("x",))
    with pytest.raises(ContractError):  # a writer this store has no principal for
        world.side("source")[2].denied(("nightly-job",))


def test_more_objects_than_the_bound_read_back_unknown_and_refuse_to_copy(s3_stores):
    world = S3World(s3_stores)
    run(world, "fence_source_writes")

    bounded = S3OfflineCopyAdapter(
        "s3-offline-copy", source=world.side("source"), target=world.side("target"),
        app_principal="app", writer_principals=("app", "other"), route=world._route,
        max_objects=3)
    assert readback(bounded, "copy_content") == EffectStatus.UNKNOWN
    with pytest.raises(ContractError):
        apply(bounded, "copy_content")
    assert world.content("target") != world.content("source")  # nothing half-copied


@pytest.mark.parametrize('fence', ['reopened', 'admission-only'])
def test_target_activation_requires_current_source_write_fence(world, fence):
    run(world, 'verify_final_state')
    if fence == 'reopened':
        world.reopen_source()
    else:
        source, bucket = world.root['source'], world.buckets['source']
        policy = json.loads(source.get_bucket_policy(Bucket=bucket)['Policy'])
        policy['Statement'] = [statement for statement in policy['Statement']
                               if statement.get('Sid') != 'SovaHandoffFenceWrites']
        source.put_bucket_policy(Bucket=bucket, Policy=json.dumps(policy))
        assert not world.can_write('source', 'app')
    with pytest.raises(ContractError, match='Source object write fence'):
        apply(world.adapter(), 'activate_target')
    assert not world.can_write('target', 'app')
    assert world.route() == world.route_of('source')


def test_target_activation_does_not_grant_a_second_target_writer(world):
    run(world, 'verify_final_state')
    world.side('target')[2].open_writer('other')
    assert world.can_write('target', 'other') and not world.can_write('target', 'app')
    with pytest.raises(ContractError, match='Unexpected object target writer'):
        apply(world.adapter(), 'activate_target')
    assert not world.can_write('target', 'app')
    assert world.route() == world.route_of('source')


def test_source_fence_rejects_body_only_denial_while_object_tags_remain_mutable(world):
    run(world, 'verify_final_state')
    root, bucket = world.root['source'], world.buckets['source']
    policy = json.loads(root.get_bucket_policy(Bucket=bucket)['Policy'])
    policy['Statement'] = [statement for statement in policy['Statement']
                           if statement.get('Sid') != 'SovaHandoffPauseAdmission']
    fence = next(statement for statement in policy['Statement'] if statement.get('Sid') == 'SovaHandoffFenceWrites')
    fence['Action'] = ['s3:PutObject', 's3:DeleteObject']
    root.put_bucket_policy(Bucket=bucket, Policy=json.dumps(policy))
    assert not world.can_write('source', 'app')
    world.s['as']('source', 'app').put_object_tagging(Bucket=bucket, Key='orders/0004.json',
        Tagging={'TagSet': [{'Key': 'class', 'Value': 'changed'}]})
    assert root.get_object_tagging(Bucket=bucket, Key='orders/0004.json')['TagSet'] == [
        {'Key': 'class', 'Value': 'changed'}]
    assert readback(world.adapter(), 'fence_source_writes') == EffectStatus.UNKNOWN
    with pytest.raises(ContractError, match='Source object write fence'):
        apply(world.adapter(), 'activate_target')
    assert not world.can_write('target', 'app')


def test_route_refuses_reopened_source_even_if_target_is_writable(world):
    run(world, 'activate_target')
    world.reopen_source()
    assert world.can_write('source', 'app') and world.can_write('target', 'app')
    with pytest.raises(ContractError, match='Single object writer'):
        apply(world.adapter(), 'commit_route')
    assert world.route() == world.route_of('source')
    world.move_route('target')
    assert readback(world.adapter(), 'commit_route') == EffectStatus.UNKNOWN


def test_route_preserves_pending_source_upload_and_refuses_switch(world):
    run(world, 'activate_target')
    client, bucket = world.root['source'], world.buckets['source']
    key = 'exports/pending-cutover.bin'
    upload = client.create_multipart_upload(Bucket=bucket, Key=key)['UploadId']
    try:
        with pytest.raises(ContractError, match='Single object writer'):
            apply(world.adapter(), 'commit_route')
        uploads = client.list_multipart_uploads(Bucket=bucket).get('Uploads', ())
        assert any(item['UploadId'] == upload for item in uploads)
        assert world.route() == world.route_of('source')
    finally:
        client.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload)
