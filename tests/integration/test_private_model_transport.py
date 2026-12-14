"""Check the registered model connection against a real isolated TLS listener."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import ssl
from threading import Thread
from types import SimpleNamespace

import pytest

from qualification_postgres import certificates
from sova.adapters.ai_text_routes import LlamaCppTextRoute
from sova.domain.contracts import ContractError


def test_private_address_and_tls_name_match_and_plain_request_never_reaches_wrong_server(tmp_path, monkeypatch):
    hostname = "registered-model.invalid"
    token = "synthetic-local-authorization-not-a-real-secret"
    pki, other = tmp_path / "trusted", tmp_path / "untrusted"
    for directory in (pki, other):
        directory.mkdir()
        certificates(directory, peer_hostname=hostname)
        (directory / "ca.pem").chmod(0o600)
    credential = tmp_path / "token"
    credential.write_text(token)
    credential.chmod(0o600)
    names, requests = [], []
    now = datetime.now(UTC)
    observed_at = [now]
    response = json.dumps({"model": "registered-model", "choices": [{"finish_reason": "stop",
                          "message": {"role": "assistant", "content": "ok"}}],
                          "usage": {"completion_tokens": 1}}).encode()

    class Responder(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append((self.headers.get("Host"), self.path, self.headers.get("Authorization") == "Bearer " + token,
                             json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            if requests[-1][-1]["messages"][0]["content"] == "finished after policy expiry":
                observed_at[0] = now + timedelta(seconds=5)
            self.send_response(200)
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, *_):
            pass

    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(pki / "server/server.pem", pki / "server/server-key.pem")
    tls.set_servername_callback(lambda _socket, name, _context: names.append(name))
    endpoint = SimpleNamespace(provider="llama-cpp", observed_at=now, valid_until=now + timedelta(minutes=1))
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    with ThreadingHTTPServer(("127.0.0.1", 0), Responder) as listener:
        listener.socket = tls.wrap_socket(listener.socket, server_side=True)
        port = listener.server_address[1]
        worker = Thread(target=listener.serve_forever, daemon=True)
        worker.start()
        try:
            ca = pki / "ca.pem"
            route = LlamaCppTextRoute(f"https://{hostname}:{port}", "registered-model", str(ca),
                                      sha256(ca.read_bytes()).hexdigest(), str(credential), 8, "127.0.0.1")
            assert route.invoke(endpoint, "synthetic question", clock=lambda: now) == "ok"
            untrusted = other / "ca.pem"
            for invalid in (replace(route, origin=f"https://other-model.invalid:{port}"),
                            replace(route, ca_file=str(untrusted), ca_sha256=sha256(untrusted.read_bytes()).hexdigest())):
                with pytest.raises(ContractError, match="response unverified"):
                    invalid.invoke(endpoint, "must not reach the model", clock=lambda: now)
            assert names == [hostname, "other-model.invalid", hostname]
            assert len(requests) == 1
            host, path, authorized, body = requests[0]
            assert (host, path, authorized) == (f"{hostname}:{port}", "/v1/chat/completions", True)
            assert body["messages"] == [{"role": "user", "content": "synthetic question"}]
            with pytest.raises(ContractError, match="response window"):
                route.invoke(endpoint, "finished after policy expiry", clock=lambda: observed_at[0],
                             policy_valid_until=now + timedelta(seconds=4))
            assert len(requests) == 2 and names[-1] == hostname
        finally:
            listener.shutdown()
            worker.join(timeout=5)
        assert not worker.is_alive()
