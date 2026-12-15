"""Publish a sealed backup and restore only its registered retained version."""

from base64 import b64encode
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import file_digest, sha256
import os
import re

from botocore.exceptions import BotoCoreError, ClientError, ConnectionClosedError, ReadTimeoutError

from sova.adapters.kubernetes.https import private_file
from sova.adapters.local_output import new_owned_output
from sova.adapters.s3_inventory import inventory_identifier, inventory_pages
from sova.domain.contracts import ContractError, digest, identifier, utc

_MAX_BYTES = 5 * 1024**3
_CHUNK = 1024**2
_SCOPE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")
_AGE_HEADER = b"age-encryption.org/v1\n"


def _version(value):
    if (type(value) is not str or value == "null" or not value or len(value) > 1024
            or any(not 0x21 <= ord(char) <= 0x7e for char in value)):
        raise ContractError("A retained backup object version is required")
    return value


def _bytes(value):
    if type(value) is not int or not 0 < value <= _MAX_BYTES:
        raise ContractError("Sealed backup is outside the single-object size bound")
    return value


@dataclass(frozen=True)
class RetainedRecoveryObject:
    key: str
    version: str
    sealed_sha256: str
    sealed_bytes: int
    retained_until: datetime

    def __post_init__(self):
        _version(self.version)
        digest(self.sealed_sha256)
        _bytes(self.sealed_bytes)
        utc(self.retained_until)


class S3RecoveryArchive:
    """Transport for externally encrypted bytes. The restore key stays outside it."""

    def __init__(self, reader, bucket, *, tenant, application, environment, writer=None, expected_owner=None,
                 clock=lambda: datetime.now(UTC)):
        if not all(type(value) is str and _SCOPE.fullmatch(value) for value in (tenant, application, environment)):
            raise ContractError("Registered tenant, application and source environment required")
        self.reader, self.writer, self.bucket, self.clock = reader, writer, identifier(bucket), clock
        if expected_owner is not None and (type(expected_owner) is not str or not re.fullmatch(r"[0-9]{12}", expected_owner)):
            raise ContractError("The registered AWS bucket owner must be a 12 digit account")
        self.expected_owner = expected_owner
        self.owner_request = {} if expected_owner is None else {"ExpectedBucketOwner": expected_owner}
        self.prefix = f"recovery/{tenant}/{application}/{environment}/"

    def _key(self, backup_id):
        if type(backup_id) is not str or not re.fullmatch(r"[a-f0-9]{32}", backup_id):
            raise ContractError("A separately registered recovery backup ID is required")
        return self.prefix + backup_id + ".age"

    def _published_version(self, key):
        known = None
        try:
            for versions, markers in inventory_pages(self.reader, self.bucket, "list_object_versions",
                                                      "Versions", "DeleteMarkers", prefix=key, expected_owner=self.expected_owner):
                if markers:
                    raise ContractError("A delete marker obscures the backup publication")
                for item in versions:
                    if known is not None or inventory_identifier(item, "Key") != key or item.get("IsLatest") is not True:
                        raise ContractError("The backup publication does not have one current version")
                    known = _version(inventory_identifier(item, "VersionId"))
        except (BotoCoreError, ClientError) as error:
            raise ContractError("The backup publication inventory could not be confirmed") from error
        return known

    def _copy_version(self, receipt, output=None):
        response = self.reader.get_object(Bucket=self.bucket, Key=receipt.key, VersionId=receipt.version, **self.owner_request)
        content = response["Body"]
        try:
            retained_until = response.get("ObjectLockRetainUntilDate")
            if (response.get("VersionId") != receipt.version or response.get("ObjectLockMode") != "COMPLIANCE"
                    or retained_until is None or utc(retained_until) < receipt.retained_until
                    or utc(retained_until) <= utc(self.clock())):
                raise ContractError("The exact backup version is outside its registered retention")
            if response.get("ContentLength") != receipt.sealed_bytes:
                raise ContractError("The sealed backup size differs from its receipt")
            checksum, remaining = sha256(), receipt.sealed_bytes
            while remaining:
                chunk = content.read(min(_CHUNK, remaining))
                if not chunk or len(chunk) > remaining:
                    raise ContractError("The sealed backup stream was incomplete")
                checksum.update(chunk)
                if output is not None:
                    output.write(chunk)
                remaining -= len(chunk)
            if content.read(1) or checksum.hexdigest() != receipt.sealed_sha256:
                raise ContractError("The sealed backup bytes differ from their registered digest")
            if receipt.retained_until <= utc(self.clock()):
                raise ContractError("The registered backup retention expired during readback")
        finally:
            content.close()

    def publish(self, backup_id, sealed, *, sha256_pin, retain_until):
        """Require a confirming read by the recovery identity before issuing a receipt."""
        if self.writer is None:
            raise ContractError("This recovery connection has no publishing identity")
        key, expected = self._key(backup_id), digest(sha256_pin)
        until = utc(retain_until).replace(microsecond=0)
        with private_file(sealed) as source:
            size = _bytes(os.fstat(source.fileno()).st_size)
            if source.read(len(_AGE_HEADER)) != _AGE_HEADER:
                raise ContractError("The backup must be an age-encrypted file")
            source.seek(0)
            if file_digest(source, "sha256").hexdigest() != expected:
                raise ContractError("The sealed backup input differs from its registered digest")
            source.seek(0)
            version = self._published_version(key)
            if version is None:
                if until < utc(self.clock()).replace(microsecond=0) + timedelta(hours=1):
                    raise ContractError("An explicit backup retention of at least one hour is required")
                version = self._put_or_reconcile(key, source, size, expected, until)
        receipt = RetainedRecoveryObject(key, version, expected, size, until)
        self._copy_version(receipt)
        if self._published_version(key) != version:
            raise ContractError("The backup publication changed during readback")
        return receipt

    def _put_or_reconcile(self, key, source, size, expected, until):
        try:
            put = self.writer.put_object(Bucket=self.bucket, Key=key, Body=source, ContentLength=size,
                                         IfNoneMatch="*", ObjectLockMode="COMPLIANCE",
                                         ObjectLockRetainUntilDate=until,
                                         ChecksumSHA256=b64encode(bytes.fromhex(expected)).decode(), **self.owner_request)
        except ClientError as error:
            if error.response.get("ResponseMetadata", {}).get("HTTPStatusCode") not in {409, 412, 500, 502, 503, 504}:
                raise ContractError("Backup publication was refused") from error
        except (ConnectionClosedError, ReadTimeoutError):
            pass
        else:
            return _version(put.get("VersionId"))
        version = self._published_version(key)
        if version is None:
            raise ContractError("Backup publication outcome could not be confirmed")
        return version

    def restore(self, backup_id, receipt, destination):
        """Atomically make the verified encrypted file available for separate decryption."""
        if not isinstance(receipt, RetainedRecoveryObject) or receipt.key != self._key(backup_id):
            raise ContractError("The backup receipt belongs to another scope or recovery ID")
        if receipt.retained_until <= utc(self.clock()):
            raise ContractError("The registered backup retention has expired")
        with new_owned_output(destination, label="Recovery") as staged:
            self._copy_version(receipt, staged)
