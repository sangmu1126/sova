"""Disposable TCP serving and observations for the shared order canary.

Application behavior lives in sova.qualification.order_app and is reused by
both this local fixture and the physical AWS/Linux VM qualification image.
"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time

import httpx
import uvicorn

from sova.qualification.order_app import application as application, receipt as receipt
from sova.qualification.postgres_orders import observe_orders


@contextmanager
def serve(app, *, certificate=None, key=None, lifespan=False):
    """A real TCP listener on an OS-assigned loopback port, not TestClient."""
    if (certificate is None) != (key is None):
        raise ValueError("Both TLS certificate and key are required")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    server = uvicorn.Server(uvicorn.Config(app, log_level="critical", access_log=False, lifespan="on" if lifespan else "off",
        ssl_certfile=str(certificate) if certificate else None, ssl_keyfile=str(key) if key else None,
        proxy_headers=False, timeout_graceful_shutdown=5))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            if not thread.is_alive() or time.monotonic() >= deadline:
                raise RuntimeError("Loopback qualification server did not start")
            time.sleep(0.01)
        scheme = "https" if certificate else "http"
        yield f"{scheme}://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()
        if thread.is_alive():
            raise RuntimeError("Loopback qualification server did not stop")


@contextmanager
def serve_intake_gateway(directory, *, origin, ca, certificate, key, tls, service_token, client_token,
                         tenant, run, customer, intake, keepalive_seconds=5):
    """Exercise the installed gateway CLI as a distinct TLS process."""
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        listen = port.getsockname()[1]
    entry = f"https://127.0.0.1:{listen}"

    def write(name, value):
        path = Path(directory) / name
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            file.write(value)
        return str(path)

    upstream_file = write("gateway-upstream.token", service_token)
    client_file = write("gateway-client.token", client_token)
    configuration = write("gateway.json", json.dumps({
        "origin": origin, "ca_file": str(ca), "token_file": upstream_file, "client_token_file": client_file,
        "tenant": tenant, "run": run, "client_customer": customer, "intake": intake,
    }))
    log_file = write("gateway.log", "")
    command = [
        sys.executable, "-m", "sova.qualification.order_gateway", "--config", configuration,
        "--listen", str(listen), "--cert", str(certificate), "--key", str(key),
        "--keepalive-seconds", str(keepalive_seconds),
    ]
    with open(log_file, "a") as log:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 15
            with httpx.Client(verify=tls, timeout=1, trust_env=False, follow_redirects=False) as client:
                while process.poll() is None and time.monotonic() < deadline:
                    try:
                        response = client.get(entry + "/readyz")
                        if response.status_code == 200 and response.json() == {"status": "ready"}:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(.05)
                else:
                    raise RuntimeError("Run-owned intake gateway did not become ready")
            yield entry, process
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                code = process.wait(timeout=25)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
                raise RuntimeError("Intake gateway did not shut down normally") from None
            if code not in (0, -signal.SIGTERM):
                raise RuntimeError("Intake gateway exited unexpectedly")


def observe(business, database, journal):
    return observe_orders(journal, lambda: business["connect"](database))
