"""Run a registered TLS HAProxy route with two fixed-database canaries."""

from contextlib import ExitStack, contextmanager
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse

from qualification_orders import application, serve
from qualification_postgres import certificates
from qualification_runtime import private_file

from sova.qualification.order_runtime import FixedDatabase
from sova.service.route_stores import route_from


class WorkspaceEdge:
    def __init__(self, binary, config, logfile, registration, origin, ca):
        self.binary, self.config, self.logfile = binary, config, logfile
        self.registration, self.origin, self.ca = registration, origin, ca
        self.route = route_from(registration)
        self.process = None

    def start(self, expected):
        self.process = subprocess.Popen(
            [self.binary, "-db", "-f", str(self.config)],
            stdin=subprocess.DEVNULL, stdout=self.logfile, stderr=subprocess.STDOUT,
        )
        deadline = monotonic() + 10
        while monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError("Owned HAProxy did not start")
            if self.route.get() == expected:
                return
            sleep(.05)
        raise RuntimeError("Owned HAProxy did not read back its registered route")

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
                raise RuntimeError("Owned HAProxy did not stop normally") from None

    def restart(self, expected):
        self.stop()
        self.start(expected)


def order_backend(handoff, database, side, scope, token):
    app = application(handoff.business, FixedDatabase(database), scope, token)

    @app.middleware("http")
    async def fixed_side(request: Request, call_next):
        if request.method == "GET" and request.url.path == "/healthz":
            response = JSONResponse({"status": "ok"})
        else:
            response = await call_next(request)
        response.headers["x-sova-side"] = side
        return response

    return app


@contextmanager
def workspace_edge(handoff, scope, token, binary):
    with TemporaryDirectory(prefix="sova-ui-edge-", dir="/private/tmp") as dirname, ExitStack() as stack:
        root = Path(dirname)
        names = handoff.business["names"]
        endpoints = {}
        cloud = handoff.business.get("workspace_aws_source")
        for side, database in (("source", names["src"]), ("target", names["tgt"])):
            if cloud and side == "source":
                endpoints[side] = (f"127.0.0.1:{cloud['app_port']}", cloud["app_ca"], cloud["app_name"])
                continue
            tls = root / side
            tls.mkdir(mode=0o700)
            certificates(tls)
            origin = stack.enter_context(serve(
                order_backend(handoff, database, side, scope, token),
                certificate=tls / "server/server.pem", key=tls / "server/server-key.pem",
            ))
            endpoints[side] = (urlsplit(origin).netloc, tls / "ca.pem", "localhost")
        tls = root / "edge"
        tls.mkdir(mode=0o700)
        certificates(tls)
        bundle = private_file(
            tls / "edge.pem", (tls / "server/server.pem").read_text() + (tls / "server/server-key.pem").read_text(),
        )
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        route_map = private_file(root / "active.map", "active source_app\n")
        sock_path = root / "edge.sock"
        origin = f"https://localhost:{port}"
        config = private_file(root / "haproxy.cfg", f"""
global
    maxconn 64
    stats socket {sock_path} mode 0600 level admin
    ssl-default-bind-options ssl-min-ver TLSv1.2
defaults
    mode http
    timeout connect 3s
    timeout client 10s
    timeout server 10s
    retries 0
frontend stable_entry
    bind 127.0.0.1:{port} ssl crt {bundle}
    use_backend %[str(active),map({route_map},unavailable)]
backend source_app
    server source {endpoints['source'][0]} ssl verify required ca-file {endpoints['source'][1]} verifyhost {endpoints['source'][2]} sni str({endpoints['source'][2]})
backend target_app
    server target {endpoints['target'][0]} ssl verify required ca-file {endpoints['target'][1]} verifyhost {endpoints['target'][2]} sni str({endpoints['target'][2]})
backend unavailable
    http-request return status 503
""".lstrip())
        ca = tls / "ca.pem"
        registration = {"kind": "haproxy_map", "map_file": str(route_map), "runtime_map": str(route_map),
            "socket_path": str(sock_path), "sides": {names["src"]: "source_app", names["tgt"]: "target_app"},
            "probe": {"url": origin + "/healthz", "header": "x-sova-side", "ca_file": str(ca),
                      "values": {names["src"]: "source", names["tgt"]: "target"}}}
        logfile = stack.enter_context((handoff.directory / "haproxy.log").open("xb"))
        edge = WorkspaceEdge(binary, config, logfile, registration, origin, ca)
        stack.callback(edge.stop)
        edge.start(names["src"])
        yield edge
