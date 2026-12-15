"""Restore output stays in the operator directory opened before the download."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
import json
from stat import S_IMODE
from unittest.mock import Mock

from botocore.exceptions import ConnectionClosedError
import pytest

from sova.adapters.s3_recovery_archive import RetainedRecoveryObject, S3RecoveryArchive
from sova.domain.contracts import ContractError


def test_archive_profile_is_stable_for_new_backups_and_changes_with_store_trust(tmp_path, capsys):
    from sova.interfaces.cli import main

    path = tmp_path / "registration.json"
    store = {"kind": "s3-compatible", "bucket": "orders-archive", "region": "us-east-1",
             "origin": "https://127.0.0.1:10443", "ca_sha256": "b" * 64,
             "reader_key_id_sha256": "c" * 64, "writer_key_id_sha256": "d" * 64}
    enrollment = {"version": 1, "tenant_id": "merchant", "application_id": "orders", "environment_id": "source",
                  "object_id": "e" * 32, "sealed_sha256": "1" * 64, "retain_until": "2026-12-17T00:00:00+00:00",
                  "store": store}

    def lookup(document):
        raw = json.dumps(document).encode()
        path.write_bytes(raw)
        path.chmod(0o600)
        assert main(["recovery-archive-profile", "--registration", str(path),
                     "--registration-sha256", sha256(raw).hexdigest()]) == 0
        output = json.loads(capsys.readouterr().out)
        assert set(output) == {"archive_profile_sha256", "authorizes_execution"}
        assert output["authorizes_execution"] is False
        return output["archive_profile_sha256"]

    registered = lookup(enrollment)
    assert lookup(enrollment | {"object_id": "f" * 32, "sealed_sha256": "2" * 64,
                                "retain_until": "2026-12-18T00:00:00+00:00"}) == registered
    assert lookup(enrollment | {"environment_id": "another-source"}) != registered
    for field, replacement in (("origin", "https://127.0.0.1:11443"), ("bucket", "another-archive"),
                               ("ca_sha256", "4" * 64), ("reader_key_id_sha256", "5" * 64),
                               ("writer_key_id_sha256", "6" * 64)):
        assert lookup(enrollment | {"store": store | {field: replacement}}) != registered
    assert main(["recovery-archive-profile", "--registration", str(path), "--registration-sha256", "0" * 64]) == 2
    assert not capsys.readouterr().out


def test_native_retained_report_rejects_different_measured_archive_profile():
    from qualification_native_pitr import retained_report

    with pytest.raises(ValueError, match="outside the registered program profile"):
        retained_report({"retained_backup": {"archive_profile_sha256": "a" * 64}},
                        {"archive_profile_sha256": "b" * 64})


@pytest.fixture
def retained(tmp_path):
    directory = tmp_path / "owned"
    directory.mkdir(mode=0o700)
    blob = b"age-encryption.org/v1\nsealed-fixture"
    now = datetime(2026, 12, 15, tzinfo=UTC)
    backup_id = "a" * 32
    receipt = RetainedRecoveryObject(
        f"recovery/tenant/app/source/{backup_id}.age",
        "pinned-version",
        sha256(blob).hexdigest(),
        len(blob),
        now + timedelta(days=1),
    )
    reader = Mock()
    response = {
        "Body": BytesIO(blob),
        "VersionId": receipt.version,
        "ContentLength": len(blob),
        "ObjectLockMode": "COMPLIANCE",
        "ObjectLockRetainUntilDate": receipt.retained_until,
    }
    reader.get_object.return_value = response
    archive = S3RecoveryArchive(
        reader, "fixture-bucket", tenant="tenant", application="app",
        environment="source", clock=lambda: now,
    )
    return directory, blob, backup_id, receipt, response, reader, archive


def test_restore_installs_only_the_verified_sealed_version(retained):
    directory, blob, backup_id, receipt, _, reader, archive = retained
    destination = directory / "backup.age"

    archive.restore(backup_id, receipt, destination)

    reader.get_object.assert_called_once_with(
        Bucket="fixture-bucket", Key=receipt.key, VersionId=receipt.version,
    )
    assert destination.read_bytes() == blob
    assert S_IMODE(destination.stat().st_mode) == 0o600
    assert list(directory.iterdir()) == [destination]


@pytest.mark.parametrize("change", ["replace", "remove", "permissions"])
def test_restore_detects_directory_change_and_cleans_staging(retained, change):
    directory, _, backup_id, receipt, response, reader, archive = retained
    old_directory = directory.with_name("previous")

    def change_directory(**_):
        if change == "permissions":
            directory.chmod(0o755)
        else:
            directory.rename(old_directory)
            if change == "replace":
                directory.mkdir(mode=0o700)
        return response

    reader.get_object.side_effect = change_directory
    with pytest.raises(ContractError, match="Recovery directory changed"):
        archive.restore(backup_id, receipt, directory / "backup.age")
    assert not list((directory if change == "permissions" else old_directory).iterdir())
    if directory.exists():
        assert not list(directory.iterdir())


def test_restore_does_not_replace_an_output_created_during_download(retained):
    directory, _, backup_id, receipt, response, reader, archive = retained
    destination = directory / "backup.age"

    def create_output(**_):
        destination.write_bytes(b"already installed")
        return response

    reader.get_object.side_effect = create_output
    with pytest.raises(FileExistsError):
        archive.restore(backup_id, receipt, destination)
    assert destination.read_bytes() == b"already installed"
    assert list(directory.iterdir()) == [destination]


def publication_fixture(retained):
    directory, blob, backup_id, receipt, response, reader, archive = retained
    staged = directory / "input.age"
    staged.write_bytes(blob)
    staged.chmod(0o600)
    pages = reader.get_paginator.return_value.paginate
    empty = {"Name": archive.bucket, "Prefix": receipt.key, "IsTruncated": False}
    row = {"Key": receipt.key, "VersionId": receipt.version, "IsLatest": True}
    stored = empty | {"Versions": [row]}
    archive.writer = Mock()
    archive.writer.put_object.return_value = {"VersionId": receipt.version}
    reader.get_object.side_effect = lambda **_: response | {"Body": BytesIO(blob)}

    def publish():
        return archive.publish(backup_id, staged, sha256_pin=receipt.sealed_sha256, retain_until=receipt.retained_until)

    return publish, receipt, archive.writer, pages, empty, stored


def test_lost_publication_response_and_retry_read_the_same_retained_object(retained):
    publish, receipt, writer, pages, empty, stored = publication_fixture(retained)
    pages.side_effect = [[empty], [stored], [stored], [stored], [stored]]
    writer.put_object.side_effect = ConnectionClosedError(endpoint_url="owned fixture")
    assert publish() == publish() == receipt
    assert writer.put_object.call_count == 1
    assert writer.put_object.call_args.kwargs["IfNoneMatch"] == "*"


def test_registered_aws_owner_applies_to_publication_and_exact_version_readback(retained):
    directory, blob, backup_id, receipt, response, reader, existing = retained
    owner = "000000000042"
    writer = Mock()
    writer.put_object.return_value = {"VersionId": receipt.version}
    archive = S3RecoveryArchive(reader, existing.bucket, tenant="tenant", application="app", environment="source",
                                expected_owner=owner, writer=writer, clock=existing.clock)
    key = archive.prefix + backup_id + ".age"
    initial = {"Name": archive.bucket, "Prefix": key, "IsTruncated": False}
    row = {"Key": key, "VersionId": receipt.version, "IsLatest": True}
    inventory = reader.get_paginator.return_value.paginate
    inventory.side_effect = [[initial], [initial | {"Versions": [row]}]]
    reader.get_object.side_effect = lambda **_: response | {"Body": BytesIO(blob)}
    local = directory / "input.age"
    local.write_bytes(blob)
    local.chmod(0o600)
    result = archive.publish(backup_id, local, sha256_pin=receipt.sealed_sha256, retain_until=receipt.retained_until)
    archive.restore(backup_id, result, directory / "output.age")
    assert writer.put_object.call_args.kwargs["ExpectedBucketOwner"] == owner
    assert all(call.kwargs["ExpectedBucketOwner"] == owner for call in reader.get_object.call_args_list)
    assert all(call.kwargs["ExpectedBucketOwner"] == owner for call in inventory.call_args_list)


@pytest.mark.parametrize("invalid", ["delete-marker", "partial", "duplicate"])
def test_backup_publication_refuses_ambiguous_history_before_writing(retained, invalid):
    publish, receipt, writer, pages, empty, stored = publication_fixture(retained)
    if invalid == "delete-marker":
        pages.return_value = [empty | {"DeleteMarkers": [{"Key": receipt.key, "IsLatest": True}]}]
    elif invalid == "partial":
        pages.return_value = [empty | {"IsTruncated": True}]
    else:
        pages.return_value = [stored | {"Versions": stored["Versions"] * 2}]
    with pytest.raises(ContractError):
        publish()
    writer.put_object.assert_not_called()


def test_uncertain_backup_write_is_not_retried_when_no_version_can_be_confirmed(retained):
    publish, _, writer, pages, empty, _ = publication_fixture(retained)
    pages.return_value = [empty]
    writer.put_object.side_effect = ConnectionClosedError(endpoint_url="owned fixture")
    with pytest.raises(ContractError, match="outcome could not be confirmed"):
        publish()
    writer.put_object.assert_called_once()
