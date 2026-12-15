"""Authority witness on object storage with an Object Lock retention (AT-33, §15.6).

The file witness can tell an edited entry but not a cut tail. Here every
witnessed authority record is its own object, written once (``If-None-Match``)
with an Object Lock retention, in a bucket under a permission boundary apart
from the authority database. Retained versions cannot be deleted or rewritten
until the retention ends, even by the bucket owner in compliance mode.

What remains possible is hiding: a delete without a version id leaves a delete
marker and the entry disappears from ordinary listings; an unconditional PUT
adds a second version of a key. The witness therefore reads the version
listing, never the ordinary one, and refuses to answer (fails closed) when it
finds a delete marker, a key with more than one version, a gap in the
sequence, a broken hash chain, an entry without a lock, or a latest entry
whose lock has already expired. The authority store then stops, which is the
intended reaction to tampering with the evidence that guards it.

Entries for one (application, unit) form a chain: each carries its sequence
number and the SHA-256 of the previous entry's bytes. The port is the file
witness's::

    append(application_id, unit_digest, action, document) -> None
    latest(application_id, unit_digest) -> dict | None
"""

import base64
from datetime import UTC, datetime, timedelta
import hashlib
import json
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError, ConnectionClosedError, ReadTimeoutError

from sova.adapters.s3_inventory import inventory_identifier, inventory_pages
from sova.domain.contracts import ContractError, canonical_json, digest, identifier, utc

_GENESIS = "0" * 64
_MODES = ("COMPLIANCE", "GOVERNANCE")
_MAX_ENTRY_BYTES = 262144
_ENTRY_FIELDS = {"tenant_id", "application_id", "unit_digest", "action", "record", "seq", "prev"}
_APPEND_ID_METADATA = "sova-append-id"


class S3ObjectLockAuthorityWitness:
    def __init__(self, client, bucket, *, tenant_id, retention, mode="COMPLIANCE",
                 max_entries=10_000, clock=lambda: datetime.now(UTC), write_client=None):
        if mode not in _MODES:
            raise ContractError("Object Lock mode required")
        if not isinstance(retention, timedelta) or retention < timedelta(hours=1):
            raise ContractError("An explicit retention of at least an hour required")
        if type(max_entries) is not int or not 1 <= max_entries <= 100_000:
            raise ContractError("Bounded witness length required")
        self.client, self.bucket = client, bucket
        self.write_client = client if write_client is None else write_client
        self.tenant_id = identifier(tenant_id, "tenant_id")
        self.retention, self.mode = retention, mode
        self.max_entries, self.clock = max_entries, clock

    def require_locked_bucket(self):
        """Require both retention configuration and actual versioning support."""
        try:
            config = self.client.get_object_lock_configuration(Bucket=self.bucket)
        except ClientError as error:
            raise ContractError("Witness bucket without Object Lock") from error
        if config.get("ObjectLockConfiguration", {}).get("ObjectLockEnabled") != "Enabled":
            raise ContractError("Witness bucket without Object Lock")
        try:
            versioning = self.client.get_bucket_versioning(Bucket=self.bucket)
        except ClientError as error:
            raise ContractError("Witness bucket versioning cannot be confirmed") from error
        if versioning.get("Status") != "Enabled":
            raise ContractError("Witness bucket versioning is not enabled")

    def _prefix(self, application_id, unit_digest):
        identifier(application_id)
        digest(unit_digest)
        return f"authority-witness/{self.tenant_id}/{application_id}/{unit_digest}/"

    def _versions(self, prefix):
        versions = {}
        pages = inventory_pages(self.client, self.bucket, "list_object_versions", "Versions", "DeleteMarkers",
                                prefix=prefix)
        for entries, delete_markers in pages:
            if delete_markers:
                raise ContractError("Authority witness entry was hidden by a delete marker")
            for version in entries:
                key = inventory_identifier(version, "Key")
                version_id = inventory_identifier(version, "VersionId")
                if not key.startswith(prefix) or version_id == "null":
                    raise ContractError("Authority witness entry does not match its version scope")
                if version.get("IsLatest") is not True or key in versions:
                    raise ContractError("Authority witness entry was rewritten or its latest version is missing")
                versions[key] = version_id
                if len(versions) > self.max_entries:
                    raise ContractError("Authority witness longer than its bound")
        return versions

    def _locked_body(self, key, version_id):
        response = self.client.get_object(Bucket=self.bucket, Key=key, VersionId=version_id)
        stream = response["Body"]
        try:
            mode, until = response.get("ObjectLockMode"), response.get("ObjectLockRetainUntilDate")
            if mode not in _MODES or until is None:
                raise ContractError("Authority witness entry is not locked")
            if self.mode == "COMPLIANCE" and mode != self.mode:
                raise ContractError("Authority witness requires compliance-mode retention")
            if response.get("VersionId") != version_id:
                raise ContractError("Authority witness returned a different version")
            body = stream.read(_MAX_ENTRY_BYTES + 1)
            if len(body) > _MAX_ENTRY_BYTES:
                raise ContractError("Authority witness entry exceeds its size bound")
            return body, mode, utc(until), response.get("Metadata", {}).get(_APPEND_ID_METADATA)
        finally:
            stream.close()

    def _chain(self, application_id, unit_digest):
        """Verify every version and retain only the last verified record."""
        prefix = self._prefix(application_id, unit_digest)
        versions = self._versions(prefix)
        previous, latest, until = _GENESIS, None, None
        for number in range(1, len(versions) + 1):
            key = f"{prefix}{number:012d}.json"
            if key not in versions:
                raise ContractError("Authority witness sequence has a gap")
            body, _, until, _ = self._locked_body(key, versions[key])
            try:
                entry = json.loads(body)
            except (ValueError, RecursionError) as error:
                raise ContractError("Authority witness entry is malformed") from error
            if (type(entry) is not dict or set(entry) != _ENTRY_FIELDS
                    or canonical_json(entry, limit=_MAX_ENTRY_BYTES).encode() != body
                    or type(entry.get("seq")) is not int
                    or type(entry.get("record")) is not dict
                    or (entry.get("seq"), entry.get("prev"), entry.get("tenant_id"),
                        entry.get("application_id"), entry.get("unit_digest"))
                    != (number, previous, self.tenant_id, application_id, unit_digest)):
                raise ContractError("Authority witness chain is broken")
            try:
                identifier(entry["action"], "action", limit=512)
            except ContractError as error:
                raise ContractError("Authority witness chain has an invalid action") from error
            latest = entry["record"]
            previous = hashlib.sha256(body).hexdigest()
        if until is not None and until <= self.clock():
            raise ContractError("Latest authority witness entry is no longer locked")
        return len(versions), previous, latest

    def append(self, application_id, unit_digest, action, document):
        prefix = self._prefix(application_id, unit_digest)
        identifier(action, "action", limit=512)
        if type(document) is not dict:
            raise ContractError("Authority record document required")
        self.require_locked_bucket()
        count, previous, _ = self._chain(application_id, unit_digest)
        if count == self.max_entries:
            raise ContractError("Authority witness longer than its bound")
        seq = count + 1
        body = canonical_json({
            "tenant_id": self.tenant_id, "application_id": application_id,
            "unit_digest": unit_digest, "action": action, "record": document,
            "seq": seq, "prev": previous}, limit=_MAX_ENTRY_BYTES).encode()
        until = self.clock() + self.retention
        key = f"{prefix}{seq:012d}.json"
        append_id = uuid4().hex
        try:
            put = self.write_client.put_object(
                Bucket=self.bucket, Key=key, Body=body, IfNoneMatch="*",
                ContentType="application/json", ObjectLockMode=self.mode,
                ObjectLockRetainUntilDate=until,
                Metadata={_APPEND_ID_METADATA: append_id},
                ChecksumSHA256=base64.b64encode(hashlib.sha256(body).digest()).decode())
        except ClientError as error:
            if error.response.get("ResponseMetadata", {}).get("HTTPStatusCode") not in {500, 502, 503, 504}:
                raise ContractError("Authority witness append refused") from error
            version = self._reconcile_append(key)
        except (ConnectionClosedError, ReadTimeoutError):
            version = self._reconcile_append(key)
        else:
            version = put.get("VersionId")
        try:
            if not isinstance(version, str) or not version or version == "null":
                raise ContractError("Authority witness append missing its version")
            retained, mode, locked_until, stored_append_id = self._locked_body(key, version)
            if stored_append_id != append_id:
                raise ContractError("Authority witness append identity does not match")
            if retained != body:
                raise ContractError("Authority witness entry differs after append")
            if (mode != self.mode or locked_until < until - timedelta(seconds=1)
                    or locked_until <= self.clock()):
                raise ContractError("Authority witness entry stored without its lock")
            if self._versions(key) != {key: version}:
                raise ContractError("Authority witness entry version changed after append")
        except (BotoCoreError, ClientError) as error:
            raise ContractError("Authority witness append could not be confirmed") from error

    def _reconcile_append(self, key):
        # Only the exact, unique retained version can settle an uncertain PUT.
        # Another writer may have appended identical bytes with a different ID.
        try:
            versions = self._versions(key)
        except (BotoCoreError, ClientError) as error:
            raise ContractError("Authority witness append could not be confirmed") from error
        if set(versions) != {key}:
            raise ContractError("Authority witness append could not be confirmed")
        return versions[key]

    def latest(self, application_id, unit_digest):
        self.require_locked_bucket()
        _, _, latest = self._chain(application_id, unit_digest)
        return latest
