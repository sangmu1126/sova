"""Fixed-database OCI order app on the run-owned Linux target network."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import re
from shutil import copyfile
import ssl
from subprocess import TimeoutExpired
from time import monotonic, sleep
from uuid import uuid4

from psycopg.conninfo import conninfo_to_dict, make_conninfo

from qualification_postgres import certificates
from qualification_workspace_linux import LINUX_TARGET_ALIAS, _LABEL, _docker, _remove_owned, seed_runtime_files

_HASH = re.compile(r"sha256:[a-f0-9]{64}")
_NETWORK = re.compile(r"sova-ui-linux-pg-[a-f0-9]{12}-network")
_MOUNT = Path("/run/sova")
_BUILD_FILES = (
    "src/sova/__init__.py", "src/sova/qualification/__init__.py", "src/sova/qualification/order_app.py",
    "src/sova/qualification/order_runtime.py", "src/sova/qualification/requests.py",
    "src/sova/service/__init__.py", "src/sova/service/http_boundary.py",
    "examples/order-canary/Dockerfile", "examples/order-canary/requirements.lock",
)


def approved_build(receipt, repo):
    path = Path(receipt).resolve(strict=True)
    with path.open("rb") as source:
        raw = source.read(8193)
    if len(raw) > 8192:
        raise ValueError("Expected a bounded order application build receipt")
    build = json.loads(raw)
    if type(build) is not dict or (build.get("kind"), build.get("architecture"), build.get("os"), build.get("user")) != (
            "app", "arm64", "linux", "10001:10001"):
        raise ValueError("Expected a non-root Linux ARM64 order app build")
    if not all(isinstance(build.get(field), str) and _HASH.fullmatch(build[field])
               for field in ("manifest_digest", "config_digest")):
        raise ValueError("Expected a pinned OCI manifest and configuration")
    current = {name: sha256((repo / name).read_bytes()).hexdigest() for name in _BUILD_FILES}
    if build.get("sources_sha256") != current:
        raise ValueError("The built order app bytes differ from the current checkout")
    return build["manifest_digest"], sha256(raw).hexdigest()


def require_loaded_app(digest):
    if not _HASH.fullmatch(digest):
        raise ValueError("An exact local order app manifest is required")
    try:
        inspected = _docker("image", "inspect", digest, check=False)
    except (OSError, TimeoutExpired):
        raise ValueError("The local Docker order app could not be checked") from None
    if inspected.returncode:
        raise ValueError("The exact Linux order app image must be loaded in local Docker")
    try:
        image, = json.loads(inspected.stdout)
        observed = (image["Id"], image["Os"], image["Architecture"], image["Config"]["User"])
    except (ValueError, KeyError, TypeError):
        raise ValueError("The local order app image metadata could not be verified") from None
    if observed != (digest, "linux", "arm64", "10001:10001"):
        raise ValueError("The local order app does not match the exact non-root ARM64 manifest")


def start_linux_app(handoff, scope, token, root, stack, *, identity):
    from qualification_runtime import private_file

    network, digest = identity["network"], identity["manifest_digest"]
    if not _NETWORK.fullmatch(network) or not _HASH.fullmatch(digest):
        raise ValueError("A run-owned network and an exact local image are required")
    require_loaded_app(digest)
    route, = json.loads(_docker("network", "inspect", network).stdout)
    if (route["Labels"].get(_LABEL) != network or route["Options"].get(
            "com.docker.network.bridge.enable_ip_masquerade") != "false"):
        raise ValueError("The owned target network does not match")

    root.mkdir(mode=0o700)
    certificates(root)
    mount = root / "app"
    mount.mkdir(mode=0o700)
    business = handoff.business
    dbname, role = business["names"]["tgt"], business["app"]
    tls = conninfo_to_dict(business["admin_dsns"][dbname])
    for source, name in ((tls["sslrootcert"], "database-ca.pem"), (tls["sslcert"], "database-client.pem"),
                         (tls["sslkey"], "database-client-key.pem"), (root / "server/server.pem", "server.pem"),
                         (root / "server/server-key.pem", "server-key.pem")):
        destination = mount / name
        copyfile(source, destination)
        destination.chmod(0o600)
    private_file(mount / "database.dsn", make_conninfo(
        host=LINUX_TARGET_ALIAS, port=5432, dbname=dbname, user=role, password=business["role_passwords"][role],
        sslmode="verify-full", sslrootcert=str(_MOUNT / "database-ca.pem"), sslcert=str(_MOUNT / "database-client.pem"),
        sslkey=str(_MOUNT / "database-client-key.pem"), connect_timeout=2,
    ))
    private_file(mount / "client.token", token)
    private_file(mount / "config.json", json.dumps({
        "version": 1, "application_id": handoff.app, "tenant_id": scope["tenant_id"], "run_id": scope["run_id"],
        "side": "target", "deployment_digest": digest,
        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    }))

    name = "sova-ui-linux-app-" + uuid4().hex[:12]
    volume = name + "-identity"
    seed_runtime_files(stack, image=digest, name=name, sources=mount, volume=volume, owner="10001:10001")
    artifacts = Path(os.environ["SOVA_TEST_QUALIFICATION_ARTIFACTS"])
    stack.callback(_remove_owned, "container", name, log=artifacts / "linux-target-app.log")
    _docker("run", "--detach", "--pull", "never", "--name", name, "--label", f"{_LABEL}={name}",
            "--network", network, "--publish", "127.0.0.1::8080", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--cpus", "1", "--memory", "192m", "--pids-limit", "64", "--no-healthcheck",
            "--mount", f"type=volume,src={volume},dst={_MOUNT},readonly,volume-nocopy", "--entrypoint", "python", digest,
            "-m", "uvicorn", "sova.qualification.order_runtime:create_app", "--factory", "--host", "0.0.0.0",
            "--port", "8080", "--no-access-log", "--no-proxy-headers", "--timeout-keep-alive", "3",
            "--limit-concurrency", "24", "--no-server-header", "--ssl-certfile", str(_MOUNT / "server.pem"),
            "--ssl-keyfile", str(_MOUNT / "server-key.pem"))
    published = _docker("port", name, "8080/tcp").stdout.strip()
    if not re.fullmatch(r"127\.0\.0\.1:[0-9]+", published):
        raise RuntimeError("The Linux target app must publish exactly one loopback port")
    if _docker("container", "inspect", "--format", "{{.Image}}", name).stdout.strip() != digest:
        raise RuntimeError("Linux target runtime has a different image")

    ca = root / "ca.pem"
    context = ssl.create_default_context(cafile=str(ca))
    deadline = monotonic() + 15
    while monotonic() < deadline:
        conn = HTTPSConnection("localhost", int(published.split(":")[1]), context=context, timeout=1)
        try:
            conn.request("GET", "/healthz")
            response = conn.getresponse()
            if (response.status, response.headers.get("x-sova-deployment"), response.headers.get("x-sova-side")) == (
                    200, digest, "target"):
                return published, ca, "localhost"
        except (ConnectionError, TimeoutError, ssl.SSLEOFError):
            # The loopback port can accept before the container starts its TLS listener.
            pass
        finally:
            conn.close()
        sleep(.2)
    raise RuntimeError("Linux target app did not publish its pinned HTTPS identity")
