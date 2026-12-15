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


def collect(registered_blob, now, *, mode=None, authorize=lambda *_: True):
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
            payload = {"type": str(arm.kind), "location": "eastus", "properties": {
                "allowSharedKeyAccess": mode == "shared-key", "allowBlobPublicAccess": False, "isHnsEnabled": False,
                "minimumTlsVersion": "TLS1_2", "supportsHttpsTrafficOnly": True, "publicNetworkAccess": "Disabled",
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
        return verify_azure_blob(
            "auditor", binding, ca_file=ca_file, authorize=authorize, clock=lambda: at[0],
            arm_credential=credential(ARM_SCOPE, "a"), blob_credential=credential(BLOB_SCOPE, "b"),
            inventory_transport=httpx.MockTransport(read_arm), blob_transport=httpx.MockTransport(read_blob),
        )
    return verify, reads, tokens


def test_private_version_evidence_proves_bytes_and_uses_separate_credentials(registered_blob, now):
    verify, reads, tokens = collect(registered_blob, now)
    report = verify()
    binding, _ = registered_blob
    assert reads == [_ACCOUNT_ID, _LINK_ID, binding.account.blob_service_id, "blob"]
    assert tokens == [ARM_SCOPE, BLOB_SCOPE]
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
