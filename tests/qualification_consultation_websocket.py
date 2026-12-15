"""Run the consultation browser through a TLS edge and two real app listeners."""

from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.parse import urlsplit

from examples.consultation.service import create_app
from examples.consultation.telemetry import WorkloadTelemetry
from qualification_orders import serve
from qualification_postgres import certificates
from qualification_runtime import private_file
from qualification_workspace_edge import WorkspaceEdge


class ConsultationBrowser:
    def __init__(self, process, directory, edge):
        self.process, self.directory, self.edge = process, directory, edge

    def wait(self, marker):
        deadline = monotonic() + 25
        while monotonic() < deadline:
            if (self.directory / marker).is_file():
                return
            if self.process.poll() is not None:
                break
            sleep(.05)
        raise AssertionError(f"Real consultation browser did not confirm {marker}")

    def switch(self, side):
        self.edge.route.set(side)
        assert self.edge.route.get() == side

    def result(self):
        assert self.process.wait(timeout=15) == 0
        return json.loads((self.directory / "browser.json").read_text())


@contextmanager
def consultation_browser(stores, objects, invite, directory, *, attachments=None):
    node, executable, tools, haproxy = (os.environ[name] for name in (
        "SOVA_TEST_CONSULTATION_BROWSER_NODE", "SOVA_TEST_CONSULTATION_BROWSER_EXECUTABLE",
        "SOVA_TEST_CONSULTATION_BROWSER_TOOLS", "SOVA_TEST_WORKSPACE_HAPROXY",
    ))
    driver = Path(__file__).with_suffix(".mjs")
    with TemporaryDirectory(prefix="sova-chat-wss-", dir="/private/tmp") as temp, ExitStack() as stack:
        root = Path(temp)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        origin = f"https://localhost:{port}"
        servers = {}
        for side, store in stores.items():
            tls = root / side
            tls.mkdir(mode=0o700)
            certificates(tls)
            app = create_app(store, origin=origin, objects=objects[side], telemetry=WorkloadTelemetry(
                application_id="consultation", environment=side, deployment_revision="a" * 64,
            ))

            def side_readback(name):
                async def readback(request, call_next):
                    response = await call_next(request)
                    if request.url.path == "/health":
                        response.headers["x-sova-side"] = name
                    return response
                return readback

            app.middleware("http")(side_readback(side))
            endpoint = stack.enter_context(serve(
                app, certificate=tls / "server/server.pem", key=tls / "server/server-key.pem", lifespan=True,
            ))
            servers[side] = f"server {side} {urlsplit(endpoint).netloc} ssl verify required ca-file {tls / 'ca.pem'} verifyhost localhost sni str(localhost)"
        edge_tls = root / "edge"
        edge_tls.mkdir(mode=0o700)
        certificates(edge_tls)
        leaf = edge_tls / "server/server.pem"
        bundle = private_file(edge_tls / "proxy.pem", leaf.read_text() + (edge_tls / "server/server-key.pem").read_text())
        route_map = private_file(root / "active.map", "active source_app\n")
        admin = root / "edge.sock"
        config = private_file(root / "haproxy.cfg", f"""global
    log stdout format raw local0
    stats socket {admin} mode 0600 level admin
    ssl-default-bind-options ssl-min-ver TLSv1.2
defaults
    mode http
    log global
    log-format "frontend=%ft backend=%b status=%ST termination=%tsc total_ms=%Ta"
    timeout connect 3s
    timeout client 15s
    timeout server 15s
    timeout tunnel 35s
frontend stable_entry
    bind 127.0.0.1:{port} ssl crt {bundle}
    use_backend %[str(active),map({route_map},unavailable)]
backend source_app
    {servers["source"]}
backend target_app
    {servers["target"]}
backend unavailable
    http-request return status 503
""")
        ca = edge_tls / "ca.pem"
        registration = {"kind": "haproxy_map", "map_file": str(route_map), "runtime_map": str(route_map),
                        "socket_path": str(admin), "sides": {"source": "source_app", "target": "target_app"},
                        "probe": {"url": origin + "/health", "header": "x-sova-side", "ca_file": str(ca),
                                  "values": {"source": "source", "target": "target"}}}
        edge_log = stack.enter_context((directory / "consultation-haproxy.log").open("xb"))
        edge = WorkspaceEdge(haproxy, config, edge_log, registration, origin, ca, directory / "unused-edge-failures")
        stack.callback(edge.stop)
        edge.start("source")
        with (directory / "consultation-browser.log").open("xb") as log:
            process = subprocess.Popen([node, str(driver)], stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                                       text=True)
            try:
                assert process.stdin is not None
                with process.stdin as pipe:
                    json.dump({"tools": tools, "executable": executable, "certificate": str(leaf),
                               "origin": origin, "invite": invite, "directory": str(directory),
                               "attachments": attachments}, pipe)
                yield ConsultationBrowser(process, directory, edge)
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
