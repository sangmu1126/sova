"""Bind the browser qualification only to a server this run creates."""

import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
import sys
from uuid import uuid4

import psycopg

from sova.adapters.kubernetes.https import private_text


_SOURCE_FIELDS = {
    "provider", "tenant", "run", "database", "role", "password", "app_token", "app_port", "app_name", "app_ca", "app_digest",
}


def read_workspace_source(path):
    config = json.loads(private_text(path, limit=8192))
    if (type(config) is not dict or set(config) != _SOURCE_FIELDS
            or config["provider"] not in {"aws", "gcp"}
            or config["tenant"] != "personal" or config["database"] != "source_orders"
            or config["role"] != "orders_user"
            or not re.fullmatch(r"workspace-[a-f0-9]{32}", config["run"])
            or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", config["password"])
            or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", config["app_token"])
            or type(config["app_port"]) is not int or not 1024 <= config["app_port"] <= 65535
            or not re.fullmatch(r"[a-z0-9.-]{1,253}", config["app_name"])
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", config["app_digest"])):
        raise ValueError("Exact run-owned cloud app source expected")
    ca = Path(config["app_ca"])
    if (not ca.is_absolute() or ca.resolve(strict=True) != ca or not ca.is_file()
            or not ca.stat().st_uid == os.geteuid() or ca.stat().st_mode & 0o022):
        raise ValueError("The cloud app CA must come from the run owner")
    return config


def _private_file(path, value):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(value)
    return path


def start_workspace_cloud_source(root, stack, *, provider, artifacts, allow_temporary_role=False):
    if provider not in {"aws", "gcp"} or (allow_temporary_role and provider != "aws"):
        raise ValueError("A registered personal source provider and scoped access method are required")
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

    run, token = "workspace-" + uuid4().hex, token_urlsafe(40)
    options = {"allow_temporary_role": allow_temporary_role} if provider == "aws" else {}
    cloud, receipt = stack.enter_context(start(artifacts, run=run, tenant=TENANT, token=token, **options))
    if not receipt.get(provider + "_source_ready"):
        raise RuntimeError("The run-owned cloud database did not prove readiness")
    dsn = cloud.cli_dsn("source", "postgres")
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()").fetchone() == (True,)
    ca = _private_file(root / "cloud-source-ca.pem", cloud.ca_pem.decode())
    config = _private_file(root / "cloud-source.json", json.dumps({
        "provider": provider, "tenant": TENANT, "run": run, "database": "source_orders", "role": cloud.app,
        "password": cloud.roles[cloud.app], "app_token": token,
        "app_port": cloud.ports["source", "app"], "app_name": cloud.certs["source", "app"][0],
        "app_ca": str(ca.resolve()), "app_digest": cloud.source_digest,
    }))
    read_workspace_source(config)
    return dsn, config, receipt
