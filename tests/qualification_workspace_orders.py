"""Bind real durable HTTPS order intake to the browser-initiated move."""

import asyncio
from contextlib import contextmanager, nullcontext
from decimal import Decimal
import ssl
import time
from uuid import uuid4

import httpx

from qualification_orders import application, serve
from test_order_intake import tls_material

from sova.qualification.order_gateway import order_gateway
from sova.qualification.order_intake_worker import OrderIntakeDispatcher


class FencedOrder:
    def __init__(self, business, origin, entry, trust, client, headers, dispatcher, service_token,
                 *, amount="27.05"):
        self.business, self.client, self.headers = business, client, headers
        self.origin, self.entry, self.trust = origin, entry, trust
        self.dispatcher, self.service_token = dispatcher, service_token
        self.payload = {"customer": headers["x-order-customer"], "amount": amount}
        self.acceptance = None

    def next_order(self, key, amount):
        return FencedOrder(
            self.business, self.origin, self.entry, self.trust, self.client,
            self.headers | {"idempotency-key": key}, self.dispatcher, self.service_token, amount=amount,
        )

    async def tick(self):
        async with httpx.AsyncClient(verify=self.trust, trust_env=False, timeout=5) as client:
            return await OrderIntakeDispatcher(
                self.dispatcher, self.origin, bearer_token=self.service_token, client=client,
            ).tick()

    def submit(self):
        return self.client.post(f"{self.entry}/order-intake", headers=self.headers, json=self.payload)

    def status(self):
        response = self.client.get(self.entry + self.acceptance, headers=self.headers)
        assert response.status_code == 200
        return response.json()

    def accept_while_fenced(self):
        accepted = self.submit()
        assert accepted.status_code == 202 and accepted.json()["state"] == "accepted"
        assert "receipt" not in accepted.json()
        self.acceptance = "/order-intake/" + accepted.json()["acceptance_id"]
        assert accepted.headers["location"] == self.acceptance
        assert asyncio.run(self.tick()) == "deferred"
        assert self.status() == accepted.json()
        assert self.rows("src") == self.rows("tgt") == []

    def rows(self, side):
        with self.business["connect"](self.business["names"][side]) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            return conn.execute(
                "SELECT o.id, o.amount, r.result FROM orders o "
                "JOIN idempotency_results r USING(customer,idempotency_key) "
                "WHERE o.customer=%s AND o.idempotency_key=%s",
                (self.payload["customer"], self.headers["idempotency-key"]),
            ).fetchall()

    def confirm_on(self, side):
        assert side in ("source", "target")
        current, other = ("src", "tgt") if side == "source" else ("tgt", "src")
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = asyncio.run(self.tick())
            if result == "confirmed":
                break
            assert result is None
            time.sleep(0.1)
        confirmed = self.status()
        assert confirmed["state"] == "confirmed" and confirmed["served_by"] == side
        assert confirmed["receipt"]["amount"] == self.payload["amount"]
        assert self.rows(other) == []
        self.assert_database_receipt(current, confirmed)
        replay = self.submit()
        assert replay.status_code == 200 and replay.json() == confirmed
        self.assert_database_receipt(current, confirmed)

    def assert_database_receipt(self, side, status):
        assert self.rows(side) == [(status["receipt"]["order_id"], Decimal(self.payload["amount"]), "confirmed")]

    def assert_returned_order(self):
        confirmed = self.status()
        response = self.client.get(
            self.entry + "/orders", headers=self.headers,
            params={"customer": self.payload["customer"], "idempotency_key": self.headers["idempotency-key"]},
        )
        assert response.status_code == 200 and response.headers["x-sova-side"] == "source"
        assert response.json() == confirmed["receipt"]
        self.assert_database_receipt("src", confirmed)


@contextmanager
def fenced_order_probe(handoff, journal, intake_roles, tmp_path, *, service_token):
    scope = journal.scope
    tenant, run = scope["tenant_id"], scope["run_id"]
    intake, _ = intake_roles(tenant, run)
    dispatcher, _ = intake_roles(tenant, run, dispatch=True)
    requester = uuid4().hex
    tls_dir = tmp_path / "durable-https"
    tls_dir.mkdir(mode=0o700)
    ca, cert, key = tls_material(tls_dir)
    trust = ssl.create_default_context(cafile=ca)
    business = handoff.business
    sides = {business["names"]["src"]: "source", business["names"]["tgt"]: "target"}
    headers = {"authorization": "Bearer " + requester, "x-qualification-tenant": tenant,
               "x-qualification-run": run, "idempotency-key": "accepted-while-fenced",
               "x-order-customer": "ui-durable-customer"}
    edge = getattr(handoff, "workspace_edge", None)
    if edge:
        upstream = nullcontext(edge.origin)
        upstream_ca = str(edge.ca)
    else:
        backend = application(business, handoff.route, scope, service_token, database_sides=sides)
        upstream = serve(backend, certificate=cert, key=key)
        upstream_ca = ca
    with upstream as origin:
        gateway = order_gateway(origin, ca_file=upstream_ca, bearer_token=service_token, tenant=tenant, run=run,
                                client_token=requester, intake=intake, client_customer=headers["x-order-customer"])
        with (serve(gateway, certificate=cert, key=key, lifespan=True) as entry,
              httpx.Client(verify=trust, trust_env=False, timeout=5) as client):
            yield FencedOrder(business, origin, entry, ssl.create_default_context(cafile=upstream_ca),
                              client, headers, dispatcher, service_token)
