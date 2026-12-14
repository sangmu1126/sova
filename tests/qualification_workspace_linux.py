"""Disposable TLS PostgreSQL on the local Linux VM for console journeys."""

import json
import re
import subprocess
from time import monotonic, sleep
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo

from qualification_postgres import certificates

_IMAGE = re.compile(r"(?:docker\.io/library/)?postgres@sha256:[a-f0-9]{64}")
_LABEL = "sova.workspace.linux-target"
_CLUSTER = "sova-workspace-linux-target"
LINUX_TARGET_ALIAS = "target-db"


def pinned_postgres_image(reference):
    if not _IMAGE.fullmatch(reference):
        raise ValueError("A PostgreSQL OCI digest is required for the Linux target")
    return reference


def _docker(*args, check=True):
    return subprocess.run(
        ["docker", "--context", "desktop-linux", *args],
        capture_output=True, text=True, check=check, timeout=30, stdin=subprocess.DEVNULL,
    )


def _remove_owned(kind, name, *, log=None):
    found = _docker(kind, "inspect", name, check=False)
    if found.returncode:
        listing = _docker(kind, "ls", *(("-a",) if kind == "container" else ()),
                          "--filter", "label=" + _LABEL + "=" + name, "--format", "{{.ID}}")
        if not listing.stdout.strip():
            return
        raise RuntimeError("Cannot confirm ownership and cleanup of the Linux target resource")
    container = json.loads(found.stdout)[0]
    labels = container["Config"]["Labels"] if kind == "container" else container["Labels"]
    if labels.get(_LABEL) != name:
        raise RuntimeError("Linux target resource no longer identifies the same owned run")
    if log is not None:
        captured = _docker("container", "logs", name, check=False)
        log.write_text(captured.stdout + captured.stderr)
    _docker(kind, "rm", *(("-f",) if kind == "container" else ()), name)
    listing = _docker(kind, "ls", *(("-a",) if kind == "container" else ()),
                      "--filter", "label=" + _LABEL + "=" + name, "--format", "{{.ID}}")
    if listing.stdout.strip():
        raise RuntimeError("Owned Linux target resource still exists after cleanup")


def start_linux_target(root, stack, *, image, output, stopped, transport_denials):
    reference = pinned_postgres_image(image)
    machine = _docker("image", "inspect", "--format", "{{.Os}} {{.Architecture}}", reference).stdout.strip()
    if machine != "linux arm64":
        raise ValueError("The registered fixture requires the cached Linux ARM64 variant")
    name = "sova-ui-linux-pg-" + uuid4().hex[:12]
    network = name + "-network"
    tls = root / "linux-target"
    tls.mkdir(mode=0o700)
    certificates(tls, peer_hostname=LINUX_TARGET_ALIAS)
    (tls / "server/pg_hba.conf").write_text(
        "local all all trust\n"
        "hostnossl all all all reject\n"
        "hostssl all all all scram-sha-256 clientcert=verify-ca\n"
    )
    # The same client cert and role password are required. Child application roles
    # get their own passwords during fixture setup; grants remain database-scoped.
    password = uuid4().hex + uuid4().hex
    password_path = tls / "server/admin-password"
    password_path.write_text(password)
    password_path.chmod(0o600)
    entry = ('install -m 0700 -o postgres -g postgres -d /run/sova-tls; '
             'install -m 0600 -o postgres -g postgres /sova-input/ca.pem /sova-input/server.pem '
             '/sova-input/server-key.pem /sova-input/pg_hba.conf /run/sova-tls/; '
             'exec docker-entrypoint.sh "$@"')
    stack.callback(_remove_owned, "network", network)
    def stop():
        _remove_owned("container", name, log=output / "linux-target-database.log")
        stopped["target"] = True

    stack.callback(stop)
    _docker("network", "create", "--driver", "bridge",
            "--opt", "com.docker.network.bridge.enable_ip_masquerade=false",
            "--label", f"{_LABEL}={network}", network)
    _docker("run", "--detach", "--pull", "never", "--name", name, "--label", f"{_LABEL}={name}",
            "--network", network, "--network-alias", LINUX_TARGET_ALIAS,
            "--publish", "127.0.0.1::5432", "--memory", "512m",
            "--cpus", "1", "--pids-limit", "96", "--security-opt", "no-new-privileges",
            "--read-only", "--tmpfs", "/var/lib/postgresql/data:rw,nosuid,size=180m",
            "--tmpfs", "/var/run/postgresql:rw,noexec,nosuid,size=2m",
            "--tmpfs", "/run/sova-tls:rw,noexec,nosuid,size=2m",
            "--mount", f"type=bind,src={tls / 'server'},dst=/sova-input,readonly",
            "--env", "POSTGRES_HOST_AUTH_METHOD=scram-sha-256",
            "--env", "POSTGRES_PASSWORD_FILE=/sova-input/admin-password",
            "--entrypoint", "sh", reference, "-ec", entry, "qualification", "postgres",
            "-c", "cluster_name=" + _CLUSTER, "-c", "ssl=on", "-c", "ssl_min_protocol_version=TLSv1.2",
            "-c", "ssl_cert_file=/run/sova-tls/server.pem", "-c", "ssl_key_file=/run/sova-tls/server-key.pem",
            "-c", "ssl_ca_file=/run/sova-tls/ca.pem", "-c", "hba_file=/run/sova-tls/pg_hba.conf",
            "-c", "wal_level=logical", "-c", "shared_buffers=32MB", "-c", "max_connections=24")
    published = _docker("port", name, "5432/tcp").stdout.strip()
    if not re.fullmatch(r"127\.0\.0\.1:[0-9]+", published):
        raise RuntimeError("The owned Linux target must publish just one loopback port")
    dsn = make_conninfo(
        host="localhost", hostaddr="127.0.0.1", port=published.split(":")[1], dbname="postgres", user="postgres",
        password=password, sslmode="verify-full", sslrootcert=str(tls / "ca.pem"), sslcert=str(tls / "client.pem"),
        sslkey=str(tls / "client-key.pem"), connect_timeout=2,
    )
    deadline = monotonic() + 45
    while True:
        try:
            with psycopg.connect(dsn) as conn:
                assert conn.execute(
                    "SELECT current_setting('cluster_name'),ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()",
                ).fetchone() == (_CLUSTER, True)
            break
        except psycopg.OperationalError:
            if monotonic() >= deadline:
                raise RuntimeError("Owned Linux target did not become ready with verified TLS") from None
            sleep(.2)
    try:
        with psycopg.connect(dsn, sslcert="", sslkey=""):
            raise RuntimeError("Unregistered client reached the owned Linux target")
    except psycopg.OperationalError:
        transport_denials["target"] = True
    return dsn, network
