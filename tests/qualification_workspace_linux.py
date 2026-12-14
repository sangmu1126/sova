"""Disposable TLS PostgreSQL on the local Linux VM for console journeys."""

from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
import subprocess
from time import monotonic, sleep
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo

from qualification_postgres import certificates

_IMAGE = re.compile(r"(?:docker\.io/library/)?postgres@sha256:[a-f0-9]{64}")
_DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
_LABEL = "sova.workspace.linux-target"
_CLUSTER = "sova-workspace-linux-target"
LINUX_TARGET_ALIAS = "target-db"


def pinned_postgres_image(reference):
    if not _IMAGE.fullmatch(reference):
        raise ValueError("A PostgreSQL OCI digest is required for the Linux target")
    return reference


def approved_postgres_build(receipt, repo):
    path = Path(receipt).resolve(strict=True)
    with path.open("rb") as source:
        raw = source.read(8193)
    if len(raw) > 8192:
        raise ValueError("Expected a bounded PostgreSQL build receipt")
    build = json.loads(raw)
    recipe = "examples/order-canary/Postgres.Dockerfile"
    if (type(build) is not dict
            or (build.get("kind"), build.get("architecture"), build.get("os"), build.get("user"))
            != ("postgres", "arm64", "linux", "70:70")
            or any(type(build.get(field)) is not str or not _DIGEST.fullmatch(build[field])
                   for field in ("manifest_digest", "config_digest"))
            or build.get("sources_sha256") != {recipe: sha256((repo / recipe).read_bytes()).hexdigest()}):
        raise ValueError("Expected the current non-root Linux ARM64 PostgreSQL build")
    with path.with_name("canary.oci.tar").open("rb") as archive:
        if file_digest(archive, "sha256").hexdigest() != build.get("archive_sha256"):
            raise ValueError("The local PostgreSQL OCI archive differs from its build receipt")
    return {"manifest_digest": build["manifest_digest"], "build_receipt_sha256": sha256(raw).hexdigest()}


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


def start_linux_target(root, stack, *, image, output, stopped, transport_denials, built=False):
    reference = image if built else pinned_postgres_image(image)
    if built and not _DIGEST.fullmatch(reference):
        raise ValueError("The locally built PostgreSQL manifest must be pinned")
    cached, = json.loads(_docker("image", "inspect", reference).stdout)
    if (cached["Os"], cached["Architecture"]) != ("linux", "arm64"):
        raise ValueError("The registered fixture requires the cached Linux ARM64 variant")
    if built and (cached["Id"], cached["Config"]["User"]) != (reference, "70:70"):
        raise ValueError("The loaded PostgreSQL runtime differs from the non-root build receipt")
    name = "sova-ui-linux-pg-" + uuid4().hex[:12]
    network = name + "-network"
    tls = root / "linux-target"
    tls.mkdir(mode=0o700)
    certificates(tls, peer_hostname=LINUX_TARGET_ALIAS)
    local_hba = "local all postgres peer\nlocal all all reject\n" if built else "local all all trust\n"
    (tls / "server/pg_hba.conf").write_text(
        local_hba +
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
    if built:
        volume = name + "-tls"
        seed_runtime_files(stack, image=reference, name=name, sources=tls / "server", volume=volume, owner="70:70")
        identity_mount = ("--mount", f"type=volume,src={volume},dst=/run/sova-tls,readonly,volume-nocopy")
        privilege = ("--cap-drop", "ALL", "--user", "70:70")
        data = "/var/lib/postgresql/data:rw,nosuid,size=180m,uid=70,gid=70,mode=0700"
        socket = "/var/run/postgresql:rw,noexec,nosuid,size=2m,uid=70,gid=70,mode=0700"
        identity_options = (
            *identity_mount, "--tmpfs", "/tmp:rw,noexec,nosuid,size=8m,uid=70,gid=70,mode=0700",
            "--env", "POSTGRES_PASSWORD_FILE=/run/sova-tls/admin-password",
            "--env", "POSTGRES_INITDB_ARGS=--auth-local=peer --auth-host=scram-sha-256 --data-checksums",
            "--entrypoint", "docker-entrypoint.sh", reference, "postgres",
        )
    else:
        privilege = ()
        data = "/var/lib/postgresql/data:rw,nosuid,size=180m"
        socket = "/var/run/postgresql:rw,noexec,nosuid,size=2m"
        identity_options = (
            "--tmpfs", "/run/sova-tls:rw,noexec,nosuid,size=2m",
            "--mount", f"type=bind,src={tls / 'server'},dst=/sova-input,readonly",
            "--env", "POSTGRES_PASSWORD_FILE=/sova-input/admin-password",
            "--entrypoint", "sh", reference, "-ec", entry, "qualification", "postgres",
        )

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
            "--cpus", "1", "--pids-limit", "96", "--security-opt", "no-new-privileges", *privilege,
            "--read-only", "--tmpfs", data, "--tmpfs", socket,
            "--env", "POSTGRES_HOST_AUTH_METHOD=scram-sha-256",
            *identity_options,
            "-c", "cluster_name=" + _CLUSTER, "-c", "ssl=on", "-c", "ssl_min_protocol_version=TLSv1.2",
            "-c", "ssl_cert_file=/run/sova-tls/server.pem", "-c", "ssl_key_file=/run/sova-tls/server-key.pem",
            "-c", "ssl_ca_file=/run/sova-tls/ca.pem", "-c", "hba_file=/run/sova-tls/pg_hba.conf",
            "-c", "wal_level=logical", "-c", "shared_buffers=32MB", "-c", "max_connections=24")
    if built and _docker("container", "inspect", "--format", "{{.Image}} {{.Config.User}}", name).stdout.strip() != (
            reference + " 70:70"):
        raise RuntimeError("The running database image or user differs from the approved local build")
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


def seed_runtime_files(stack, *, image, name, sources, volume, owner):
    """Use a network-disabled initializer to set Linux ownership on fixed files."""
    initializer = name + "-init"
    stack.callback(_remove_owned, "volume", volume)
    _docker("volume", "create", "--label", f"{_LABEL}={volume}", volume)
    stack.callback(_remove_owned, "container", initializer)
    _docker("run", "--rm", "--pull", "never", "--name", initializer, "--label", f"{_LABEL}={initializer}",
            "--network", "none", "--read-only", "--cap-drop", "ALL", "--cap-add", "CHOWN", "--cap-add", "DAC_OVERRIDE",
            "--user", "0:0", "--security-opt", "no-new-privileges", "--pids-limit", "16",
            "--mount", f"type=bind,src={sources},dst=/sova-input,readonly",
            "--mount", f"type=volume,src={volume},dst=/owned,volume-nocopy", "--entrypoint", "sh", image,
            "-ec", 'cp /sova-input/* /owned/; chmod 0600 /owned/*; chmod 0700 /owned; chown -R "$1" /owned',
            "seed-runtime", owner)
