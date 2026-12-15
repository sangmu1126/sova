"""Qualify one temporary private Cloud SQL instance over a run-owned PSC endpoint."""

from argparse import ArgumentParser
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import re
import signal
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import uuid4

import httpx
import psycopg
from psycopg.conninfo import make_conninfo

from gcp_rke2_canary import daemon, reserve, source_host_key, vm_ssh
from gcp_trial_source import CLIENT_USER, LABEL, PROJECT, REGION, ZONE, Source, cloud, save, stop
from handoff_drive import run_handoff
from managed_postgres import managed_business
from postgres_business import TABLES
from qualification_native_postgres import start
from qualify_aws_gcp import GCE_IMAGE
from sova.adapters.gcp_cloud_sql_inventory import CloudSqlBinding, inventory_cloud_sql
from sova.adapters.kubernetes.https import private_text
from sova.domain.contracts import ResourceScope
from sova.domain.handoff_authority import HandoffState


_ENDPOINT = "https://sqladmin.googleapis.com/v1/projects/"
_SUBNET = IPv4Network("10.239.90.0/28")
_COMPUTE_PREFIX = "https://www.googleapis.com/compute/v1/"
_COMPUTE_RESOURCES = {"addresses": "addresses", "forwarding-rules": "forwardingRules"}


def _operation(client, operation, instance, *, timeout):
    name = operation.get("name")
    if (not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9-]{12,128}", name)
            or operation.get("targetId") != instance or operation.get("targetProject") != PROJECT):
        raise RuntimeError("Cloud SQL operation identity differs from the owned instance")
    deadline = monotonic() + timeout
    while True:
        if operation.get("status") == "DONE":
            if operation.get("error", {}).get("errors"):
                codes = {entry.get("code") for entry in operation["error"]["errors"] if type(entry) is dict}
                safe = sorted(code for code in codes if type(code) is str and re.fullmatch(r"[A-Z_0-9]{1,80}", code))
                raise RuntimeError("Cloud SQL operation rejected: " + ",".join(safe))
            return
        if monotonic() >= deadline:
            raise TimeoutError("Cloud SQL operation exceeded its bound")
        sleep(4)
        operation = client.request("GET", f"/operations/{name}")
        if (operation.get("name"), operation.get("targetId"), operation.get("targetProject")) != (name, instance, PROJECT):
            raise RuntimeError("Cloud SQL operation changed ownership")


class SqlAdmin:
    def __init__(self, http):
        self.http, self.project = http, PROJECT

    def get(self, url, *, params):
        if not url.startswith(_ENDPOINT + PROJECT + "/instances/"):
            raise RuntimeError("Unregistered Cloud SQL inventory destination")
        return self.request("GET", url.removeprefix(_ENDPOINT + PROJECT), params=params)

    def request(self, method, path, *, missing_ok=False, **kwargs):
        result = self.http.request(method, _ENDPOINT + PROJECT + path, **kwargs)
        if result.status_code == 404 and missing_ok:
            return None
        if result.status_code not in (200, 201, 202):
            raise RuntimeError(f"Cloud SQL {method} returned HTTP {result.status_code}")
        return result.json()


class PrivateTrial:
    def __init__(self, directory, run_id):
        self.peer = Source(directory, run_id, direct=True, personal_read_quota=True)
        self.directory, self.run_id = directory, run_id
        self.name = "sova-psc-sql-" + run_id
        self.network = f"projects/{PROJECT}/global/networks/{self.peer.name}"
        self.subnet = f"projects/{PROJECT}/regions/{REGION}/subnetworks/{self.peer.name}"
        self.path = "/instances/" + self.name

    def own_database(self, row):
        if ((row.get("name"), row.get("project"), row.get("region")) != (self.name, PROJECT, REGION)
                or row.get("settings", {}).get("userLabels", {}).get(LABEL) != self.run_id):
            raise RuntimeError("Cloud SQL instance is outside this run")

    def endpoint(self, kind):
        row = cloud("compute", kind, "describe", self.name, f"--region={REGION}", allow_missing=True)
        if row is not None:
            path = f"projects/{PROJECT}/regions/{REGION}/{_COMPUTE_RESOURCES[kind]}/{self.name}"
            if row.get("selfLink", "").removeprefix(_COMPUTE_PREFIX) != path or row.get("description") != self.peer.description:
                raise RuntimeError("Private Service Connect resource is outside this run")
        return row

    def preflight(self, client):
        enabled = self.peer.preflight()
        image = cloud("compute", "images", "describe", GCE_IMAGE, project="debian-cloud")
        if ("sqladmin.googleapis.com" not in enabled or
                (image.get("name"), image.get("status"), image.get("architecture")) != (GCE_IMAGE, "READY", "X86_64")):
            raise RuntimeError("Cloud SQL API and pinned relay image must be available")
        if (client.request("GET", self.path, missing_ok=True) is not None or
                any(self.endpoint(kind) is not None for kind in ("addresses", "forwarding-rules"))):
            raise RuntimeError("Private managed DB trial names must be new")

    def database(self, client, password):
        settings = {
            "edition": "ENTERPRISE", "tier": "db-custom-1-3840", "availabilityType": "ZONAL",
            "dataDiskType": "PD_SSD", "dataDiskSizeGb": "10", "storageAutoResize": False,
            "deletionProtectionEnabled": False, "retainBackupsOnDelete": False, "finalBackupConfig": {"enabled": False},
            "backupConfiguration": {"enabled": False, "pointInTimeRecoveryEnabled": False},
            "ipConfiguration": {"ipv4Enabled": False, "sslMode": "ENCRYPTED_ONLY", "serverCaMode": "GOOGLE_MANAGED_CAS_CA",
                                "pscConfig": {"pscEnabled": True, "allowedConsumerProjects": [PROJECT],
                                              "pscAutoDnsEnabled": False}},
            "userLabels": {LABEL: self.run_id},
        }
        event = client.request("POST", "/instances", json={"name": self.name, "region": REGION,
                               "databaseVersion": "POSTGRES_17", "rootPassword": password, "settings": settings})
        _operation(client, event, self.name, timeout=1200)
        row = client.request("GET", self.path)
        self.own_database(row)
        ip = row["settings"]["ipConfiguration"]
        attachment = row["pscServiceAttachmentLink"].removeprefix(_COMPUTE_PREFIX)
        if (row.get("state") != "RUNNABLE" or ip["ipv4Enabled"] is not False or ip["sslMode"] != "ENCRYPTED_ONLY"
                or ip.get("privateNetwork") or ip.get("authorizedNetworks") or ip["pscConfig"]["pscEnabled"] is not True
                or not re.fullmatch(rf"projects/[a-zA-Z0-9-]+/regions/{REGION}/serviceAttachments/[a-z0-9-]+", attachment)):
            raise RuntimeError("Cloud SQL private admission settings differ from the trial request")
        return row, attachment

    def create_endpoint(self, attachment):
        cloud("compute", "addresses", "create", self.name, f"--region={REGION}", f"--subnet={self.subnet}",
              f"--description={self.peer.description}")
        row = self.endpoint("addresses")
        address = row["address"]
        if row.get("addressType") != "INTERNAL" or IPv4Address(address) not in _SUBNET:
            raise RuntimeError("Private Service Connect address is outside the owned subnet")
        cloud("compute", "forwarding-rules", "create", self.name, f"--region={REGION}",
              f"--address={self.name}", f"--network={self.network}", f"--target-service-attachment={attachment}",
              f"--description={self.peer.description}")
        deadline = monotonic() + 120
        while monotonic() < deadline:
            row = self.endpoint("forwarding-rules")
            if (row.get("network", "").removeprefix(_COMPUTE_PREFIX), row.get("IPAddress"),
                    row.get("target", "").removeprefix(_COMPUTE_PREFIX)) != (self.network, address, attachment):
                raise RuntimeError("Forwarding rule is unrelated to the private Cloud SQL service")
            if row.get("pscConnectionStatus") == "ACCEPTED":
                return address
            sleep(3)
        raise TimeoutError("Cloud SQL did not accept the run-owned endpoint")

    def cleanup(self, client, result):
        for kind in ("forwarding-rules", "addresses"):
            try:
                if self.endpoint(kind) is not None:
                    cloud("compute", kind, "delete", self.name, f"--region={REGION}", allow_missing=True)
                result[kind + "_absent"] = self.endpoint(kind) is None
            except Exception:
                result[kind + "_absent"] = False
        try:
            row = client.request("GET", self.path, missing_ok=True)
            if row is not None:
                self.own_database(row)
                event = client.request("DELETE", self.path, missing_ok=True)
                if event is not None:
                    _operation(client, event, self.name, timeout=900)
            result["cloud_sql_absent"] = client.request("GET", self.path, missing_ok=True) is None
        except Exception:
            result["cloud_sql_absent"] = False
        try:
            result["relay_resources_absent"] = not any(self.peer.cleanup().values())
        except Exception:
            result["relay_resources_absent"] = False
        (self.directory / "source-ssh").unlink(missing_ok=True)
        result["access_key_absent"] = not (self.directory / "source-ssh").exists()
        result["cleanup_verified"] = all(result[key] for key in (
            "forwarding-rules_absent", "addresses_absent", "cloud_sql_absent", "relay_resources_absent",
            "access_key_absent"))


def server_trust(trial, row):
    certificates = cloud("sql", "ssl", "server-certs", "list", f"--instance={trial.name}")
    if not isinstance(certificates, list) or not 1 <= len(certificates) <= 6:
        raise RuntimeError("Cloud SQL server certificate list is unavailable")
    pem = [item.get("ca_cert", item.get("caCert", {})).get("cert", "") for item in certificates]
    dns = row.get("dnsName", "").removesuffix(".")
    if (any(not value.startswith("-----BEGIN CERTIFICATE-----") for value in pem)
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{1,245}", dns) or "/" in dns):
        raise RuntimeError("Cloud SQL host and shared CA could not be bound")
    ca_file = trial.directory / "provider-ca.pem"
    ca_file.write_text("\n".join(pem) + "\n")
    return dns, ca_file


def handoff_to_local(remote, local, control, result):
    """Use the real platform migration adapter with individual source/target reads."""
    world = managed_business(local, remote, uuid4().hex)
    try:
        def availability(data):
            data["spec"]["availability"]["max_write_admission_pause_ms"] = 60_000

        run = run_handoff(control, datetime.now(UTC) - timedelta(seconds=1), world, adjust=availability)
        if run["record"].state != HandoffState.HANDOFF_COMPLETE:
            raise RuntimeError(f"Managed PostgreSQL handoff stopped in {run['record'].state}: {run['record'].reason}")
        probes = run["probes"]
        result["all_table_fingerprints_match"] = all(probes.content_equal(table)[0] for table, _ in TABLES)
        result["source_writes_denied"] = probes.write_denied("source")[0]
        result["single_writer"] = probes.single_writer()[0]
        result["source_and_target_tls_verified"] = all(probes.transport_encrypted(side)[0] for side in ("source", "target"))
        with world["connect_as"](world["names"]["tgt"], world["app"]) as conn:
            result["destination_accepts_new_orders"] = conn.execute(
                "INSERT INTO orders VALUES (99,'private-trial-customer','new-order',990) RETURNING id").fetchone()[0] == 99
        result["handoff_passed"] = all(result[key] for key in ("all_table_fingerprints_match", "source_writes_denied",
            "single_writer", "source_and_target_tls_verified", "destination_accepts_new_orders"))
    finally:
        world["release"]()


def client_configuration():
    token = subprocess.run(["gcloud", "auth", "print-access-token", "--quiet"], check=True, capture_output=True,
                           text=True, timeout=30).stdout.strip()
    if not re.fullmatch(r"[A-Za-z0-9._/+\-=]{32,8192}", token):
        raise RuntimeError("A current Google Cloud access token is required")
    return httpx.Client(headers={"Authorization": "Bearer " + token, "x-goog-user-project": PROJECT},
                        trust_env=False, follow_redirects=False, timeout=30)


def cleanup_only(output):
    if (output.resolve(strict=True) != output or output.stat().st_uid != os.geteuid()
            or output.stat().st_mode & 0o077):
        raise ValueError("Cleanup requires the owner's private run directory")
    record = output / "run.json"
    result = json.loads(private_text(record))
    if (result.get("scope"), result.get("project"), result.get("provisioning_started")) != (
            "personal-private-cloud-sql-psc", PROJECT, True):
        raise ValueError("Exact trial ownership receipt required")
    with client_configuration() as http:
        PrivateTrial(output, result["run_id"]).cleanup(SqlAdmin(http), result)
    save(record, result)
    if not result["cleanup_verified"]:
        raise RuntimeError("Some run-owned trial resources remain")


def main():
    os.umask(0o077)
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--postgres-bin", type=Path)
    parser.add_argument("--postgres-sha256")
    parser.add_argument("--initdb-sha256")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--preflight-only", action="store_true")
    action.add_argument("--cleanup-only", action="store_true")
    args = parser.parse_args()
    output = args.artifacts.absolute()
    if args.cleanup_only:
        cleanup_only(output)
        return
    if not args.postgres_bin or not args.postgres_sha256 or not args.initdb_sha256:
        parser.error("Pinned local PostgreSQL and initdb binaries required")
    for name, digest in (("postgres", args.postgres_sha256), ("initdb", args.initdb_sha256)):
        if sha256((args.postgres_bin / name).read_bytes()).hexdigest() != digest:
            raise ValueError("Pinned native PostgreSQL host binaries required")
    output.mkdir(mode=0o700)
    trial = PrivateTrial(output, uuid4().hex[:12])
    result = {"run_id": trial.run_id, "scope": "personal-private-cloud-sql-psc", "project": PROJECT,
              "started_at": datetime.now(UTC).isoformat(), "handoff_passed": False, "cleanup_verified": False,
              "provisioning_started": False}
    record = output / "run.json"
    save(record, result)
    with (output / "source-sha").open("wb") as revision:
        subprocess.run(["git", "rev-parse", "HEAD"], check=True, stdout=revision)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)
    with client_configuration() as http:
        client = SqlAdmin(http)
        trial.preflight(client)
        result["preflight_passed"] = True
        save(record, result)
        if args.preflight_only:
            return
        result["provisioning_started"] = True
        save(record, result)
        try:
            password = uuid4().hex + uuid4().hex
            row, attachment = trial.database(client, password)
            trial.peer.provision(GCE_IMAGE)
            address = trial.create_endpoint(attachment)
            scope = CloudSqlBinding(ResourceScope("personal-test", "orders", "gcp", "postgresql"), PROJECT, trial.name,
                                    REGION, None, datetime.now(UTC) + timedelta(minutes=10))
            result["inventory"] = inventory_cloud_sql(client, scope, authorize=lambda: True, clock=lambda: datetime.now(UTC))
            dns, ca = server_trust(trial, row)
            status = json.loads(private_text(output / "status.json"))
            iap_port, database_port = reserve(2)
            host_key = source_host_key(trial.peer, status)
            ssh, destination = vm_ssh(SimpleNamespace(directory=output), "managed-cloud-sql", iap_port, CLIENT_USER,
                                      output / "source-ssh", host_key)
            iap = ["gcloud", "compute", "start-iap-tunnel", trial.peer.name, "22", f"--project={PROJECT}",
                   f"--zone={ZONE}", f"--local-host-port=127.0.0.1:{iap_port}", "--quiet"]
            remote = make_conninfo(host=dns, hostaddr="127.0.0.1", port=database_port, dbname="postgres",
                                   user="postgres", password=password, sslmode="verify-full", sslrootcert=str(ca),
                                   connect_timeout=7, gssencmode="disable")
            with TemporaryDirectory(prefix="sova-clsql-native-") as temp, ExitStack() as stack:
                stack.enter_context(daemon(iap, output / "iap.log", (iap_port,)))
                stack.enter_context(daemon([*ssh, "-N", "-L", f"127.0.0.1:{database_port}:{address}:5432", destination],
                                           output / "psc-ssh.log", (database_port,)))
                def check_tls():
                    with psycopg.connect(remote) as conn:
                        if conn.execute("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()").fetchone() != (True,):
                            raise RuntimeError("Cloud SQL did not confirm the PostgreSQL TLS channel")

                check_tls()
                for options in ({"sslmode": "disable"}, {"host": "wrong-managed-database.invalid"}):
                    try:
                        with psycopg.connect(remote, **options):
                            raise RuntimeError("Cloud SQL accepted a connection without its registered TLS identity")
                    except psycopg.OperationalError:
                        continue
                check_tls()
                result["tls_negative_controls_denied"] = True
                stopped, transport = {}, {}
                options = {"pg": args.postgres_bin, "output": output, "env": os.environ.copy(),
                           "stopped": stopped, "transport_denials": transport}
                control = start(Path(temp), "control", stack, **options)
                local = start(Path(temp), "target", stack, **options)
                handoff_to_local(remote, local, control, result)
            result["native_database_removed"] = not Path(temp).exists() and all(stopped.values())
        finally:
            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, signal.SIG_IGN)
            trial.cleanup(client, result)
            result["completed_at"] = datetime.now(UTC).isoformat()
            save(record, result)
    if not result["handoff_passed"] or not result["cleanup_verified"]:
        raise RuntimeError("Private managed Cloud SQL trial did not meet both handoff and cleanup criteria")


if __name__ == "__main__":
    main()
