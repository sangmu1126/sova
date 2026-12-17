"""Check the Azure management and Blob data REST contracts without cloud resources."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import json
from types import SimpleNamespace

import httpx
import pytest
from qualification_postgres import certificates

from sova.adapters.azure_arm_inventory import ARM_SCOPE, BLOB_SCOPE, AzureArmBinding, AzureResourceKind
from sova.adapters.azure_blob_inventory import AzureBlobInventoryBinding, inventory_azure_blob
from sova.adapters.azure_blob_prefix_verification import verify_azure_blob_prefix
from sova.adapters.azure_blob_verification import AzureBlobReadBinding, verify_azure_blob
from sova.domain.contracts import ContractError, ResourceScope, canonical_json
from sova.interfaces.cli import main


_SUBSCRIPTION = "e7b524b1-a8e8-43c2-996b-f8f8c44728f5"
_PREFIX = f"/subscriptions/{_SUBSCRIPTION}/resourceGroups/sova-fixture/providers"
_ACCOUNT_ID = _PREFIX + "/Microsoft.Storage/storageAccounts/sovaproof"
_LINK_ID = _PREFIX + "/Microsoft.Network/privateEndpoints/private-blob"
_CONTENT = b"registered bytes\x00\n"


class Chunks(httpx.AsyncByteStream):
    def __init__(self, content):
        self.content = content

    async def __aiter__(self):
        yield self.content[:8]
        yield self.content[8:]


@pytest.fixture
def registered_blob(now, tmp_path):
    arm = AzureArmBinding(ResourceScope("tenant", "app", "azure", _ACCOUNT_ID), _SUBSCRIPTION,
                          "sova-fixture", AzureResourceKind.STORAGE_ACCOUNT, "sovaproof", "eastus",
                          now + timedelta(minutes=5), inspect_blob_service=True,
                          private_endpoint_id=_LINK_ID, private_endpoint_address="10.31.42.53")
    certificates(tmp_path, peer_hostname=arm.private_link_host)
    ca_file = tmp_path / "ca.pem"
    ca_file.chmod(0o600)
    bound = AzureBlobReadBinding(arm, "archive", "proof/사진 & 증빙.txt", "2026-12-14T01:02:03.0000000Z",
                                '"0xBEEF"', sha256(_CONTENT).hexdigest(), len(_CONTENT),
                                sha256(ca_file.read_bytes()).hexdigest())
    return bound, ca_file


def collect(registered_blob, now, *, mode=None, authorize=lambda *_: True, listing=None, source=None):
    binding, ca_file = registered_blob
    arm = binding.account
    reads, tokens, at = [], [], [now]

    def credential(scope, value):
        def get(requested):
            assert requested == scope
            tokens.append(scope)
            expires = -1 if mode == "expired" and scope == BLOB_SCOPE else 600
            return SimpleNamespace(token=value * 32, expires_on=int(now.timestamp()) + expires)
        return SimpleNamespace(get_token=get)

    async def read_arm(request):
        reads.append(request.url.path)
        assert request.method == "GET" and request.url.host == "management.azure.com"
        assert request.headers["authorization"] == "Bearer " + "a" * 32
        path = request.url.path
        if path == arm.resource_id:
            exposure_changed = mode == "public-after-read" and "blob" in reads
            payload = {"type": str(arm.kind), "location": "eastus", "properties": {
                "allowSharedKeyAccess": mode == "shared-key", "allowBlobPublicAccess": False, "isHnsEnabled": False,
                "minimumTlsVersion": "TLS1_2", "supportsHttpsTrafficOnly": True,
                "publicNetworkAccess": "Enabled" if exposure_changed else "Disabled",
            }}
        elif path == arm.blob_service_id:
            payload = {"type": "Microsoft.Storage/storageAccounts/blobServices",
                       "properties": {"isVersioningEnabled": mode != "unversioned"}}
        else:
            assert path == _LINK_ID
            payload = {"type": "Microsoft.Network/privateEndpoints", "properties": {
                "provisioningState": "Succeeded", "privateLinkServiceConnections": [{"properties": {
                    "privateLinkServiceId": arm.resource_id, "groupIds": ["dfs" if mode == "wrong-subresource" else "blob"],
                    "privateLinkServiceConnectionState": {"status": "Approved", "actionsRequired": "None"},
                }}], "customDnsConfigs": [{"fqdn": "sovaproof.privatelink.blob.core.windows.net",
                                          "ipAddresses": ["10.0.0.7" if mode == "other-ip" else arm.private_endpoint_address]}],
            }}
        return httpx.Response(200, stream=Chunks(json.dumps(payload | {"id": path}).encode()))

    async def read_blob(request):
        reads.append("blob")
        assert request.method == "GET" and request.url.host == arm.private_endpoint_address
        assert request.headers["authorization"] == "Bearer " + "b" * 32
        assert request.headers["host"] == request.extensions["sni_hostname"] == arm.private_link_host
        if listing is not None:
            return listing(request)
        assert request.url.path == f"/{binding.container}/{binding.blob}"
        assert request.url.params.multi_items() == [("versionid", binding.version_id)]
        assert request.headers["if-match"] == binding.etag
        if mode == "redirect":
            return httpx.Response(307, headers={"location": "https://never-contact.example/"})
        if mode == "denied":
            return httpx.Response(403)
        if mode == "expires-during-read":
            at[0] = arm.valid_until
        data = _CONTENT + b"overflow" if mode == "oversize" else b"z" * len(_CONTENT) if mode == "wrong-bytes" else _CONTENT
        return httpx.Response(200, headers={
            "x-ms-version-id": "other-version" if mode == "wrong-version" else binding.version_id,
            "etag": '"0x1234"' if mode == "wrong-etag" else binding.etag,
            "content-length": str(binding.size), "x-ms-blob-type": "BlockBlob",
        }, stream=Chunks(data))

    def verify():
        selected = binding if listing is None else AzureBlobInventoryBinding(binding.account, binding.container, "proof/", 4, binding.ca_sha256)
        observe = verify_azure_blob if listing is None else inventory_azure_blob
        extra = ()
        if source is not None:
            observe, extra = verify_azure_blob_prefix, source
        return observe(
            "auditor", selected, *extra, ca_file=ca_file, authorize=authorize, clock=lambda: at[0],
            arm_credential=credential(ARM_SCOPE, "a"), blob_credential=credential(BLOB_SCOPE, "b"),
            inventory_transport=httpx.MockTransport(read_arm), blob_transport=httpx.MockTransport(read_blob),
        )
    return verify, reads, tokens


def _version_page(marker, next_marker, length, *, name="proof/object.txt", current=True, version="2026-12-14T01:02:03.0000000Z", size=12):
    return (f'<EnumerationResults ServiceEndpoint="https://sovaproof.blob.core.windows.net/" ContainerName="archive">'
            f'<Prefix>proof/</Prefix><Marker>{marker}</Marker><MaxResults>{length}</MaxResults><Blobs>'
            f'<Blob><Name>{name}</Name><VersionId>{version}</VersionId>'
            f'<IsCurrentVersion>{str(current).lower()}</IsCurrentVersion><Properties><Etag>0xBEEF</Etag>'
            f'<Content-Length>{size}</Content-Length><BlobType>BlockBlob</BlobType></Properties></Blob></Blobs>'
            f'<NextMarker>{next_marker}</NextMarker></EnumerationResults>').encode()


def test_private_blob_inventory_walks_the_same_prefix_and_preserves_old_versions(registered_blob, now):
    pages = []

    def reply(request):
        marker = request.url.params.get("marker", "")
        pages.append(marker)
        params = {"restype": "container", "comp": "list", "include": "versions", "prefix": "proof/",
                  "maxresults": "4" if marker else "5"}
        if marker:
            params["marker"] = "m+=/"
        assert request.url.path == "/archive" and dict(request.url.params) == params
        return httpx.Response(200, stream=Chunks(_version_page("m+=/" if marker else "", "" if marker else "m+=/",
            4 if marker else 5, current=not marker,
            version="2026-12-14T01:02:03.0000000Z" if not marker else "2026-12-13T01:02:03.0000000Z")))

    verify, reads, tokens = collect(registered_blob, now, listing=reply)
    manifest = verify()
    assert pages == ["", "m+=/"] * 2 and reads.count("blob") == 4 and tokens == [ARM_SCOPE, BLOB_SCOPE, ARM_SCOPE]
    assert [row["current"] for row in manifest["versions"]] == [False, True]
    assert manifest["versions"][0]["etag"] == '"0xBEEF"'
    assert manifest["versions_sha256"] == sha256(canonical_json({"versions": manifest["versions"]}).encode()).hexdigest()
    assert manifest["authorizes_execution"] is False


def test_private_blob_inventory_refuses_mutation_between_traversals(registered_blob, now):
    observed = []

    def reply(request):
        marker = request.url.params.get("marker", "")
        observed.append(marker)
        if marker:
            old_version = "2026-12-13T01:02:03.0000000Z"
            return httpx.Response(200, stream=Chunks(_version_page(marker, "", 4, current=False, version=old_version)))
        current_version = "2026-12-14T01:02:03.0000000Z" if len(observed) == 1 else "2026-12-15T01:02:03.0000000Z"
        return httpx.Response(200, stream=Chunks(_version_page("", "next-page", 5, version=current_version)))

    verify, _, _ = collect(registered_blob, now, listing=reply)
    with pytest.raises(ContractError, match="versions changed during inventory collection"):
        verify()
    assert observed == ["", "next-page"] * 2


@pytest.mark.parametrize("scenario", ["foreign-prefix", "foreign-container", "duplicate", "cycle", "dtd", "redirect", "lost-authorization"])
def test_blob_inventory_fails_closed_for_partial_or_unbound_pages(registered_blob, now, scenario):
    pages = []

    def reply(request):
        pages.append(request)
        marker = request.url.params.get("marker", "")
        if not marker:
            return httpx.Response(200, stream=Chunks(_version_page("", "second", 5)))
        if scenario == "redirect":
            return httpx.Response(302, headers={"location": "https://unused.invalid/"})
        body = _version_page("second", "second" if scenario == "cycle" else "", 4,
                             name="other/file" if scenario == "foreign-prefix" else "proof/other.txt" if scenario != "duplicate"
                             else "proof/object.txt")
        if scenario == "foreign-container":
            body = body.replace(b'ContainerName="archive"', b'ContainerName="foreign"')
        if scenario == "dtd":
            body = b'<!DOCTYPE Blob [<!ENTITY test "invalid">]>' + body
        return httpx.Response(200, stream=Chunks(body))

    verify, _, _ = collect(registered_blob, now, listing=reply,
                           authorize=lambda *_: scenario != "lost-authorization" or not pages)
    with pytest.raises(ContractError):
        verify()
    assert len(pages) == (1 if scenario == "lost-authorization" else 2)


@pytest.mark.parametrize("scenario", ["verified", "unmatched", "wrong-content", "changed-during-check", "wrong-pin"])
def test_prefix_bytes_require_matching_source_set_and_repeat_readback(registered_blob, now, scenario):
    content = b"correct bytes"
    version = "2026-12-14T01:02:03.0000000Z"
    scope = {"version": 1, "tenant_id": "tenant", "application_id": "app", "environment_id": "source", "prefix": "proof/",
             "objects": [{"blob": "proof/object.txt", "size": len(content), "content_sha256": sha256(content).hexdigest()}]}
    fingerprint = "a" * 64 if scenario == "wrong-pin" else sha256(canonical_json(scope).encode()).hexdigest()
    requests = []

    def reply(request):
        requests.append(request.url.path)
        if request.url.path == "/archive":
            changed = scenario == "changed-during-check" and len(requests) > 1
            body = _version_page("", "", 5,
                                 name="proof/foreign.txt" if scenario == "unmatched" else "proof/object.txt",
                                 version="2026-12-15T01:02:03.0000000Z" if changed else version, size=len(content))
            return httpx.Response(200, stream=Chunks(body))
        assert request.url.path == "/archive/proof/object.txt"
        assert request.url.params["versionid"] == version and request.headers["if-match"] == '"0xBEEF"'
        data = b"x" * len(content) if scenario == "wrong-content" else content
        return httpx.Response(200, headers={"x-ms-version-id": version, "etag": '"0xBEEF"',
                              "content-length": str(len(content)), "x-ms-blob-type": "BlockBlob"}, stream=Chunks(data))

    verify, reads, _ = collect(registered_blob, now, listing=reply, source=(scope, fingerprint))
    if scenario == "verified":
        proved = verify()
        assert proved["objects_verified"] == 1 and proved["bytes_verified"] == len(content)
        assert proved["source_manifest_sha256"] == fingerprint and proved["authorizes_execution"] is False
        assert "proof/object.txt" not in json.dumps(proved)
    else:
        with pytest.raises(ContractError):
            verify()
    assert len(requests) == {"wrong-pin": 0, "unmatched": 1, "wrong-content": 2}.get(scenario, 3)
    if scenario == "wrong-pin":
        assert reads == []


def test_private_version_evidence_proves_bytes_and_uses_separate_credentials(registered_blob, now):
    verify, reads, tokens = collect(registered_blob, now)
    report = verify()
    binding, _ = registered_blob
    arm_reads = [_ACCOUNT_ID, _LINK_ID, binding.account.blob_service_id]
    assert reads == [*arm_reads, "blob", *arm_reads]
    assert tokens == [ARM_SCOPE, BLOB_SCOPE, ARM_SCOPE]
    assert report["scope"]["resource_id"] == _ACCOUNT_ID
    assert report["content_sha256"] == sha256(_CONTENT).hexdigest() and report["size"] == len(_CONTENT)
    assert not report["authorizes_execution"]
    raw = json.dumps(report)
    for private in (binding.blob, binding.version_id, binding.etag, "a" * 32, "b" * 32, _CONTENT.decode()):
        assert private not in raw


@pytest.mark.parametrize("mode", ["shared-key", "unversioned", "wrong-subresource", "other-ip", "expired"])
def test_blocks_blob_request_on_unknown_protection_or_identity(registered_blob, now, mode):
    verify, reads, tokens = collect(registered_blob, now, mode=mode)
    with pytest.raises(ContractError):
        verify()
    assert "blob" not in reads
    assert tokens == ([ARM_SCOPE, BLOB_SCOPE] if mode == "expired" else [ARM_SCOPE])


@pytest.mark.parametrize("mode", ["wrong-version", "wrong-etag", "oversize", "wrong-bytes", "redirect", "denied",
                                  "expires-during-read"])
def test_rejects_unverified_blob_responses_and_does_not_retry(registered_blob, now, mode):
    verify, reads, _ = collect(registered_blob, now, mode=mode)
    with pytest.raises(ContractError):
        verify()
    assert reads.count("blob") == 1


def test_registration_revocation_disallows_a_read_even_after_arm_succeeds(registered_blob, now):
    verify, reads, tokens = collect(registered_blob, now, authorize=lambda *_: not reads or len(reads) < 3)
    with pytest.raises(ContractError):
        verify()
    assert len(reads) == 3 and tokens == [ARM_SCOPE]


def test_correct_blob_bytes_cannot_establish_parity_when_public_access_opens_during_the_read(registered_blob, now):
    verify, reads, tokens = collect(registered_blob, now, mode="public-after-read")
    with pytest.raises(ContractError, match="Azure Blob account protections changed"):
        verify()
    assert reads.count("blob") == 1 and tokens == [ARM_SCOPE, BLOB_SCOPE, ARM_SCOPE]


def test_cli_requires_exact_registration_digest_and_safe_blob_path(registered_blob, tmp_path, monkeypatch, capsys):
    bound, ca = registered_blob
    data = {"version": 1, "arm": {"version": 1, "scope": {
        "tenant_id": "tenant", "application_id": "app", "environment_id": "azure", "resource_id": _ACCOUNT_ID,
    }, "subscription": _SUBSCRIPTION, "resource_group": "sova-fixture", "name": "sovaproof", "region": "eastus",
        "kind": str(bound.account.kind), "valid_until": bound.account.valid_until.isoformat(), "inspect_blob_service": True,
        "private_endpoint_id": _LINK_ID, "private_endpoint_address": "10.31.42.53"},
        **{field: getattr(bound, field) for field in (
            "container", "blob", "version_id", "etag", "content_sha256", "size", "ca_sha256",
        )}}
    registry = tmp_path / "registration.json"
    registry.write_text(json.dumps(data))
    registry.chmod(0o600)
    token = str(tmp_path / "token")
    args = ["observe-azure-blob", "--registration", str(registry), "--ca-file", str(ca),
            "--arm-token-file", token + "-arm", "--blob-token-file", token + "-blob", "--registration-sha256"]

    def observed(actor, scope, *, authorize, **_):
        assert scope == bound and authorize(actor, scope) is True
        return {"authorizes_execution": False}

    monkeypatch.setattr("sova.interfaces.azure_blob_verification.verify_azure_blob", observed)
    assert main(args + [sha256(canonical_json(data).encode()).hexdigest()]) == 0
    assert json.loads(capsys.readouterr().out) == {"authorizes_execution": False}
    assert main(args + ["b" * 64]) == 2
    with pytest.raises(ContractError):
        replace(bound, blob="proof/../other")

    inventory = {"version": 1, "arm": data["arm"], "container": bound.container, "prefix": "proof/",
                 "ca_sha256": bound.ca_sha256, "max_versions": 10}
    registry.write_text(json.dumps(inventory))
    output = tmp_path / "manifest.json"
    cli = ["inventory-azure-blob-versions", *args[1:-1], "--output", str(output), "--registration-sha256"]
    pin = sha256(canonical_json(inventory).encode()).hexdigest()

    def enumeration_failed(*_args, **_kwargs):
        raise ContractError("The second page is unavailable")

    monkeypatch.setattr("sova.interfaces.azure_blob_inventory.inventory_azure_blob", enumeration_failed)
    assert main(cli + [pin]) == 2 and not output.exists()
    capsys.readouterr()

    def listed(actor, scope, *, authorize, **_):
        assert scope.prefix == "proof/" and authorize(actor, scope) is True
        return {"versions": [{"blob": bound.blob, "current": True}]}

    monkeypatch.setattr("sova.interfaces.azure_blob_inventory.inventory_azure_blob", listed)
    assert main(cli + [pin]) == 0
    public = json.loads(capsys.readouterr().out)
    assert set(public) == {"manifest_sha256", "version_count", "current_versions", "authorizes_execution"}
    assert public["manifest_sha256"] == sha256(output.read_bytes()).hexdigest() and output.stat().st_mode & 0o777 == 0o600
    assert main(cli + [pin]) == 2 and public["manifest_sha256"] == sha256(output.read_bytes()).hexdigest()


def test_operator_captures_only_the_pinned_onprem_files_for_comparison(tmp_path, capsys):
    inputs = tmp_path / "staged"
    inputs.mkdir(mode=0o700)
    origin = (inputs / "payload.dat").resolve()
    origin.write_bytes(b"same object")
    origin.chmod(0o600)
    config = {"version": 1, "tenant_id": "tenant", "application_id": "app", "environment_id": "local-vm", "prefix": "proof/",
              "files": [{"blob": "proof/a.txt", "file": str(origin), "size": len(b"same object")}]}
    registration = tmp_path / "source.json"
    registration.write_text(json.dumps(config))
    registration.chmod(0o600)
    output = tmp_path / "origin-manifest.json"
    pin = sha256(canonical_json(config).encode()).hexdigest()
    args = ["capture-azure-comparison-source", "--registration", str(registration), "--registration-sha256", pin]
    assert main(args + ["--output", str(output)]) == 0
    receipt, source = json.loads(capsys.readouterr().out), json.loads(output.read_text())
    assert receipt["source_manifest_sha256"] == sha256(output.read_bytes()).hexdigest()
    assert output.stat().st_mode & 0o777 == 0o600
    assert source["objects"] == [{"blob": "proof/a.txt", "size": origin.stat().st_size,
                                  "content_sha256": sha256(b"same object").hexdigest()}]
    assert str(origin) not in output.read_text()
    origin.write_bytes(b"same object plus more")
    denied = tmp_path / "must-not-publish.json"
    assert main(args + ["--output", str(denied)]) == 2 and not denied.exists()
