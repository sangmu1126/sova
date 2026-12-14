"""Controlled connection loss for one owned S3 witness bucket."""

from contextlib import closing, contextmanager
from http.client import HTTPConnection, HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import socket
import ssl
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from qualification_postgres import certificates


@contextmanager
def interrupted_witness_put(endpoint, bucket, directory, *, forward, upstream_ca=None, drop_confirmation=False):
    gateway = urlsplit(endpoint)
    if (gateway.scheme not in {"http", "https"}
            or gateway.hostname not in {"127.0.0.1", "::1", "localhost"}
            or not gateway.port or (gateway.scheme == "https" and upstream_ca is None)):
        raise ValueError("The witness fault test requires loopback object storage")
    certificates(directory)
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(directory / "server/server.pem", directory / "server/server-key.pem")
    requests, replies, dropped_reads = [], [], []

    class DropReply(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 5

        def log_message(self, *_):
            pass

        def drop_connection(self):
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)

        def headers_for_upstream(self):
            # Preserve the Host that the SDK used to sign the request.
            return {key: value for key, value in self.headers.items()
                    if key.lower() not in {"connection", "expect"}}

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
                with closing(connect_upstream()) as upstream:
                    upstream.request("PUT", self.path, body=body, headers=self.headers_for_upstream())
                    with upstream.getresponse() as response:
                        response.read(1024)
                        replies.append((response.status, response.getheader("x-amz-version-id")))
            self.drop_connection()

        def do_GET(self):
            requested = urlsplit(self.path)
            query = parse_qs(requested.query, keep_blank_values=True, max_num_fields=4)
            encoding = query.pop("encoding-type", [])
            bucket_query = (
                requested.path in {f"/{bucket}", f"/{bucket}/"}
                and set(query) in ({"object-lock"}, {"versioning"}, {"versions", "prefix"})
            )
            version_query = (
                requested.path.startswith(f"/{bucket}/authority-witness/")
                and set(query) == {"versionId"}
            )
            if (not drop_confirmation or requested.scheme or requested.netloc or requested.fragment
                    or encoding not in ([], ["url"])
                    or not (bucket_query or version_query)):
                self.send_error(400)
                return
            if replies and "versions" in query:
                dropped_reads.append(self.command)
                self.drop_connection()
                return
            with closing(connect_upstream()) as upstream:
                upstream.request("GET", self.path, headers=self.headers_for_upstream())
                with upstream.getresponse() as response:
                    body = response.read(262145)
                    if len(body) > 262144:
                        self.send_error(502)
                        return
                    self.send_response_only(response.status)
                    for key, value in response.getheaders():
                        if key.lower() not in {"connection", "transfer-encoding", "content-length"}:
                            self.send_header(key, value)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(body)
                    self.close_connection = True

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
            yield f"https://127.0.0.1:{server.server_port}", directory / "ca.pem", requests, replies, dropped_reads
        finally:
            server.shutdown()
            serving.join(timeout=6)
            assert not serving.is_alive()
