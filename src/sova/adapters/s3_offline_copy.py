"""Reference adapter: offline copy of one object-storage bucket to another.

The two buckets may belong to different providers. Each side has its own S3
API client (any S3-compatible endpoint, with its own credentials) and its own
``BucketAccess`` for the provider's access model, so the data path does not
depend on who holds either bucket. Every postcondition is read back from the
stores themselves:

* stage_target - the target bucket exists with the source's versioning, both
  buckets allow ordinary copies, and every registered writer is denied on it;
* verify_return_target (failback) - the original source still exists, every
  writer is denied there, and no multipart upload is in progress on it;
* start_sync - an initial copy while the source still accepts writes, marked
  by a tag on the target bucket;
* pause_admission - every registered writer is denied every request on the
  source;
* fence_source_writes - the fence's own denial covers every writer and no
  multipart upload is in progress on the source. An upload started before
  the fence may hold business data the client still means to complete: the
  operator completes or aborts it, the adapter never discards it;
* copy_content / apply_final_changes - every current object of the source is
  on the target with the same bytes (SHA-256), content headers, user metadata
  and tags; target objects the source does not have are removed;
* verify_final_state - the same comparison, and the source holds no version
  history (noncurrent versions, delete markers) that a current-state copy
  would lose, unless the adapter was built to accept that loss;
* activate_target - the application may write the target, every other writer
  stays denied there, and the source stays denied;
* commit_route - the route points at the target bucket.

Limits of this reference: current versions only; buckets with object-lock
retention or legal holds require a separate preservation path; server-side
encryption follows each store's default and is not
compared; object ACLs are not copied (access is the bucket's, through
``BucketAccess``); every comparison reads each object through this process,
bounded by ``max_objects``.
"""

import hashlib
from contextlib import closing
from dataclasses import dataclass
from urllib.parse import urlencode

from botocore.exceptions import ClientError, PaginationError

from sova.adapters.evidence_bounds import bounded
from sova.domain.contracts import ContractError, EffectObservation, EffectStatus, canonical_json

ACTIONS = frozenset({"stage_target", "verify_return_target", "start_sync", "pause_admission",
                     "fence_source_writes", "copy_content", "apply_final_changes",
                     "verify_final_state", "activate_target", "commit_route"})
SYNC_TAG = "sova-handoff-sync"
_HEADERS = ("ContentType", "CacheControl", "ContentDisposition", "ContentEncoding",
            "ContentLanguage")
_LOCK = ("ObjectLockMode", "ObjectLockRetainUntilDate", "ObjectLockLegalHoldStatus")
_CHUNK = 1 << 20
_MAX_PAGES = 1024
_MAX_ROWS_PER_PAGE = 1000


class _TooMany(ContractError):
    """More objects than this adapter is bounded to read."""


class _UncertainInventory(ContractError):
    """A page has duplicated, missing or malformed object identity."""


class _UnsupportedRetention(ContractError):
    """A bucket's retention prevents a verified ordinary copy."""


def _code(error):
    return error.response.get("Error", {}).get("Code", "")


@dataclass(frozen=True)
class _ObjectSnapshot:
    fingerprint: dict
    version: str | None
    etag: str | None


def _require_unretained_objects(*inventories):
    if any(snapshot.fingerprint.keys() & _LOCK
           for inventory in inventories for snapshot in inventory.values()):
        raise _UnsupportedRetention("Object retention requires a dedicated preservation path")


def _object_metadata(response):
    return {
        **{name: response.get(name) for name in _HEADERS},
        "metadata": dict(sorted(response.get("Metadata", {}).items())),
        **{name: str(response[name]) for name in _LOCK if name in response},
    }


class S3OfflineCopyAdapter:
    def __init__(self, adapter_id, *, source, target, app_principal, writer_principals, route,
                 max_objects=10_000, accept_history_loss=False):
        """``source`` and ``target`` are ``(client, bucket, access)`` triples."""
        for side in (source, target):
            if type(side) is not tuple or len(side) != 3:
                raise ContractError("(client, bucket, access) required for each side")
        if not all(callable(getattr(route, n, None)) for n in ("get", "set")):
            raise ContractError("A route store required")
        writers = tuple(writer_principals or ())
        if not writers or app_principal not in writers:
            raise ContractError("The application must be a registered writer")
        if type(max_objects) is not int or not 1 <= max_objects <= 1_000_000:
            raise ContractError("Bounded object count required")
        self.adapter_id, self.route = adapter_id, route
        self.sides = {"source": source, "target": target}
        self.app, self.writers = app_principal, writers
        self.other_writers = tuple(writer for writer in writers if writer != app_principal)
        self.max_objects, self.accept_history_loss = max_objects, accept_history_loss

    # -- EffectAdapter -------------------------------------------------------
    def validate(self, command):
        if command.adapter_id != self.adapter_id or command.action not in ACTIONS:
            raise ContractError("Unsupported handoff action for this adapter")

    def apply(self, command):
        getattr(self, "_" + command.action)()

    def readback(self, command, now):
        try:
            holds, detail = getattr(self, "_check_" + command.action)()
        except _TooMany:
            holds, detail = False, {"reason": "object bound exceeded",
                                    "max_objects": self.max_objects}
        except _UncertainInventory:
            holds, detail = False, {"reason": "object inventory incomplete or ambiguous"}
        except _UnsupportedRetention as error:
            holds, detail = False, {"reason": str(error)}
        return EffectObservation(
            command.scope, command.fingerprint,
            EffectStatus.APPLIED if holds else EffectStatus.UNKNOWN, now,
            canonical_json({"action": command.action, **bounded(detail)}, limit=8192))

    # -- reading the stores --------------------------------------------------
    def _client(self, side):
        return self.sides[side][0]

    def _bucket(self, side):
        return self.sides[side][1]

    def _access(self, side):
        return self.sides[side][2]

    def _ref(self, side):
        return f"{self._client(side).meta.endpoint_url}/{self._bucket(side)}"

    def _exists(self, side):
        try:
            self._client(side).head_bucket(Bucket=self._bucket(side))
            return True
        except ClientError as error:
            if _code(error) in ("404", "NoSuchBucket", "NotFound"):
                return False
            raise

    def _versioning(self, side):
        status = self._client(side).get_bucket_versioning(Bucket=self._bucket(side))
        return status.get("Status", "Disabled")

    def _object_lock(self, side):
        try:
            config = self._client(side).get_object_lock_configuration(
                Bucket=self._bucket(side))
        except ClientError as error:
            if _code(error) == "ObjectLockConfigurationNotFoundError":
                return "Disabled"
            raise _UnsupportedRetention("Bucket retention state could not be established") from error
        settings = config.get("ObjectLockConfiguration") if isinstance(config, dict) else None
        if not isinstance(settings, dict) or settings.get("ObjectLockEnabled") != "Enabled":
            raise _UnsupportedRetention("Bucket retention state could not be established")
        return "Enabled"

    def _require_ordinary_copy(self):
        if self._object_lock("source") == "Enabled" or (
                self._exists("target") and self._object_lock("target") == "Enabled"):
            raise _UnsupportedRetention("Bucket retention requires a dedicated preservation path")

    def _keys(self, side):
        keys = set()
        for (rows,) in self._inventory_pages(side, "list_objects_v2", "Contents"):
            for row in rows:
                key = self._row_identifier(row, "Key")
                if key in keys:
                    raise _UncertainInventory("Object listing does not identify each object once")
                keys.add(key)
                if len(keys) > self.max_objects:
                    raise _TooMany
        return sorted(keys)

    def _inventory_pages(self, side, operation, *fields):
        bucket = self._bucket(side)
        name_field = "Bucket" if operation == "list_multipart_uploads" else "Name"
        pages = self._client(side).get_paginator(operation).paginate(Bucket=bucket)
        truncated = True
        try:
            for index, page in enumerate(pages, start=1):
                if (not truncated or index > _MAX_PAGES or type(page) is not dict
                        or page.get(name_field) != bucket or type(page.get("IsTruncated")) is not bool):
                    raise _UncertainInventory("Object inventory page identity or completeness differs")
                rows = [page.get(field, []) for field in fields]
                if any(type(group) is not list for group in rows) or sum(map(len, rows)) > _MAX_ROWS_PER_PAGE:
                    raise _UncertainInventory("Object inventory page size or shape differs")
                truncated = page["IsTruncated"]
                yield rows
        except PaginationError as error:
            raise _UncertainInventory("Object inventory cursor could not advance") from error
        if truncated:
            raise _UncertainInventory("Object inventory ended before its final page")

    @staticmethod
    def _row_identifier(row, field):
        value = row.get(field) if type(row) is dict else None
        if type(value) is not str or not 1 <= len(value) <= 2048:
            raise _UncertainInventory("An object inventory row lacks its identity")
        return value

    def _object(self, side, key):
        client, bucket = self._client(side), self._bucket(side)
        response = client.get_object(Bucket=bucket, Key=key)
        h, size = hashlib.sha256(), 0
        with closing(response["Body"]) as body:
            for chunk in body.iter_chunks(_CHUNK):
                h.update(chunk)
                size += len(chunk)
        if type(response.get("ContentLength")) is not int or response["ContentLength"] != size:
            raise ContractError("S3 object stream differs from its reported size")
        version = response.get("VersionId")
        tag_request = {"Bucket": bucket, "Key": key}
        if version is not None:
            tag_request["VersionId"] = version
        tag_response = client.get_object_tagging(**tag_request)
        if "VersionId" in tag_response and tag_response["VersionId"] != version:
            raise ContractError("S3 returned tags for a different object version")
        fingerprint = {
            "sha256": h.hexdigest(), "size": size,
            "tags": sorted([t["Key"], t["Value"]] for t in tag_response.get("TagSet", ())),
            **_object_metadata(response),
        }
        return _ObjectSnapshot(fingerprint, version, response.get("ETag"))

    def _inventory(self, side):
        """Read the current object representations, or None if the bucket is gone."""
        if not self._exists(side):
            return None
        return {key: self._object(side, key) for key in self._keys(side)}

    def _uploads(self, side):
        if not self._exists(side):
            raise _UncertainInventory("Cannot verify pending uploads on a missing bucket")
        uploads = set()
        for (rows,) in self._inventory_pages(side, "list_multipart_uploads", "Uploads"):
            for row in rows:
                upload = (self._row_identifier(row, "Key"), self._row_identifier(row, "UploadId"))
                if upload in uploads:
                    raise _UncertainInventory("Object inventory repeated an in-progress upload")
                uploads.add(upload)
        return len(uploads)

    def _history(self, side, active_keys):
        """Noncurrent versions and delete markers a current-state copy loses."""
        versions, latest, active = set(), set(), set()
        noncurrent = markers = 0
        for objects, deletions in self._inventory_pages(side, "list_object_versions", "Versions", "DeleteMarkers"):
            for rows, deleted in ((objects, False), (deletions, True)):
                for row in rows:
                    key, version = (self._row_identifier(row, field) for field in ("Key", "VersionId"))
                    current = row.get("IsLatest")
                    if type(current) is not bool or (key, version) in versions or (current and key in latest):
                        raise _UncertainInventory("Object inventory version identity or order differs")
                    versions.add((key, version))
                    markers += deleted
                    noncurrent += not deleted and not current
                    if current:
                        latest.add(key)
                        if not deleted:
                            active.add(key)
        if active != active_keys:
            raise _UncertainInventory("Current objects and latest versions differ")
        return {"noncurrent_versions": noncurrent, "delete_markers": markers}

    def _sync_tags(self):
        try:
            tags = self._client("target").get_bucket_tagging(
                Bucket=self._bucket("target")).get("TagSet", [])
        except ClientError as error:
            if _code(error) in ("NoSuchTagSet", "NoSuchBucket"):
                return []
            raise
        return list(tags)

    def _compare(self, *, include_history=False):
        self._require_ordinary_copy()
        source, target = self._inventory("source"), self._inventory("target")
        if source is None or target is None:
            return False, {"source_present": source is not None,
                           "target_present": target is not None}
        _require_unretained_objects(source, target)
        source = {key: item.fingerprint for key, item in source.items()}
        target = {key: item.fingerprint for key, item in target.items()}
        differing = sum(source.get(key) != target.get(key) for key in set(source) | set(target))
        digest = {side: hashlib.sha256(canonical_json(
            {"objects": inventory}, limit=1 << 30).encode()).hexdigest()
            for side, inventory in (("source", source), ("target", target))}
        detail = {"objects": [len(source), len(target)], "sha256": digest, "differing": differing}
        if not include_history:
            return not differing, detail
        history = self._history("source", set(source))
        kept = self.accept_history_loss or not any(history.values())
        return not differing and kept, {**detail, "source_history": history,
                                        "history_loss_accepted": self.accept_history_loss}

    # -- actions ---------------------------------------------------------------
    def _stage_target(self):
        self._require_ordinary_copy()
        client, bucket = self._client("target"), self._bucket("target")
        if not self._exists("target"):
            args = {"Bucket": bucket}
            region = client.meta.region_name
            if region and region != "us-east-1":
                args["CreateBucketConfiguration"] = {"LocationConstraint": region}
            try:
                client.create_bucket(**args)
            except ClientError as error:
                if _code(error) != "BucketAlreadyOwnedByYou":
                    raise
        wanted = self._versioning("source")
        if wanted != "Disabled" and self._versioning("target") != wanted:
            client.put_bucket_versioning(Bucket=bucket,
                                         VersioningConfiguration={"Status": wanted})
        self._access("target").deny("TargetNoAccess", self.writers)

    def _check_stage_target(self):
        if not self._exists("target"):
            return False, {"target_present": False}
        self._require_ordinary_copy()
        config = {side: {"versioning": self._versioning(side),
                         "object_lock": "Disabled"}
                  for side in ("source", "target")}
        denied = self._access("target").denied(self.writers)
        return config["source"] == config["target"] and all(denied.values()), {
            "target_present": True, "configuration": config, "target_writers_denied": denied}

    def _verify_return_target(self):
        return None  # verification only: the readback is the check

    def _check_verify_return_target(self):
        staged, detail = self._check_stage_target()
        uploads = self._uploads("target")
        return staged and not uploads, {**detail, "pending_upload_count": uploads}

    def _start_sync(self):
        self._copy()
        tags = [t for t in self._sync_tags() if t["Key"] != SYNC_TAG]
        self._client("target").put_bucket_tagging(
            Bucket=self._bucket("target"),
            Tagging={"TagSet": tags + [{"Key": SYNC_TAG, "Value": "initial-copy"}]})

    def _check_start_sync(self):
        self._require_ordinary_copy()
        marked = any(t["Key"] == SYNC_TAG for t in self._sync_tags())
        return marked, {"sync_marked": marked}

    def _pause_admission(self):
        self._access("source").deny("PauseAdmission", self.writers)

    def _check_pause_admission(self):
        denied = self._access("source").denied(self.writers)
        return all(denied.values()), {"source_writers_denied": denied}

    def _fence_source_writes(self):
        self._access("source").deny("FenceWrites", self.writers)

    def _check_fence_source_writes(self):
        denied = self._access("source").denied(self.writers, by="FenceWrites")
        uploads = self._uploads("source")
        return all(denied.values()) and not uploads, {
            "source_writers_fenced": denied, "pending_upload_count": uploads}

    def _copy(self):
        self._require_ordinary_copy()
        source, target = self._inventory("source"), self._inventory("target")
        if source is None or target is None:
            raise ContractError("Both buckets must exist to copy")
        _require_unretained_objects(source, target)
        client, bucket = self._client("target"), self._bucket("target")
        if (getattr(client, "supports_object_tags", True) is False
                and any(snapshot.fingerprint["tags"] for snapshot in source.values())):
            raise ContractError("Destination storage has no tags to copy the source metadata")
        source_client, source_bucket = self._client("source"), self._bucket("source")
        for key, snapshot in sorted(source.items()):
            fingerprint = snapshot.fingerprint
            if key in target and target[key].fingerprint == fingerprint:
                continue
            request = {"Bucket": source_bucket, "Key": key}
            if snapshot.version is not None:
                request["VersionId"] = snapshot.version
            if snapshot.etag is not None:
                request["IfMatch"] = snapshot.etag
            elif snapshot.version in (None, "null"):
                raise ContractError("An object snapshot requires a version or ETag for transfer")
            response = source_client.get_object(**request)
            with closing(response["Body"]) as body:
                expected_metadata = {name: value for name, value in fingerprint.items()
                                     if name not in ("sha256", "size", "tags")}
                if ((response.get("VersionId"), response.get("ETag"), response.get("ContentLength"))
                        != (snapshot.version, snapshot.etag, fingerprint["size"])
                        or _object_metadata(response) != expected_metadata):
                    raise ContractError("The original object representation is no longer available")
                extra = {name: fingerprint[name] for name in _HEADERS if fingerprint[name]}
                extra["Metadata"] = fingerprint["metadata"]
                if fingerprint["tags"]:
                    extra["Tagging"] = urlencode([tuple(t) for t in fingerprint["tags"]])
                # A replacement also replaces stale target tags.
                client.upload_fileobj(body, bucket, key, ExtraArgs=extra)
        for key in sorted(set(target) - set(source)):
            client.delete_object(Bucket=bucket, Key=key)

    def _copy_content(self):
        self._copy()

    def _check_copy_content(self):
        return self._compare()

    def _apply_final_changes(self):
        self._copy()

    def _check_apply_final_changes(self):
        return self._compare()

    def _verify_final_state(self):
        return None  # measurement only; the readback is the comparison

    def _check_verify_final_state(self):
        return self._compare(include_history=True)

    def _activate_target(self):
        self._require_ordinary_copy()
        if not all(self._access("target").denied(self.other_writers).values()):
            raise ContractError("Unexpected object target writer remains")
        fenced, _ = self._check_fence_source_writes()
        if not fenced:
            raise ContractError("Source object write fence could not be confirmed")
        self._access("target").open_writer(self.app)

    def _check_activate_target(self):
        self._require_ordinary_copy()
        target = self._access("target")
        writable = target.writable_by(self.app)
        others = target.denied(self.other_writers)
        fenced, source = self._check_fence_source_writes()
        return writable and all(others.values()) and fenced, {
            "target_writable_by_application": writable, "target_others_denied": others,
            "source_writers_denied": source["source_writers_fenced"],
            "source_pending_upload_count": source["pending_upload_count"]}

    def _commit_route(self):
        ready, _ = self._check_activate_target()
        if not ready:
            raise ContractError("Single object writer could not be confirmed before route change")
        self.route.set(self._ref("target"))

    def _check_commit_route(self):
        current = self.route.get()
        if current != self._ref("target"):
            return False, {"route": current}
        ready, detail = self._check_activate_target()
        return ready, {"route": current, **detail}
