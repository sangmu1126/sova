"""Verify durable order acceptance during each fence of an owned cloud trial."""

import asyncio
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import os
from pathlib import Path
import secrets
import ssl
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace

import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from gcp_rke2_canary import TENANT
from qualification_native_postgres import start
from qualification_orders import serve
from qualification_private_files import private_file
from sova.qualification.order_gateway import order_gateway
from sova.qualification.order_intake import bind_order_intake_role, install_order_intake, open_intake
from sova.qualification.order_intake_worker import OrderIntakeDispatcher
from sova.qualification.requests import receipt_matches


def pinned_postgres(directory, server_sha, initdb_sha):
    if (not isinstance(directory, Path) or not directory.is_absolute() or directory.resolve(strict=True) != directory
            or not directory.is_dir()):
        raise ValueError("Select a previously verified local PostgreSQL binary directory")
    for name, expected in (("postgres", server_sha), ("initdb", initdb_sha)):
        binary = directory / name
        if (not binary.is_file() or binary.is_symlink() or not os.access(binary, os.X_OK)
                or sha256(binary.read_bytes()).hexdigest() != expected):
            raise ValueError("Local PostgreSQL binaries do not match the registered SHA-256 values")
    return directory


@contextmanager
def owned_cloud_intake(config, pg, report):
    stopped, denials = {}, {}
    root = None
    try:
        with TemporaryDirectory(prefix="sova-cross-cloud-intake-", dir="/tmp") as staging, ExitStack() as stack:
            root = Path(staging)
            admin_dsn = start(root, "cross-cloud", stack, pg=pg, output=config.directory, env=os.environ.copy(),
                              stopped=stopped, transport_denials=denials)
            dsn = conninfo_to_dict(admin_dsn)
            dsn.pop("connect_timeout")
            server_files = root / "cross-cloud/server"
            certificate, key, ca = (server_files / name for name in ("server.pem", "server-key.pem", "ca.pem"))
            server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_tls.minimum_version = ssl.TLSVersion.TLSv1_2
            server_tls.load_cert_chain(certificate, key)
            client_tls = ssl.create_default_context(cafile=str(ca))
            client_tls.minimum_version = ssl.TLSVersion.TLSv1_2
            # Backed by a separate PostgreSQL process. Client and dispatcher
            # credentials have different privileges and cannot use the admin login.
            passwords = {role: secrets.token_urlsafe(40) for role in ("postgres", "intake_http", "intake_dispatch")}
            with psycopg.connect(admin_dsn, autocommit=True) as admin:
                install_order_intake(admin)
                admin.execute(sql.SQL("ALTER ROLE postgres PASSWORD {}").format(sql.Literal(passwords["postgres"])))
                for role, dispatch in (("intake_http", False), ("intake_dispatch", True)):
                    admin.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(passwords[role])))
                    bind_order_intake_role(admin, role, tenant=TENANT, run=config.name, dispatch=dispatch)
                config_path, = admin.execute("SHOW hba_file").fetchone()
                hba = Path(config_path)
                if hba != server_files / "pg_hba.conf":
                    raise RuntimeError("Intake PostgreSQL uses a different access configuration")
                hba.write_text("local all all reject\nhostnossl all all 127.0.0.1/32 reject\n"
                               "hostssl all all 127.0.0.1/32 scram-sha-256 clientcert=verify-ca\n")
                if admin.execute("SELECT pg_reload_conf()").fetchone() != (True,):
                    raise RuntimeError("Could not load scoped intake authentication")
            stores = []
            for role in ("intake_http", "intake_dispatch"):
                private = private_file(root / role, make_conninfo(**(dsn | {"user": role, "password": passwords[role]})))
                store = open_intake({"dsn_file": str(private), "capacity": 32, "window_seconds": 120},
                                    tenant=TENANT, run=config.name)
                stack.callback(store.close)
                stores.append(store)
            deadline = time.monotonic() + 5
            while True:
                try:
                    with psycopg.connect(admin_dsn, password=passwords["intake_http"]):
                        if time.monotonic() >= deadline:
                            raise RuntimeError("The intake login could reach the administrative role")
                    time.sleep(.05)
                except psycopg.OperationalError:
                    break
            with psycopg.connect(admin_dsn, password=passwords["postgres"]) as admin:
                if admin.execute("SELECT current_user").fetchone() != ("postgres",):
                    raise RuntimeError("The owned intake administrative login could not be authenticated")
            for store in stores:
                store.wait_ready()
            if not stores[0].admission_ready():
                raise RuntimeError("The scoped HTTPS intake role cannot confirm durable admission")
            yield DurableCloudIntake(config, certificate, key, ca, client_tls, server_tls, *stores)
    finally:
        report["durable_intake_local_control"] = {
            "database_stopped": stopped.get("cross-cloud", False),
            "unregistered_tls_denied": denials.get("cross-cloud", False),
            "files_removed": root is not None and not root.exists(),
        }


class DurableCloudIntake:
    customer = "personal-canary"

    def __init__(self, config, certificate, key, ca, client_tls, server_tls, store, dispatch):
        self.config, self.certificate, self.signing_key, self.ca = config, certificate, key, ca
        self.store, self.dispatch = store, dispatch
        self.tls = SimpleNamespace(client=client_tls, server=server_tls)
        self.client_token = secrets.token_urlsafe(40)
        self.receipts, self.metrics = {}, {}

    @staticmethod
    def key(direction):
        return "durable-cloud-" + direction

    def _client(self):
        return httpx.Client(verify=self.tls.client, trust_env=False, follow_redirects=False, timeout=4)

    def _headers(self, direction):
        return {"Authorization": "Bearer " + self.client_token, "X-Qualification-Tenant": TENANT,
                "X-Qualification-Run": self.config.name, "X-Order-Customer": self.customer,
                "Idempotency-Key": self.key(direction)}

    def _body(self):
        return {"customer": self.customer, "amount": "17.25"}

    @contextmanager
    def _gateway(self, origin):
        gateway = order_gateway(origin, ca_file=str(self.ca), bearer_token=self.config.token, tenant=TENANT,
                                run=self.config.name, client_token=self.client_token, client_customer=self.customer,
                                intake=self.store)
        with serve(gateway, certificate=self.certificate, key=self.signing_key, lifespan=True) as url:
            yield url

    async def _drain(self, origin, *, connected):
        async with httpx.AsyncClient(verify=self.tls.client, trust_env=False, follow_redirects=False) as client:
            worker = OrderIntakeDispatcher(self.dispatch, origin, bearer_token=self.config.token, client=client)
            deadline = time.monotonic() + 25
            while True:
                outcome = await worker.tick()
                if not connected or outcome not in (None, "deferred") or time.monotonic() >= deadline:
                    return outcome
                await asyncio.sleep(.2)

    def accept_while_fenced(self, origin, direction, *, side, paused_at):
        if direction in self.receipts:
            raise RuntimeError("The fence acceptance case may be offered only once")
        headers = self._headers(direction)
        with self._gateway(origin) as url, self._client() as client:
            began = time.monotonic()
            received = client.post(url + "/order-intake", json=self._body(), headers=headers)
            acknowledged = time.monotonic()
            observed = received.json()
            if (not paused_at <= began <= acknowledged or received.status_code != 202
                    or observed["state"] != "accepted" or "receipt" in observed):
                raise RuntimeError("Durable HTTPS intake did not acknowledge the fenced order")
            status_path = received.headers["Location"]
            if status_path != "/order-intake/" + observed["acceptance_id"]:
                raise RuntimeError("Intake acknowledged a different status location")
            stored = client.get(url + status_path, headers=headers)
            if stored.status_code != 200 or stored.json() != observed:
                raise RuntimeError("The accepted order is absent from the durable status path")
            if asyncio.run(self._drain(origin, connected=False)) != "deferred":
                raise RuntimeError("Dispatch should defer while cloud database admission is fenced")
            replay = client.post(url + "/order-intake", json=self._body(), headers=headers)
            if replay.status_code != 202 or replay.json()["acceptance_id"] != observed["acceptance_id"]:
                raise RuntimeError("Retry during the fence did not return the same acceptance ID")
        self.receipts[direction] = {"status_path": status_path, "acceptance_id": observed["acceptance_id"],
                                    "acknowledged": acknowledged}
        self.metrics[direction] = {"accepted_during_write_fence": True, "dispatch_deferred_while_fenced": True,
                                   "fenced_route_side": side, "accepted_after_ms": round((acknowledged - began) * 1000, 3),
                                   "stable_acceptance_id_on_fenced_retry": True}

    def complete(self, origin, direction, *, side):
        prior, headers = self.receipts[direction], self._headers(direction)
        if asyncio.run(self._drain(origin, connected=True)) != "confirmed":
            raise RuntimeError("The dispatcher did not resolve the order after the route was committed")
        with self._gateway(origin) as url, self._client() as client:
            stored = client.get(url + prior["status_path"], headers=headers)
            replay = client.post(url + "/order-intake", json=self._body(), headers=headers)
        observed = stored.json()
        receipt = observed["receipt"]
        if (stored.status_code != 200 or replay.status_code != 200 or replay.json() != observed
                or observed["acceptance_id"] != prior["acceptance_id"] or observed["state"] != "confirmed"
                or observed["served_by"] != side
                or not receipt_matches(receipt, self._body() | {"idempotency_key": self.key(direction)})):
            raise RuntimeError("Restarted HTTPS intake did not return the registered order receipt")
        prior["receipt"] = receipt
        self.metrics[direction].update(confirmed_after_route_change=True, confirmed_by_side=side,
            gateway_restarted_with_receipt=True, acknowledged_to_confirmed_ms=round((time.monotonic() - prior["acknowledged"]) * 1000, 3))
        return receipt

    def confirmed_order(self, direction):
        return self.receipts[direction]["receipt"]

    def measurement(self, direction):
        return dict(self.metrics[direction])
