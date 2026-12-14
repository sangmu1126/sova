"""Restore output stays in the operator directory opened before the download."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from stat import S_IMODE
from unittest.mock import Mock

import pytest

from sova.adapters.s3_recovery_archive import RetainedRecoveryObject, S3RecoveryArchive
from sova.domain.contracts import ContractError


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
