"""Run the Azure Blob byte verifier against a real pinned HTTPS test peer."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import ssl
from threading import Thread
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from qualification_postgres import certificates
from sova.adapters.azure_arm_inventory import ARM_SCOPE, BLOB_SCOPE, AzureArmBinding, AzureResourceKind
from sova.adapters.azure_blob_inventory import AzureBlobInventoryBinding, _list_blob_versions, inventory_azure_blob
from sova.adapters.azure_blob_prefix_verification import verify_azure_blob_prefix
from sova.adapters.azure_blob_verification import AzureBlobReadBinding, _read_version
from sova.adapters.private_https import registered_tls
from sova.domain.contracts import ContractError, ResourceScope, canonical_json


class JsonStream(httpx.AsyncByteStream):
    def __init__(self, value):
        self.raw = json.dumps(value).encode()

    async def __aiter__(self):
        yield self.raw


def test_reads_the_pinned_version_over_tls_and_rejects_other_tls_peers(tmp_path, now):
    subscription = "e7b524b1-a8e8-43c2-996b-f8f8c44728f5"
    prefix = f"/subscriptions/{subscription}/resourceGroups/sova-fixture/providers"
    content = b"synthetic \x00 attachment"
    host = "sovaproof.blob.core.windows.net"
    account = AzureArmBinding(
        ResourceScope("tenant", "app", "azure", prefix + "/Microsoft.Storage/storageAccounts/sovaproof"),
        subscription, "sova-fixture", AzureResourceKind.STORAGE_ACCOUNT, "sovaproof", "eastus",
        now + timedelta(minutes=5), inspect_blob_service=True,
        private_endpoint_id=prefix + "/Microsoft.Network/privateEndpoints/attachment-test",
        private_endpoint_address="10.11.12.13",
    )
    certificates(tmp_path, peer_hostname=host)
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    certificates(unrelated, peer_hostname=host)
    ca = tmp_path / "ca.pem"
    ca.chmod(0o600)
    other_ca = unrelated / "ca.pem"
    other_ca.chmod(0o600)
    binding = AzureBlobReadBinding(account, "archive", "files/example.txt", "2026-12-14T01:02:03.0000000Z",
                                   '"0xBEEF"', sha256(content).hexdigest(), len(content), sha256(ca.read_bytes()).hexdigest())
    requests = []
    versioned = AzureBlobInventoryBinding(account, "archive", "files/", 4, binding.ca_sha256)
    inventory_queries = []
    drift_since = None

    class BlobPeer(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            if url.path == "/archive" and query.get("comp") == ["list"]:
                inventory_queries.append((self.headers["host"], self.headers["authorization"], query))
                marker = query.get("marker", [""])[0]
                changed = drift_since is not None and len(inventory_queries) > drift_since + 2
                version = "2026-12-15T01:02:03.0000000Z" if changed else binding.version_id
                row = (f'<Blob><Name>{binding.blob}</Name><VersionId>{version}</VersionId>'
                       f'<IsCurrentVersion>true</IsCurrentVersion><Properties><Content-Length>{binding.size}</Content-Length>'
                       '<Etag>0xBEEF</Etag><BlobType>BlockBlob</BlobType></Properties></Blob>')
                page = (f'<EnumerationResults ServiceEndpoint="https://{host}/" ContainerName="archive">'
                        f'<Prefix>files/</Prefix><Marker>{marker}</Marker><MaxResults>{query["maxresults"][0]}</MaxResults>'
                        f'<Blobs>{row if not marker else ""}</Blobs><NextMarker>{"m-1" if not marker else ""}</NextMarker>'
                        '</EnumerationResults>').encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)
                return
            requests.append((self.headers["host"], self.headers["authorization"], self.headers["if-match"],
                             url.path, parse_qs(url.query)))
            self.send_response(200)
            self.send_header("x-ms-version-id", binding.version_id)
            self.send_header("etag", binding.etag)
            self.send_header("content-length", str(binding.size))
            self.send_header("x-ms-blob-type", "BlockBlob")
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), BlobPeer) as server:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(tmp_path / "server/server.pem", tmp_path / "server/server-key.pem")
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()

        class LoopbackTransport(httpx.AsyncHTTPTransport):
            async def handle_async_request(self, request):
                assert request.url.host == account.private_endpoint_address and request.url.scheme == "https"
                request.url = request.url.copy_with(host="127.0.0.1", port=server.server_port)
                return await super().handle_async_request(request)

        def verify(bound, trust):
            client_tls = registered_tls(trust, sha256(trust.read_bytes()).hexdigest())
            asyncio.run(_read_version(bound, "b" * 32, client_tls, now, 4, LoopbackTransport(verify=client_tls)))

        try:
            verify(binding, ca)
            client_tls = registered_tls(ca, binding.ca_sha256)
            result = asyncio.run(_list_blob_versions(versioned, "b" * 32, client_tls, 4,
                                                       LoopbackTransport(verify=client_tls), lambda: now))
            assert result == [{"blob": binding.blob, "version_id": binding.version_id, "etag": binding.etag,
                               "size": binding.size, "current": True}]
            paths = []

            def read_management(request):
                resource_id = request.url.path
                paths.append(resource_id)
                assert request.url.host == "management.azure.com" and request.headers["authorization"] == "Bearer " + "a" * 32
                if resource_id == account.resource_id:
                    payload = {"type": str(account.kind), "location": "eastus", "properties": {
                        "allowSharedKeyAccess": False, "allowBlobPublicAccess": False, "isHnsEnabled": False,
                        "minimumTlsVersion": "TLS1_2", "supportsHttpsTrafficOnly": True, "publicNetworkAccess": "Disabled",
                    }}
                elif resource_id == account.blob_service_id:
                    payload = {"type": "Microsoft.Storage/storageAccounts/blobServices", "properties": {"isVersioningEnabled": True}}
                else:
                    assert resource_id == account.private_endpoint_id
                    payload = {"type": "Microsoft.Network/privateEndpoints", "properties": {
                        "provisioningState": "Succeeded", "privateLinkServiceConnections": [{"properties": {
                            "privateLinkServiceId": account.resource_id, "groupIds": ["blob"],
                            "privateLinkServiceConnectionState": {"status": "Approved", "actionsRequired": "None"},
                        }}], "customDnsConfigs": [{"fqdn": "sovaproof.privatelink.blob.core.windows.net",
                                                  "ipAddresses": [account.private_endpoint_address]}],
                    }}
                return httpx.Response(200, stream=JsonStream(payload | {"id": resource_id}))

            def token(required, value):
                def issue(scope):
                    assert scope == required
                    return SimpleNamespace(token=value * 32, expires_on=int((now + timedelta(minutes=1)).timestamp()))

                return SimpleNamespace(get_token=issue)

            manifest = {"version": 1, "tenant_id": "tenant", "application_id": "app", "environment_id": "onprem", "prefix": "files/",
                        "objects": [{"blob": binding.blob, "size": binding.size, "content_sha256": binding.content_sha256}]}
            options = dict(arm_credential=token(ARM_SCOPE, "a"), blob_credential=token(BLOB_SCOPE, "b"), ca_file=ca,
                authorize=lambda actor, registered: actor == "auditor" and registered == versioned,
                clock=lambda: now, inventory_transport=httpx.MockTransport(read_management),
                blob_transport=LoopbackTransport(verify=client_tls))
            paired = verify_azure_blob_prefix("auditor", versioned, manifest, sha256(canonical_json(manifest).encode()).hexdigest(),
                                              **options)
            assert (paired["objects_verified"], paired["bytes_verified"], paired["authorizes_execution"]) == (1, len(content), False)
            assert set(paths) == {account.resource_id, account.blob_service_id, account.private_endpoint_id}
            inventory = inventory_azure_blob("auditor", versioned, **options)
            assert inventory["versions"] == result
            drift_since = len(inventory_queries)
            with pytest.raises(ContractError, match="versions changed during inventory collection"):
                inventory_azure_blob("auditor", versioned, **options)
            with pytest.raises(httpx.ConnectError):
                verify(binding, other_ca)
            bad_tls = registered_tls(other_ca, sha256(other_ca.read_bytes()).hexdigest())
            with pytest.raises(httpx.ConnectError):
                asyncio.run(_list_blob_versions(versioned, "b" * 32, bad_tls, 4, LoopbackTransport(verify=bad_tls), lambda: now))
            other_account = replace(account, name="otherproof", scope=replace(account.scope, resource_id=prefix +
                                    "/Microsoft.Storage/storageAccounts/otherproof"))
            with pytest.raises(httpx.ConnectError):
                verify(replace(binding, account=other_account), ca)
        finally:
            server.shutdown()
            thread.join(5)
    assert requests == [(host, "Bearer " + "b" * 32, binding.etag, "/archive/files/example.txt",
                         {"versionid": [binding.version_id]})] * 2
    assert [(query["prefix"], query.get("marker")) for _, _, query in inventory_queries] == [(["files/"], None), (["files/"], ["m-1"])] * 7
    assert all(name == host and token == "Bearer " + "b" * 32 for name, token, _ in inventory_queries)
