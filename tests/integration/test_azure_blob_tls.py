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

    class BlobPeer(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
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
            with pytest.raises(httpx.ConnectError):
                verify(binding, other_ca)
            other_account = replace(account, name="otherproof", scope=replace(account.scope, resource_id=prefix +
                                    "/Microsoft.Storage/storageAccounts/otherproof"))
            with pytest.raises(httpx.ConnectError):
                verify(replace(binding, account=other_account), ca)
        finally:
            server.shutdown()
            thread.join(5)
    assert requests == [(host, "Bearer " + "b" * 32, binding.etag, "/archive/files/example.txt",
                         {"versionid": [binding.version_id]})]
