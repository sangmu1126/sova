"""Bind the browser qualification only to a server this run creates."""

import json
import os
from pathlib import Path
import re
import sys

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from sova.adapters.kubernetes.https import private_text


_PEER_FIELDS = {
    "provider", "tenant", "run", "database", "role", "password", "app_token", "app_port", "app_name", "app_ca", "app_digest",
}
_REPLICATION_ROLE = "sova_trial_replica"


def read_workspace_cloud_peer(path, side):
    config = json.loads(private_text(path, limit=8192))
    if (side not in {"source", "target"} or type(config) is not dict
            or set(config) - {"replication_dsn"} != _PEER_FIELDS
            or config["provider"] not in {"aws", "gcp"}
            or config["tenant"] != "personal" or config["database"] != side + "_orders"
            or config["role"] != "orders_user"
            or not re.fullmatch(r"workspace-[a-f0-9]{32}", config["run"])
            or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", config["password"])
            or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", config["app_token"])
            or type(config["app_port"]) is not int or not 1024 <= config["app_port"] <= 65535
            or not re.fullmatch(r"[a-z0-9.-]{1,253}", config["app_name"])
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", config["app_digest"])):
        raise ValueError("Exact run-owned cloud app peer expected")
    ca = Path(config["app_ca"])
    if (not ca.is_absolute() or ca.resolve(strict=True) != ca or not ca.is_file()
            or not ca.stat().st_uid == os.geteuid() or ca.stat().st_mode & 0o022):
        raise ValueError("The cloud app CA must come from the run owner")
    if "replication_dsn" in config:
        parameters = conninfo_to_dict(config["replication_dsn"])
        passfile = Path(path).resolve().with_name("cloud-source-replication.pgpass")
        expected = {"hostaddr": "127.0.0.1", "dbname": config["database"], "user": _REPLICATION_ROLE,
                    "sslmode": "verify-full", "sslrootcert": str(ca), "passfile": str(passfile),
                    "connect_timeout": "5", "options": "-c row_security=off"}
        hostname, port = parameters.pop("host", ""), parameters.pop("port", "")
        if (side != "source" or config["provider"] != "aws" or parameters != expected
                or not re.fullmatch(r"[a-z0-9.-]{1,253}", hostname) or not re.fullmatch(r"[0-9]{1,5}", port)
                or not 1024 <= int(port) <= 65535):
            raise ValueError("The logical publisher must use its scoped loopback TLS tunnel and passfile")
        row = private_text(passfile, limit=512).rstrip("\n")
        prefix = f"{hostname}:{port}:{config['database']}:{_REPLICATION_ROLE}:"
        if not row.startswith(prefix) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", row.removeprefix(prefix)):
            raise ValueError("The passfile must contain only the registered logical reader")
    return config


def require_workspace_cloud_pair(source, target):
    shared = ("tenant", "run", "app_token", "app_digest", "role")
    distinct = ("provider", "database", "password", "app_port", "app_name", "app_ca")
    if (source is None or target is None or any(source[key] != target[key] for key in shared)
            or any(source[key] == target[key] for key in distinct)):
        raise ValueError("Two independent cloud peers of one workspace run are required")


def _private_file(path, value):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(value)
    return path


def start_workspace_cloud_peer(root, stack, *, provider, side, artifacts, run, token, allow_temporary_role=False,
                               replication_trial=False):
    if (provider not in {"aws", "gcp"} or side not in {"source", "target"}
            or (allow_temporary_role and provider != "aws")
            or (replication_trial and (provider, side) != ("aws", "source"))):
        raise ValueError("A registered personal cloud peer and scoped access method are required")
    infrastructure = Path(__file__).resolve().parents[1] / "infra/personal-journey"
    sys.path.insert(0, str(infrastructure))
    try:
        from gcp_rke2_canary import TENANT
        if provider == "aws":
            from aws_native_trial import aws_order_source as start
        else:
            from gcp_native_trial import gcp_order_source as start
    finally:
        sys.path.remove(str(infrastructure))

    options = {"allow_temporary_role": allow_temporary_role, "replication_trial": replication_trial} if provider == "aws" else {}
    cloud, receipt = stack.enter_context(start(artifacts, run=run, tenant=TENANT, token=token, side=side, **options))
    if not receipt.get(f"{provider}_{side}_ready"):
        raise RuntimeError("The run-owned cloud database did not prove readiness")
    dsn = cloud.cli_dsn(side, "postgres")
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()").fetchone() == (True,)
    ca = _private_file(root / f"cloud-{side}-ca.pem", cloud.ca_pem.decode())
    document = {
        "provider": provider, "tenant": TENANT, "run": run, "database": side + "_orders", "role": cloud.app,
        "password": cloud.roles[cloud.app], "app_token": token,
        "app_port": cloud.ports[side, "app"], "app_name": cloud.certs[side, "app"][0],
        "app_ca": str(ca.resolve()), "app_digest": cloud.source_digest,
    }
    if replication_trial:
        hostname, port = cloud.certs[side, "db"][0], cloud.ports[side, "db"]
        password = cloud.roles[_REPLICATION_ROLE]
        passfile = _private_file(root / "cloud-source-replication.pgpass",
                                 f"{hostname}:{port}:{document['database']}:{_REPLICATION_ROLE}:{password}\n")
        document["replication_dsn"] = make_conninfo(
            host=hostname, hostaddr="127.0.0.1", port=port, dbname=document["database"], user=_REPLICATION_ROLE,
            sslmode="verify-full", sslrootcert=str(ca.resolve()), passfile=str(passfile.resolve()), connect_timeout=5,
            options="-c row_security=off",
        )
    config = _private_file(root / f"cloud-{side}.json", json.dumps(document))
    read_workspace_cloud_peer(config, side)
    return dsn, config, receipt
