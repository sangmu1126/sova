"""Bind native qualifications to cloud peers created by the same run."""

import json
import os
from pathlib import Path
import re
from subprocess import SubprocessError
import sys
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from sova.adapters.kubernetes.https import private_text


_PEER_FIELDS = {
    "provider", "tenant", "run", "database", "role", "password", "app_token", "app_port", "app_name", "app_ca", "app_digest",
}
_REPLICATION_ROLE = "sova_trial_replica"
_INFRASTRUCTURE = Path(__file__).resolve().parents[1] / "infra/personal-journey"


def read_workspace_cloud_peer(path, side):
    config = json.loads(private_text(path, limit=8192))
    if (side not in {"source", "target"} or type(config) is not dict
            or set(config) - {"replication_dsn", "subscription_dsn"} != _PEER_FIELDS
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
        if (side != "source" or parameters != expected
                or not re.fullmatch(r"[a-z0-9.-]{1,253}", hostname) or not re.fullmatch(r"[0-9]{1,5}", port)
                or not 1024 <= int(port) <= 65535):
            raise ValueError("The logical publisher must use its scoped loopback TLS tunnel and passfile")
        row = private_text(passfile, limit=512).rstrip("\n")
        prefix = f"{hostname}:{port}:{config['database']}:{_REPLICATION_ROLE}:"
        if not row.startswith(prefix) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", row.removeprefix(prefix)):
            raise ValueError("The passfile must contain only the registered logical reader")
    if "subscription_dsn" in config:
        parameters = conninfo_to_dict(config["subscription_dsn"])
        hostname = parameters.pop("host", "")
        expected = {"hostaddr": "127.0.0.1", "port": "15443", "dbname": "source_orders", "user": _REPLICATION_ROLE,
                    "sslmode": "verify-full", "connect_timeout": "5", "sslrootcert": "/etc/sova-pg/replication-ca.pem",
                    "passfile": "/etc/sova-pg/replication.pgpass"}
        if (side != "target" or parameters != expected
                or not re.fullmatch(r"[a-z0-9.-]{1,253}", hostname)):
            raise ValueError("The subscriber must use the enrolled publisher's private TLS relay")
    return config


def require_workspace_cloud_pair(source, target):
    shared = ("tenant", "run", "app_token", "app_digest", "role")
    distinct = ("provider", "database", "password", "app_port", "app_name", "app_ca")
    if (source is None or target is None or any(source[key] != target[key] for key in shared)
            or any(source[key] == target[key] for key in distinct)):
        raise ValueError("Two independent cloud peers of one workspace run are required")
    reader, subscriber = source.get("replication_dsn"), target.get("subscription_dsn")
    if ((reader is None) != (subscriber is None) or (reader is not None
            and conninfo_to_dict(reader)["host"] != conninfo_to_dict(subscriber)["host"])):
        raise ValueError("The independently registered subscriber must reach the enrolled publisher")


def _private_file(path, value):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(value)
    return path


def preflight_workspace_cloud_pair(directory, providers, *, allow_temporary_aws_role):
    if set(providers) != {"source", "target"} or set(providers.values()) != {"aws", "gcp"}:
        raise ValueError("Cloud preflight requires both registered providers")
    sys.path.insert(0, str(_INFRASTRUCTURE))
    try:
        from aws_native_trial import AWSPeer, inspect_aws_order_source
        from botocore.exceptions import BotoCoreError, ClientError
        from gcp_native_trial import Source, inspect_gcp_order_source
        from gcp_trial_source import personal_project_selected
    finally:
        sys.path.remove(str(_INFRASTRUCTURE))

    findings = {}
    for side, provider in providers.items():
        result = {"provider": provider}
        findings[side] = result
        run_id = uuid4().hex[:12]
        try:
            if provider == "aws":
                _, role = inspect_aws_order_source(AWSPeer(directory, run_id, "default"))
                mode = "existing" if role else "temporary_requested" if allow_temporary_aws_role else "missing"
                result.update(access_role=mode, readback_passed=True, ready_to_attempt=mode != "missing")
            elif personal_project_selected():
                inspect_gcp_order_source(Source(directory, run_id, direct=True, personal_read_quota=True))
                result.update(readback_passed=True, ready_to_attempt=True)
            else:
                result.update(readback_passed=False, ready_to_attempt=False, error_type="ValueError",
                              reason="gcp_personal_project_required")
        except (BotoCoreError, ClientError, OSError, RuntimeError, SubprocessError, ValueError, KeyError) as error:
            result.update(readback_passed=False, ready_to_attempt=False, error_type=type(error).__name__)
    return findings


def start_workspace_cloud_peer(root, stack, *, provider, side, artifacts, run, token, allow_temporary_role=False,
                               replication_trial=False, publisher_config=None):
    if (provider not in {"aws", "gcp"} or side not in {"source", "target"}
            or (allow_temporary_role and provider != "aws")
            or (replication_trial and side != "source") or (publisher_config is not None and side != "target")):
        raise ValueError("A registered personal cloud peer and scoped access method are required")
    sys.path.insert(0, str(_INFRASTRUCTURE))
    try:
        from gcp_rke2_canary import TENANT, ReplicationPublisher
        if provider == "aws":
            from aws_native_trial import aws_order_source as start
        else:
            from gcp_native_trial import gcp_order_source as start
    finally:
        sys.path.remove(str(_INFRASTRUCTURE))

    options = {"replication_trial": replication_trial}
    if provider == "aws":
        options["allow_temporary_role"] = allow_temporary_role
    publisher = None
    if publisher_config is not None:
        registered = read_workspace_cloud_peer(publisher_config, "source")
        if (registered["provider"] == provider or (registered["run"], registered["app_token"], registered["tenant"]) != (run, token, TENANT)
                or "replication_dsn" not in registered):
            raise ValueError("The subscriber requires the exact enrolled peer from the other provider in the same run")
        binding = conninfo_to_dict(registered["replication_dsn"])
        passfile = private_text(binding["passfile"], limit=512).rstrip("\n")
        host, port, db = (binding[field] for field in ("host", "port", "dbname"))
        secret = passfile.removeprefix(f"{host}:{port}:{db}:{_REPLICATION_ROLE}:")
        publisher = ReplicationPublisher(host, db, int(port), private_text(binding["sslrootcert"], limit=16384).encode(), secret)
        options["publisher"] = publisher
    cloud, receipt = stack.enter_context(start(artifacts, run=run, tenant=TENANT, token=token, side=side, **options))
    if not receipt.get(f"{provider}_{side}_ready"):
        raise RuntimeError("The run-owned cloud database did not prove readiness")
    dsn = cloud.cli_dsn(side, "postgres")
    with psycopg.connect(dsn) as conn:
        if conn.execute("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()").fetchone() != (True,):
            raise RuntimeError("The run-owned cloud database must prove TLS on the registered connection")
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
    if publisher is not None:
        document["subscription_dsn"] = publisher.conninfo()
    config = _private_file(root / f"cloud-{side}.json", json.dumps(document))
    read_workspace_cloud_peer(config, side)
    return dsn, config, receipt
