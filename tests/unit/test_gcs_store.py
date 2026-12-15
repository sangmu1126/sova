"""GCS as an object-storage side, on recorded REST answers."""

from contextlib import closing
import io
import json

from botocore.exceptions import ClientError
import pytest

from sova.adapters.gcp_rest import GcpRest
from sova.adapters.gcs_store import GcsBucketIamAccess, GcsS3Client
from sova.domain.contracts import ContractError

B = "https://storage.googleapis.com/storage/v1/b/orders-src"
UPLOAD = "https://storage.googleapis.com/upload/storage/v1/b/orders-src/o"
SESSION = UPLOAD + "?uploadType=resumable&upload_id=fixture"
TROUBLE = "https://policytroubleshooter.googleapis.com/v3/iam:troubleshoot"
APP, OTHER = "serviceAccount:app@p.iam.gserviceaccount.com", "serviceAccount:batch@p.iam.gserviceaccount.com"


class Raw:
    def __init__(self, data):
        self.data, self.decoded = io.BytesIO(data), []

    def read(self, size=-1, decode_content=True):
        self.decoded.append(decode_content)
        return self.data.read(size)


class Response:
    def __init__(self, status, body=None, raw=b"", headers=None):
        self.status_code, self._body = status, body
        self.content = json.dumps(body).encode() if body is not None else b""
        self.raw, self.headers = Raw(raw), headers or {}
        self.closed = False

    def json(self):
        return self._body

    def close(self):
        self.closed = True


class Store:
    def __init__(self):
        self.policy = {"etag": "e1", "version": 3, "bindings": [
            {"role": "roles/storage.objectAdmin", "members": [APP, OTHER]},
            {"role": "roles/storage.objectViewer", "members": [OTHER, "group:auditors@x.test"]}]}
        self.labels = {"sova-test": "run1"}
        self.metageneration = 5  # GCS: IAM and label writes both bump it
        self.access = {}
        self.requests = []
        self.chunks = []
        self.upload_location = SESSION
        self.follow_redirects = []
        self.upload_redirect = False
        self.reported_range = "complete"
        self.receipt_overrides = {}
        self.bucket_metadata = {}
        self.troubleshoot_tuple = {}

    def request(self, method, url, json=None, params=None, timeout=None, data=None,
                headers=None, stream=False, allow_redirects=True):
        self.requests.append((method, url, params, headers))
        self.follow_redirects.append(allow_redirects)
        if url == B + "/iam" and method == "GET":
            return Response(200, self.policy)
        if url == B + "/iam" and method == "PUT":
            if json.get("etag") != self.policy["etag"]:
                return Response(412, {"error": {"status": "FAILED_PRECONDITION"}})
            self.policy = {**json, "etag": "e2"}
            self.metageneration += 1
            return Response(200, self.policy)
        if url == B and method == "GET":
            return Response(200, {"name": "orders-src", "labels": dict(self.labels),
                                  "metageneration": str(self.metageneration),
                                  "iamConfiguration": {"uniformBucketLevelAccess": {"enabled": True},
                                                       "publicAccessPrevention": "enforced"},
                                  **self.bucket_metadata})
        if url == B and method == "PATCH":
            expected = (params or {}).get("ifMetagenerationMatch")
            if expected is not None and expected != str(self.metageneration):
                return Response(412, {"error": {"status": "FAILED_PRECONDITION"}})
            self.metageneration += 1
            for k, v in json["labels"].items():
                if v is None:
                    self.labels.pop(k, None)
                else:
                    self.labels[k] = v
            return Response(200, {})
        if url == TROUBLE:
            member = json["accessTuple"]["principal"]
            permission = json["accessTuple"]["permission"]
            return Response(200, {"accessTuple": json["accessTuple"] | self.troubleshoot_tuple,
                                  "overallAccessState": self.access.get(
                (member, permission), self.access.get(member, "CAN_ACCESS"))})
        if url == B + "/o/a%2Fb.gz":
            generation = (params or {}).get("generation", "77")
            if (params or {}).get("alt") == "media":
                return Response(200, raw=b"\x1f\x8b\x08" if generation == "77" else b"old")
            return Response(200, {"name": "a/b.gz", "generation": generation, "size": "3",
                                  "contentEncoding": "gzip", "metadata": {"k": "v"},
                                  "etag": f"etag-{generation}"})
        if url == UPLOAD:
            self.upload_key = json["name"]
            return Response(200, headers={"Location": self.upload_location})
        if url == SESSION:
            if self.upload_redirect:
                return Response(307, headers={"Location": "https://other.invalid/receive"})
            span = headers["Content-Range"]
            self.chunks.append((span, len(data)))
            bounds, total = span.split("/")
            if total != "*":
                return Response(200, {"etag": "x", "bucket": "orders-src", "name": self.upload_key,
                                      "size": total, **self.receipt_overrides})
            acknowledged = f"bytes=0-{bounds.rsplit('-', 1)[-1]}" if self.reported_range == "complete" else self.reported_range
            return Response(308, headers={"Range": acknowledged})
        return Response(404, {"error": {"status": "NOT_FOUND"}})


def rest(store):
    return GcpRest(store, "sova-test-project")


@pytest.mark.parametrize("metadata", [{"defaultEventBasedHold": True},
                                      {"objectRetention": {"mode": "Enabled"}},
                                      {"retentionPolicy": {"retentionPeriod": "30"}}])
def test_gcs_bucket_retention_includes_automatic_holds(metadata):
    store = Store()
    store.bucket_metadata = metadata
    client = GcsS3Client(rest(store))
    assert client.get_object_lock_configuration(Bucket="orders-src") == {
        "ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled"}}


@pytest.mark.parametrize(("metadata", "code"), [
    ({}, "ObjectLockConfigurationNotFoundError"),
    ({"defaultEventBasedHold": False, "objectRetention": {"mode": "Disabled"}},
     "ObjectLockConfigurationNotFoundError"),
    ({"defaultEventBasedHold": "false"}, "InvalidRetentionConfiguration"),
    ({"objectRetention": {"mode": "unrecognized"}}, "InvalidRetentionConfiguration"),
    ({"retentionPolicy": None}, "InvalidRetentionConfiguration"),
])
def test_gcs_bucket_malformed_retention_is_distinct_from_no_retention(metadata, code):
    store = Store()
    store.bucket_metadata = metadata
    with pytest.raises(ClientError) as rejected:
        GcsS3Client(rest(store)).get_object_lock_configuration(Bucket="orders-src")
    assert rejected.value.response["Error"]["Code"] == code


class Clock:
    def __init__(self):
        self.now, self.slept = 1_000_000.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def access(store, clock=None, window=420):
    clock = clock or Clock()
    return GcsBucketIamAccess(rest(store), "orders-src", principals={"app": APP, "other": OTHER},
                              propagation_seconds=window, clock=clock, sleep=clock.sleep)


def test_deny_removes_only_those_members_and_marks_the_statement():
    store = Store()
    access(store).deny("FenceWrites", ("app", "other"))
    assert store.policy["bindings"] == [
        {"role": "roles/storage.objectViewer", "members": ["group:auditors@x.test"]}]
    assert store.labels["sova-handoff-fencewrites"] == "deny"
    assert store.labels["sova-test"] == "run1" and store.labels["sova-handoff-at"]


@pytest.mark.parametrize("writers", [
    {"app": "group:writers@x.test"},
    {"app": "serviceAccount:missing-address"},
    {"app": APP, "other": APP},
    {"app": APP, "other": "serviceAccount:" + APP.split(":", 1)[1].upper()},
])
def test_group_or_ambiguous_writer_registration_is_rejected_before_mutation(writers):
    store = Store()
    original = store.policy.copy()
    with pytest.raises(ContractError, match="individual user or service account|must be distinct"):
        GcsBucketIamAccess(rest(store), "orders-src", principals=writers)
    assert store.policy == original and store.labels == {"sova-test": "run1"}


@pytest.mark.parametrize("inaccurate", [
    {"principal": "different@example.test"}, {"permission": "storage.objects.get"},
    {"fullResourceName": "//storage.googleapis.com/projects/_/buckets/other"},
    {"principal": None},
])
def test_policy_answer_from_another_scope_does_not_certify_deny_or_allow(inaccurate):
    store = Store()
    controlled = access(store)
    controlled.deny("FenceWrites", ("app",))
    store.troubleshoot_tuple = inaccurate
    store.access = {APP.partition(":")[2]: "CANNOT_ACCESS"}
    assert controlled.denied(("app",), by="FenceWrites") == {"app": False}
    store.access = {APP.partition(":")[2]: "CAN_ACCESS"}
    assert controlled.writable_by("app") is False


@pytest.mark.parametrize("config", [{}, {"uniformBucketLevelAccess": {"enabled": True}},
                                   {"uniformBucketLevelAccess": {"enabled": False},
                                    "publicAccessPrevention": "enforced"}])
def test_cloud_bucket_iam_cannot_prove_a_fence_if_public_or_legacy_access_is_possible(config):
    store = Store()
    controlled = access(store)
    controlled.deny("FenceWrites", ("app",))
    store.bucket_metadata = {"iamConfiguration": config}
    store.access = {APP.partition(":")[2]: "CANNOT_ACCESS"}
    assert controlled.denied(("app",), by="FenceWrites") == {"app": False}
    assert controlled.writable_by("app") is False
    with pytest.raises(ContractError, match="private bucket with uniform access"):
        controlled.open_writer("app")


def test_metadata_mutation_and_forged_markers_do_not_count_as_a_writer_fence():
    store = Store()
    member = APP.partition(":")[2]
    store.access = {member: "CANNOT_ACCESS", (member, "storage.objects.update"): "CAN_ACCESS"}
    controlled = access(store)
    controlled.deny("FenceWrites", ("app",))
    assert controlled.denied(("app",), by="FenceWrites") == {"app": False}
    del store.access[(member, "storage.objects.update")]
    assert controlled.denied(("app",), by="FenceWrites") == {"app": True}
    for key, malformed in (("sova-handoff-fencewrites", "pending"), ("sova-handoff-at", "unknown")):
        assert len(store.labels["sova-handoff-bindings"]) == 52
        old = store.labels[key]
        store.labels[key] = malformed
        assert controlled.denied(("app",), by="FenceWrites") == {"app": False}
        store.labels[key] = old


def test_initial_copy_marker_keeps_the_verified_target_deny_and_cannot_replace_it():
    store = Store()
    member = APP.partition(":")[2]
    store.access = {member: "CANNOT_ACCESS"}
    controlled = access(store)
    controlled.deny("TargetNoAccess", ("app",))
    client = GcsS3Client(rest(store))
    tags = client.get_bucket_tagging(Bucket="orders-src")["TagSet"]
    tags.append({"Key": "sova-handoff-sync", "Value": "initial-copy"})
    client.put_bucket_tagging(Bucket="orders-src", Tagging={"TagSet": tags})
    assert controlled.denied(("app",)) == {"app": True}
    assert store.labels["sova-handoff-sync"] == "initial-copy"
    assert store.labels["sova-handoff-meta"] == str(store.metageneration)
    with pytest.raises(ContractError, match="cannot change the handoff IAM markers"):
        client.put_bucket_tagging(Bucket="orders-src", Tagging={"TagSet": []})


def test_a_policy_changed_in_between_is_not_overwritten():
    store = Store()
    a = access(store)
    read = store.request

    def racing(method, url, **kwargs):
        answer = read(method, url, **kwargs)
        if method == "GET" and url == B + "/iam":
            store.policy = {**store.policy, "etag": "e9"}  # someone else wrote meanwhile
        return answer

    store.request = racing
    with pytest.raises(ContractError, match="changed in between"):
        a.deny("FenceWrites", ("app",))


def test_bucket_policy_without_an_etag_is_never_replaced():
    store = Store()
    store.policy.pop("etag")
    with pytest.raises(ContractError, match="Versioned bucket IAM policy required"):
        access(store).deny("FenceWrites", ("app",))
    assert not any(method == "PUT" for method, *_ in store.requests)


def test_only_cannot_access_is_denied_and_only_can_access_is_writable():
    store = Store()
    a = access(store)
    store.access = {"app@p.iam.gserviceaccount.com": "CANNOT_ACCESS",
                    "batch@p.iam.gserviceaccount.com": "UNKNOWN_CONDITIONAL"}
    assert a.denied(("app", "other")) == {"app": False, "other": False}  # nothing denied yet
    a.deny("PauseAdmission", ("other",))
    assert a.denied(("app", "other")) == {"app": True, "other": False}
    assert a.denied(("app",), by="FenceWrites") == {"app": False}  # not that marker
    a.deny("FenceWrites", ("app",))
    assert a.denied(("app",), by="FenceWrites") == {"app": True}
    assert a.writable_by("other") is False
    store.access = {}
    assert a.writable_by("app") is True
    with pytest.raises(ContractError):
        a.denied(("nobody",))


def test_objects_are_read_as_stored_at_the_generation_read():
    store = Store()
    found = GcsS3Client(rest(store)).get_object(Bucket="orders-src", Key="a/b.gz")
    assert found["ContentEncoding"] == "gzip" and found["Metadata"] == {"k": "v"}
    assert b"".join(found["Body"].iter_chunks(2)) == b"\x1f\x8b\x08"
    method, url, params, headers = store.requests[-1]
    assert params == {"alt": "media", "generation": "77"}
    assert headers == {"Accept-Encoding": "gzip"}  # no decompressive transcoding
    assert store.follow_redirects[-1] is False
    assert found["Body"].response.raw.decoded and not any(found["Body"].response.raw.decoded)


def test_consumer_can_close_a_partially_read_gcs_object():
    client = GcsS3Client(rest(Store()))
    result = client.get_object(Bucket="orders-src", Key="a/b.gz")
    with closing(result["Body"]) as body:
        assert body.read(1) == b"\x1f"
        assert not body.response.closed
    assert body.response.closed


def test_gcs_transfer_reads_the_selected_generation_and_requires_its_etag():
    store = Store()
    client = GcsS3Client(rest(store))
    result = client.get_object(Bucket="orders-src", Key="a/b.gz", VersionId="76", IfMatch="etag-76")
    assert result["VersionId"] == "76" and result["Body"].read() == b"old"
    assert [entry[2] for entry in store.requests] == [
        {"generation": "76"}, {"alt": "media", "generation": "76"},
    ]
    with pytest.raises(ClientError, match="PreconditionFailed"):
        client.get_object(Bucket="orders-src", Key="a/b.gz", VersionId="76", IfMatch="etag-77")
    assert store.requests[-1][2] == {"generation": "76"}
    assert client.get_object_tagging(Bucket="orders-src", Key="a/b.gz", VersionId="76") == {
        "TagSet": [], "VersionId": "76",
    }


def test_object_inventory_refuses_repeated_provider_pagination():
    store = Store()
    calls = []

    def repeated(method, url, *, params, **_):
        calls.append(params.get("pageToken"))
        assert len(calls) <= 2, "The iterator repeated the provider cursor"
        return Response(200, {"items": [{"name": "order", "size": "12"}], "nextPageToken": "cursor"})

    store.request = repeated
    pages = GcsS3Client(rest(store)).get_paginator("list_objects_v2").paginate(Bucket="orders-src")
    assert next(pages) == {"Name": "orders-src", "IsTruncated": True,
                           "Contents": [{"Key": "order", "Size": 12}]}
    with pytest.raises(ContractError, match="repeated provider page token"):
        next(pages)
    assert calls == [None, "cursor"]


def _xml_upload_page(*, bucket="orders-src", truncated="false", markers="", upload=""):
    return (f'<ListMultipartUploadsResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
            f"<Bucket>{bucket}</Bucket><IsTruncated>{truncated}</IsTruncated>{markers}{upload}"
            "</ListMultipartUploadsResult>").encode()


def _xml_inventory(responses, calls):
    store = Store()

    def fetch(method, url, *, params, **_):
        calls.append(params)
        response = Response(200)
        response.content = next(responses)
        return response

    store.request = fetch
    return GcsS3Client(rest(store)).get_paginator("list_multipart_uploads").paginate(Bucket="orders-src")


def test_multipart_inventory_requires_an_exact_bucket_and_advanced_cursor():
    marker = "<NextKeyMarker>orders</NextKeyMarker><NextUploadIdMarker>upload1</NextUploadIdMarker>"
    first = "<Upload><Key>orders</Key><UploadId>upload1</UploadId></Upload>"
    second = "<Upload><Key>orders</Key><UploadId>upload2</UploadId></Upload>"
    page = _xml_upload_page(truncated="true", markers=marker, upload=first)
    calls = []
    accepted = list(_xml_inventory(iter((page, _xml_upload_page(upload=second))), calls))
    assert [(group["Bucket"], group["IsTruncated"]) for group in accepted] == [
        ("orders-src", True), ("orders-src", False)]
    assert [item["UploadId"] for group in accepted for item in group["Uploads"]] == ["upload1", "upload2"]
    assert calls == [{"uploads": ""}, {"uploads": "", "key-marker": "orders", "upload-id-marker": "upload1"}]
    calls.clear()
    with pytest.raises(ContractError, match="repeated GCS multipart inventory marker"):
        list(_xml_inventory(iter((page, page)), calls))
    assert len(calls) == 2


@pytest.mark.parametrize("untrusted", [
    b"<Error/>", _xml_upload_page(bucket="somewhere-else"), _xml_upload_page(truncated="unexpected"),
    _xml_upload_page(truncated="true"), _xml_upload_page(upload="<Upload><Key>orders</Key></Upload>"),
])
def test_invalid_multipart_inventory_cannot_be_confirmed_empty(untrusted):
    calls = []
    with pytest.raises(ContractError):
        next(_xml_inventory(iter((untrusted,)), calls))
    assert len(calls) == 1


def test_uploads_are_streamed_in_resumable_chunks(monkeypatch):
    import sova.adapters.gcs_store as gcs

    monkeypatch.setattr(gcs, "_CHUNK", 4)
    store = Store()
    GcsS3Client(rest(store)).upload_fileobj(io.BytesIO(b"0123456789"), "orders-src", "k",
                                            ExtraArgs={"ContentType": "text/plain"})
    assert store.chunks == [("bytes 0-3/*", 4), ("bytes 4-7/*", 4), ("bytes 8-9/10", 2)]
    assert not any(store.follow_redirects)
    with pytest.raises(ContractError, match="no tags"):
        GcsS3Client(rest(store)).put_object(Bucket="orders-src", Key="k", Body=b"x",
                                            Tagging="a=b")


@pytest.mark.parametrize("location", [
    None,
    "https://other.invalid/receive?upload_id=fixture",
    SESSION.replace("https://", "http://"),
    SESSION.replace("orders-src", "other-bucket"),
    SESSION.replace("storage.googleapis.com", "storage.googleapis.com:8443"),
    SESSION.replace("https://", "https://user@"),
    SESSION + "&upload_id=other",
    SESSION + "#other",
])
def test_upload_rejects_unbound_session_before_sending_object_bytes(location):
    store = Store()
    store.upload_location = location
    with pytest.raises(ContractError, match="Invalid GCS upload session URL"):
        GcsS3Client(rest(store)).put_object(Bucket="orders-src", Key="k", Body=b"fixture-order")
    assert [(method, url) for method, url, _, _ in store.requests] == [("POST", UPLOAD)]


def test_upload_does_not_follow_a_chunk_redirect():
    store = Store()
    store.upload_redirect = True
    with pytest.raises(ClientError, match="307"):
        GcsS3Client(rest(store)).put_object(Bucket="orders-src", Key="k", Body=b"fixture-order")
    assert [url for _, url, _, _ in store.requests] == [UPLOAD, SESSION]
    assert not any(store.follow_redirects)


@pytest.mark.parametrize("acknowledged", [None, "bytes=0-2", "bytes=1-3", "bytes=0-8"])
def test_upload_stops_when_the_provider_does_not_acknowledge_the_full_chunk(monkeypatch, acknowledged):
    import sova.adapters.gcs_store as gcs

    monkeypatch.setattr(gcs, "_CHUNK", 4)
    store = Store()
    store.reported_range = acknowledged
    with pytest.raises(ContractError, match="did not acknowledge the entire uploaded chunk"):
        GcsS3Client(rest(store)).upload_fileobj(io.BytesIO(b"0123456789"), "orders-src", "k")
    assert store.chunks == [("bytes 0-3/*", 4)]


@pytest.mark.parametrize("changes", [
    {"etag": None}, {"bucket": "other-bucket"}, {"name": "other-key"}, {"size": "19"},
])
def test_upload_requires_a_final_receipt_bound_to_the_exact_object(changes):
    store = Store()
    store.receipt_overrides = changes
    with pytest.raises(ContractError, match="final upload receipt does not match the object"):
        GcsS3Client(rest(store)).put_object(Bucket="orders-src", Key="k", Body=b"fixture-order")
    assert store.chunks == [("bytes 0-12/13", 13)]


def test_a_denial_counts_only_after_the_propagation_window_and_while_unchanged():
    store, clock = Store(), Clock()
    a = access(store, clock, window=420)
    store.access = {"app@p.iam.gserviceaccount.com": "CANNOT_ACCESS",
                    "batch@p.iam.gserviceaccount.com": "CANNOT_ACCESS"}
    a.deny("PauseAdmission", ("app", "other"))
    assert clock.slept == [420]  # the fencing step itself waits the window out
    assert a.denied(("app", "other")) == {"app": True, "other": True}
    a.deny("FenceWrites", ("app", "other"))  # nothing left to remove: no new wait
    assert clock.slept == [420]
    store.policy["bindings"].append({"role": "roles/storage.objectViewer",
                                     "members": ["user:someone@x.test"]})  # an outside edit
    assert a.denied(("app",)) == {"app": False}  # its time is unknown
    a.deny("FenceWrites", ("app", "other"))  # adopting it starts the window again
    assert clock.slept == [420, 420] and a.denied(("app",)) == {"app": True}
    store.metageneration += 1  # any other change to the bucket, e.g. its labels
    assert a.denied(("app",)) == {"app": False}


def test_the_handoffs_own_label_write_does_not_unsettle_it():
    """On GCS the policy etag follows the bucket's metadata, so the label
    write itself would look like a change; the metageneration it records is
    the one its own conditional write produces."""
    store, clock = Store(), Clock()
    a = access(store, clock, window=10)
    store.access = {"app@p.iam.gserviceaccount.com": "CANNOT_ACCESS"}
    a.deny("PauseAdmission", ("app",))
    assert store.labels["sova-handoff-meta"] == str(store.metageneration)
    assert a.denied(("app",)) == {"app": True}


def test_a_fresh_grant_is_not_yet_writable():
    store, clock = Store(), Clock()
    a = access(store, clock, window=60)
    store.policy["bindings"] = []
    clock.sleep = lambda seconds: None  # observe before the window ends
    a.sleep = clock.sleep
    a.open_writer("app")
    assert a.writable_by("app") is False
    clock.now += 60
    assert a.writable_by("app") is True


def test_a_bucket_nobody_may_write_is_not_staged_until_the_handoff_denies():
    store = Store()
    store.policy["bindings"] = []
    store.access = {"app@p.iam.gserviceaccount.com": "CANNOT_ACCESS",
                    "batch@p.iam.gserviceaccount.com": "CANNOT_ACCESS"}
    a = access(store, window=0)
    assert a.denied(("app", "other")) == {"app": False, "other": False}
    a.deny("TargetNoAccess", ("app", "other"))
    assert a.denied(("app", "other")) == {"app": True, "other": True}
