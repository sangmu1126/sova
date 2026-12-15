"""Run the Azure Blob byte verifier against a real pinned HTTPS test peer."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ssl
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from qualification_postgres import certificates
from sova.adapters.azure_arm_inventory import AzureArmBinding, AzureResourceKind
from sova.adapters.azure_blob_inventory import AzureBlobInventoryBinding, _list_blob_versions
from sova.adapters.azure_blob_verification import AzureBlobReadBinding, _read_version
from sova.adapters.private_https import registered_tls
from sova.domain.contracts import ResourceScope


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

    class BlobPeer(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            if url.path == "/archive" and query.get("comp") == ["list"]:
                inventory_queries.append((self.headers["host"], self.headers["authorization"], query))
                marker = query.get("marker", [""])[0]
                row = (f'<Blob><Name>{binding.blob}</Name><VersionId>{binding.version_id}</VersionId>'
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
                         {"versionid": [binding.version_id]})]
    assert [(query["prefix"], query.get("marker")) for _, _, query in inventory_queries] == [(["files/"], None), (["files/"], ["m-1"])]
    assert all(name == host and token == "Bearer " + "b" * 32 for name, token, _ in inventory_queries)
