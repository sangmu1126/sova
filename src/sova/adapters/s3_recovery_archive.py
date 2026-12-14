"""Publish a sealed backup and restore only its registered retained version."""

from base64 import b64encode
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import file_digest, sha256
import os
from pathlib import Path
import re
from secrets import token_hex

from sova.adapters.kubernetes.https import private_file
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

    def __init__(self, reader, bucket, *, tenant, application, environment, writer=None,
                 clock=lambda: datetime.now(UTC)):
        if not all(type(value) is str and _SCOPE.fullmatch(value) for value in (tenant, application, environment)):
            raise ContractError("Registered tenant, application and source environment required")
        self.reader, self.writer, self.bucket, self.clock = reader, writer, identifier(bucket), clock
        self.prefix = f"recovery/{tenant}/{application}/{environment}/"

    def _key(self, backup_id):
        if type(backup_id) is not str or not re.fullmatch(r"[a-f0-9]{32}", backup_id):
            raise ContractError("A separately registered recovery backup ID is required")
        return self.prefix + backup_id + ".age"

    def _copy_version(self, receipt, output=None):
        response = self.reader.get_object(Bucket=self.bucket, Key=receipt.key, VersionId=receipt.version)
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
        if until < utc(self.clock()).replace(microsecond=0) + timedelta(hours=1):
            raise ContractError("An explicit backup retention of at least one hour is required")
        with private_file(sealed) as source:
            size = _bytes(os.fstat(source.fileno()).st_size)
            if source.read(len(_AGE_HEADER)) != _AGE_HEADER:
                raise ContractError("The backup must be an age-encrypted file")
            source.seek(0)
            if file_digest(source, "sha256").hexdigest() != expected:
                raise ContractError("The sealed backup input differs from its registered digest")
            source.seek(0)
            put = self.writer.put_object(Bucket=self.bucket, Key=key, Body=source, ContentLength=size,
                                         IfNoneMatch="*", ObjectLockMode="COMPLIANCE",
                                         ObjectLockRetainUntilDate=until,
                                         ChecksumSHA256=b64encode(bytes.fromhex(expected)).decode())
        receipt = RetainedRecoveryObject(key, _version(put.get("VersionId")), expected, size, until)
        self._copy_version(receipt)
        return receipt

    def restore(self, backup_id, receipt, destination):
        """Atomically make the verified encrypted file available for separate decryption."""
        if not isinstance(receipt, RetainedRecoveryObject) or receipt.key != self._key(backup_id):
            raise ContractError("The backup receipt belongs to another scope or recovery ID")
        if receipt.retained_until <= utc(self.clock()):
            raise ContractError("The registered backup retention has expired")
        destination = Path(destination)
        parent = destination.parent
        if not destination.is_absolute() or not destination.name:
            raise ContractError("Recovery output belongs in a private absolute directory")
        directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            opened = os.fstat(directory)
            if opened.st_uid != os.geteuid() or opened.st_mode & 0o077:
                raise ContractError("Recovery output belongs in a private absolute directory")
            try:
                os.stat(destination.name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise FileExistsError(destination)
            temporary = ".recovery-" + token_hex(16)
            stage_fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
            try:
                with os.fdopen(stage_fd, "wb") as staged:
                    self._copy_version(receipt, staged)
                    staged.flush()
                    os.fsync(staged.fileno())
                try:
                    current = os.stat(parent, follow_symlinks=False)
                except OSError as exc:
                    raise ContractError("Recovery directory changed while the backup was being verified") from exc
                if ((current.st_dev, current.st_ino, current.st_uid) != (opened.st_dev, opened.st_ino, opened.st_uid)
                        or current.st_mode & 0o077):
                    raise ContractError("Recovery directory changed while the backup was being verified")
                os.link(temporary, destination.name, src_dir_fd=directory, dst_dir_fd=directory,
                        follow_symlinks=False)
            finally:
                os.unlink(temporary, dir_fd=directory)
                os.fsync(directory)
        finally:
            os.close(directory)
