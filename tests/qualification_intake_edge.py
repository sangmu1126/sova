"""Own the TLS edge used to compare intake writer protocols."""

from contextlib import contextmanager
from hashlib import file_digest, sha256
from pathlib import Path
import socket
import ssl
import subprocess
from time import monotonic, sleep
from urllib.parse import urlsplit

from qualification_private_files import private_file


HTTP2_REQUIREMENTS = (
    Path(__file__).resolve().parents[1] / "examples/qualification/intake-http2-requirements.txt"
)


def pinned_http2_wheels(directory):
    """Read exact wheel bytes to stage privately before starting the clients."""
    root = directory.resolve(strict=True)
    lock = HTTP2_REQUIREMENTS.read_bytes()
    wheels = {}
    for line in lock.decode("ascii").splitlines():
        requirement, fingerprint = line.split(" --hash=sha256:")
        name, version = requirement.split("==")
        wheel = root / f"{name}-{version}-py3-none-any.whl"
        payload = wheel.read_bytes()
        if sha256(payload).hexdigest() != fingerprint:
            raise ValueError(f"HTTP/2 wheel differs from the qualification pin: {wheel.name}")
        wheels[wheel.name] = payload
    return wheels, sha256(lock).hexdigest()


@contextmanager
def serve_intake_edge(directory, backend, *, ca, certificate, key, protocol, binary, binary_sha256):
    endpoint = urlsplit(backend)
    if (endpoint.scheme != "https" or endpoint.hostname != "127.0.0.1" or endpoint.port is None
            or endpoint.netloc != f"127.0.0.1:{endpoint.port}" or endpoint.path or endpoint.query or endpoint.fragment):
        raise ValueError("Qualification requires the owned loopback TLS gateway")
    if protocol not in ("http1", "http2"):
        raise ValueError("An explicit intake writer protocol is required")
    with binary.open("rb") as executable:
        if file_digest(executable, "sha256").hexdigest() != binary_sha256:
            raise ValueError("HAProxy binary differs from the intake qualification pin")

    directory.mkdir(mode=0o700)
    private_file(directory / "edge.pem", Path(certificate).read_text() + Path(key).read_text())
    private_file(directory / "gateway-ca.pem", Path(ca).read_text())
    alpn = "h2" if protocol == "http2" else "http/1.1"
    advertised_alpn = "h2,http/1.1" if protocol == "http2" else alpn
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    private_file(directory / "haproxy.cfg", f"""global
    maxconn 16
    ssl-default-bind-options ssl-min-ver TLSv1.2
defaults
    mode http
    timeout connect 2s
    timeout client 8s
    timeout server 8s
    retries 0
frontend intake_edge
    bind 127.0.0.1:{port} ssl crt edge.pem alpn {advertised_alpn}
    http-request return status 426 if {{ path -m str /order-intake }} !{{ ssl_fc_alpn -m str {alpn} }}
    default_backend gateway
backend gateway
    server intake {endpoint.netloc} ssl verify required ca-file gateway-ca.pem verifyhost localhost sni str(localhost)
""")
    with (directory / "proxy.log").open("xb") as log:
        subprocess.run([binary, "-c", "-f", "haproxy.cfg"], cwd=directory, check=True,
                       stdout=log, stderr=subprocess.STDOUT, timeout=10)
        process = subprocess.Popen([binary, "-db", "-f", "haproxy.cfg"], cwd=directory, stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=subprocess.STDOUT)
        try:
            trust = ssl.create_default_context(cafile=ca)
            trust.minimum_version = ssl.TLSVersion.TLSv1_2
            trust.set_alpn_protocols([alpn])
            deadline = monotonic() + 10
            while process.poll() is None and monotonic() < deadline:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=.25) as raw:
                        with trust.wrap_socket(raw, server_hostname="localhost") as connection:
                            if connection.selected_alpn_protocol() != alpn:
                                raise RuntimeError("The intake edge did not negotiate the registered writer protocol")
                    break
                except OSError:
                    sleep(.025)
            else:
                raise RuntimeError("The owned TLS intake edge did not become ready")
            yield f"https://127.0.0.1:{port}"
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
                raise RuntimeError("The intake edge did not shut down normally") from None
