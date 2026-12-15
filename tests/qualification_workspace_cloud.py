"""Bind the browser qualification only to a server this run creates."""

import json
import os
from pathlib import Path
import re
import sys

import psycopg

from sova.adapters.kubernetes.https import private_text


_PEER_FIELDS = {
    "provider", "tenant", "run", "database", "role", "password", "app_token", "app_port", "app_name", "app_ca", "app_digest",
}


def read_workspace_cloud_peer(path, side):
    config = json.loads(private_text(path, limit=8192))
    if (side not in {"source", "target"} or type(config) is not dict or set(config) != _PEER_FIELDS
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


def start_workspace_cloud_peer(root, stack, *, provider, side, artifacts, run, token, allow_temporary_role=False):
    if (provider not in {"aws", "gcp"} or side not in {"source", "target"}
            or (allow_temporary_role and provider != "aws")):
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

    options = {"allow_temporary_role": allow_temporary_role} if provider == "aws" else {}
    cloud, receipt = stack.enter_context(start(artifacts, run=run, tenant=TENANT, token=token, side=side, **options))
    if not receipt.get(f"{provider}_{side}_ready"):
        raise RuntimeError("The run-owned cloud database did not prove readiness")
    dsn = cloud.cli_dsn(side, "postgres")
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()").fetchone() == (True,)
    ca = _private_file(root / f"cloud-{side}-ca.pem", cloud.ca_pem.decode())
    config = _private_file(root / f"cloud-{side}.json", json.dumps({
        "provider": provider, "tenant": TENANT, "run": run, "database": side + "_orders", "role": cloud.app,
        "password": cloud.roles[cloud.app], "app_token": token,
        "app_port": cloud.ports[side, "app"], "app_name": cloud.certs[side, "app"][0],
        "app_ca": str(ca.resolve()), "app_digest": cloud.source_digest,
    }))
    read_workspace_cloud_peer(config, side)
    return dsn, config, receipt
