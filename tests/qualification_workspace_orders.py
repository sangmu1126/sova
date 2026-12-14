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
from sova.qualification.postgres_orders import observe_order_snapshot


def wait_for_route_confirmation(route, database, *, timeout=6):
    """Observe the committed route even if its runtime read is briefly busy."""
    deadline = time.monotonic_ns() + timeout * 1_000_000_000
    while time.monotonic_ns() < deadline:
        observed = route.get()
        finished = time.monotonic_ns()
        if observed == database and finished < deadline:
            return finished
        time.sleep(0.02)
    raise AssertionError("The independent route readback did not confirm the expected database")


def write_gate_timing(events, owner, budget_ms, *, route_confirmed_ns):
    """Bound the direct write pause through an independent route readback on this host."""
    boundaries = (
        ("pause_admission", "apply_started"),
        ("fence_source_writes", "apply_committed"),
        ("activate_target", "apply_started"),
        ("activate_target", "apply_committed"),
        ("commit_route", "apply_committed"),
    )
    stamps = []
    for action, kind in boundaries:
        matches = [
            event["monotonic_ns"] for event in events
            if event["owner"] == owner and event["event"] == kind and event.get("action") == action
        ]
        if len(matches) != 1 or type(matches[0]) is not int:
            raise AssertionError(f"Expected one observed write gate boundary: {action or kind}")
        stamps.append(matches[0])
    if type(route_confirmed_ns) is not int or stamps != sorted(stamps) or route_confirmed_ns < stamps[-1]:
        raise AssertionError("Out-of-order write gate observations")
    pause_started, fence_committed, activation_started, _, route_committed = stamps
    lower = activation_started - fence_committed
    upper = route_confirmed_ns - pause_started
    budget_ns = budget_ms * 1_000_000
    if lower > budget_ns:
        result = "exceeded"
    elif upper <= budget_ns:
        result = "within"
    else:
        result = "indeterminate"
    return {
        "fence_ack_to_activation_start_ms": round(lower / 1_000_000, 3),
        "complete_route_upper_bound_ms": round(upper / 1_000_000, 3),
        "confirmation": "independent_route_readback",
        "route_effect_committed_ms": round((route_committed - pause_started) / 1_000_000, 3),
        "example_write_pause_budget_ms": budget_ms,
        "budget_result": result,
        "fixture_checkpoint_included": True,
        "operational_qualification": False,
    }


class FencedOrder:
    def __init__(self, business, origin, entry, trust, client, headers, dispatcher, service_token,
                 *, amount="27.05"):
        self.business, self.client, self.headers = business, client, headers
        self.origin, self.entry, self.trust = origin, entry, trust
        self.dispatcher, self.service_token = dispatcher, service_token
        self.payload = {"customer": headers["x-order-customer"], "amount": amount}
        self.acceptance = None
        self.submitted_at = None
        self.acceptance_ms = None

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

    def accept(self):
        self.submitted_at = time.monotonic()
        accepted = self.submit()
        assert accepted.status_code == 202
        self.acceptance_ms = round((time.monotonic() - self.submitted_at) * 1000, 3)
        receipt = accepted.json()
        assert receipt["state"] == "accepted" and "receipt" not in receipt
        self.acceptance = "/order-intake/" + receipt["acceptance_id"]
        assert accepted.headers["location"] == self.acceptance
        return receipt

    def accept_while_fenced(self):
        accepted = self.accept()
        assert asyncio.run(self.tick()) == "deferred"
        assert self.status() == accepted
        assert self.rows("src") == self.rows("tgt") == []

    def accept_batch_while_fenced(self):
        self.accept_while_fenced()
        additional = tuple(self.next_order(f"fenced-batch-{number}", f"27.{number:02d}") for number in range(1, 8))
        for order in additional:
            order.accept()
        orders = (self, *additional)
        snapshot = {
            "scope": {"tenant_id": self.headers["x-qualification-tenant"], "run_id": self.headers["x-qualification-run"]},
            "requests": [
                {"customer": order.payload["customer"], "idempotency_key": order.headers["idempotency-key"]}
                for order in orders
            ],
        }
        assert self.batch_rows(snapshot, "src") == self.batch_rows(snapshot, "tgt") == []
        return orders, snapshot

    def batch_rows(self, snapshot, side):
        return observe_order_snapshot(snapshot, lambda: self.business["connect"](self.business["names"][side]))["orders"]

    def confirm_batch_on_target(self, orders, snapshot):
        by_id = {order.acceptance.rsplit("/", 1)[-1]: order for order in orders}
        assert len(by_id) == len(orders)
        settled_at, receipts = {}, {}
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            outcome = asyncio.run(self.tick())
            assert outcome in (None, "confirmed")
            response = self.client.post(
                f"{self.entry}/order-intake/status", headers=self.headers, json={"acceptance_ids": list(by_id)},
            )
            assert response.status_code == 200
            observed = time.monotonic()
            rows = response.json()["orders"]
            assert {row["acceptance_id"] for row in rows} == set(by_id) and len(rows) == len(by_id)
            for row in rows:
                acceptance = row["acceptance_id"]
                assert row["state"] in ("accepted", "confirmed")
                if row["state"] == "confirmed":
                    assert row["served_by"] == "target"
                    assert row["receipt"]["amount"] == by_id[acceptance].payload["amount"]
                    settled_at.setdefault(acceptance, observed)
                    receipts[acceptance] = row
            if len(receipts) == len(by_id):
                break
            if outcome is None:
                time.sleep(0.1)
        assert len(receipts) == len(by_id), "Accepted writes did not all settle before the bounded observer stopped"
        original = self.acceptance.rsplit("/", 1)[-1]
        replay = self.submit()
        assert replay.status_code == 200 and replay.json() == receipts[original]
        assert self.batch_rows(snapshot, "src") == []
        expected = {
            order.headers["idempotency-key"]: (receipts[key]["receipt"]["order_id"], order.payload["amount"])
            for key, order in by_id.items()
        }
        actual = self.batch_rows(snapshot, "tgt")
        assert len(actual) == len(orders)
        assert all(row["customer"] == self.payload["customer"] and row["result"] == "confirmed"
                   and row["work_items"] == row["done_items"] == 1 for row in actual)
        assert {row["idempotency_key"]: (row["order_id"], row["amount"]) for row in actual} == expected
        return {
            "accepted_http_status": 202,
            "first_attempt_accepted": len(by_id),
            "confirmed": len(receipts),
            "matching_target_receipts_and_effects": len(actual),
            "maximum_admission_ms": max(order.acceptance_ms for order in orders),
            "maximum_offer_to_confirmation_ms": round(max(
                (settled_at[key] - order.submitted_at) * 1000 for key, order in by_id.items()
            ), 3),
            "operational_qualification": False,
        }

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
