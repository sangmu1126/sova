"""Controlled connection loss for one owned S3 witness bucket."""

from contextlib import closing, contextmanager
from http.client import HTTPConnection, HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import socket
import ssl
from threading import Thread
from urllib.parse import urlsplit

from qualification_postgres import certificates


@contextmanager
def interrupted_witness_put(endpoint, bucket, directory, *, forward, upstream_ca=None):
    gateway = urlsplit(endpoint)
    if (gateway.scheme not in {"http", "https"}
            or gateway.hostname not in {"127.0.0.1", "::1", "localhost"}
            or not gateway.port or (gateway.scheme == "https" and upstream_ca is None)):
        raise ValueError("The witness fault test requires loopback object storage")
    certificates(directory)
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(directory / "server/server.pem", directory / "server/server-key.pem")
    requests, replies = [], []

    class DropReply(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 5

        def log_message(self, *_):
            pass

        def do_PUT(self):
            requested = urlsplit(self.path)
            lengths = self.headers.get_all("Content-Length", [])
            if (not requested.path.startswith(f"/{bucket}/authority-witness/")
                    or requested.scheme or requested.netloc or requested.query
                    or requested.fragment or self.headers.get("Transfer-Encoding")
                    or len(lengths) != 1 or not 1 <= len(lengths[0]) <= 6 or not lengths[0].isdecimal()
                    or not 1 <= int(lengths[0]) <= 262144):
                self.send_error(400)
                return
            body = self.rfile.read(int(lengths[0]))
            if len(body) != int(lengths[0]):
                self.send_error(400)
                return
            requests.append(self.command)
            if forward:
                headers = {key: value for key, value in self.headers.items()
                           if key.lower() not in {"connection", "expect"}}
                # Preserve the signed Host and request path. The upstream CA
                # is the same explicitly registered CA as the direct reader's.
                with closing(connect_upstream()) as upstream:
                    upstream.request("PUT", self.path, body=body, headers=headers)
                    with upstream.getresponse() as response:
                        response.read(1024)
                        replies.append((response.status, response.getheader("x-amz-version-id")))
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)

    def connect_upstream():
        if gateway.scheme == "https":
            return HTTPSConnection(gateway.hostname, gateway.port, timeout=5, context=upstream_tls)
        return HTTPConnection(gateway.hostname, gateway.port, timeout=5)

    upstream_tls = None
    if gateway.scheme == "https":
        upstream_tls = ssl.create_default_context(cafile=upstream_ca)
    with HTTPServer(("127.0.0.1", 0), DropReply) as server:
        server.socket = server_tls.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
        serving = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        serving.start()
        try:
            yield f"https://127.0.0.1:{server.server_port}", directory / "ca.pem", requests, replies
        finally:
            server.shutdown()
            serving.join(timeout=6)
            assert not serving.is_alive()
