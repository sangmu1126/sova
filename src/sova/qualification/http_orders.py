"""Fixed-origin order requests, journalled before each real HTTP transmission."""

import asyncio
import ipaddress
from urllib.parse import urlsplit

import httpx

from sova.domain.json_documents import json_document
from sova.qualification.requests import REQUEST_BODY_SENT_EVENTS, OrderIntent, measured_receipt, receipt_matches


def fixed_origin(origin):
    url = urlsplit(origin)
    if (url.scheme not in ("https", "http") or not url.hostname or url.username
            or url.password or url.query or url.fragment or url.path not in ("", "/")):
        raise ValueError("A fixed HTTP origin without credentials is required")
    if url.scheme == "http":
        try:
            loopback = ipaddress.ip_address(url.hostname).is_loopback
        except ValueError:
            loopback = url.hostname == "localhost"
        if not loopback:
            raise ValueError("Plain HTTP is allowed only for loopback tests")
    return origin.rstrip("/")


async def _read_order_response(response):
    side = response.headers.get("x-sova-side")
    side = side if side in ("source", "target") else None
    if response.status_code not in (200, 201):
        return response.status_code, side, None, response.headers.get("retry-after")
    if response.headers.get("content-encoding", "identity") != "identity":
        return 500, None, None, None
    body = bytearray()
    async for chunk in response.aiter_bytes(chunk_size=4096):
        body.extend(chunk)
        if len(body) > 4096:
            return 500, None, None, None
    return response.status_code, side, json_document(body.decode(), 4096), None


async def order_response(client, origin, *, bearer_token, tenant, run, intent, method, timeout):
    headers = {
        "authorization": "Bearer " + bearer_token,
        "x-qualification-tenant": tenant, "x-qualification-run": run,
        "idempotency-key": intent.idempotency_key, "accept-encoding": "identity",
    }
    key = {"customer": intent.customer, "idempotency_key": intent.idempotency_key}
    inputs = {"params": key} if method == "GET" else {
        "json": {"customer": intent.customer, "amount": intent.amount},
    }
    loop = asyncio.get_running_loop()
    deadline = None
    try:
        async with asyncio.timeout(timeout) as budget:
            deadline = budget.when()
            async with client.stream(
                method, origin + "/orders", timeout=timeout, headers=headers, **inputs,
            ) as response:
                observed = await _read_order_response(response)
            # A ready response can resume before the expired timeout callback.
            if deadline is not None and loop.time() >= deadline:
                raise TimeoutError
            return observed
    except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError, TimeoutError):
        return 503, None, None, None
    except (ValueError, TypeError):
        # A malformed response can fail parsing before the check above.
        if deadline is not None and loop.time() >= deadline:
            return 503, None, None, None
        return 500, None, None, None



def _intake_receipt(body, intent, status, kind, headers, requested_acceptance):
    if type(body) is not dict:
        return None
    identity = {"acceptance_id", "customer", "idempotency_key", "state"}
    expected = identity | {"expires_at"}
    if body.get("state") == "confirmed":
        expected |= {"receipt", "served_by"}
        identity.add("receipt")
        if body.get("served_by") not in ("source", "target"):
            return None
    if set(body) != expected or type(body["expires_at"]) is not str:
        return None
    receipt = {key: body[key] for key in identity}
    expected_order = {"customer": intent.customer, "idempotency_key": intent.idempotency_key, "amount": intent.amount}
    bound = measured_receipt(receipt, expected_order, kind=kind, status=status)
    if bound is None:
        return None
    acceptance, _ = bound
    if kind == "submit" and headers.get_list("location") != ["/order-intake/" + acceptance]:
        return None
    if kind == "lookup" and acceptance != requested_acceptance:
        return None
    return receipt


class OrderHttpClient:
    def __init__(self, origin, *, bearer_token, journal, timeout=5, client=None, durable_intake=False):
        self.origin = fixed_origin(origin)
        if not isinstance(bearer_token, str) or not bearer_token or any(
                c.isspace() for c in bearer_token):
            raise ValueError("A bearer token is required")
        if type(timeout) not in (int, float) or not 0 < timeout <= 60:
            raise ValueError("A bounded request timeout is required")
        if type(durable_intake) is not bool:
            raise ValueError("An explicit intake mode is required")
        self.journal = journal
        self.token = bearer_token
        self.durable_intake = durable_intake
        self._owned = client is None
        self.client = client or httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False)

    def close(self):
        if self._owned:
            self.client.close()

    def submit(self, intent):
        return self._request(intent, "submit")

    def lookup(self, intent):
        return self._request(intent, "lookup")

    def _request(self, intent, kind):
        if not isinstance(intent, OrderIntent):
            raise ValueError("A typed order intent is required")
        self.journal.request(intent)
        acceptance = self.journal.intake_acceptance(intent.request_id) if self.durable_intake and kind == "lookup" else None
        attempt = self.journal.begin(intent.request_id, kind=kind)
        headers = {"authorization": "Bearer " + self.token,
                   "x-qualification-tenant": self.journal.scope["tenant_id"],
                   "x-qualification-run": self.journal.scope["run_id"],
                   "idempotency-key": intent.idempotency_key, "accept-encoding": "identity"}
        sent_ns = None

        def trace(event, _details):
            nonlocal sent_ns
            if event in REQUEST_BODY_SENT_EVENTS and sent_ns is None:
                sent_ns = self.journal.upload_timestamp()

        try:
            kwargs = {"json": {"customer": intent.customer, "amount": intent.amount}} if kind == "submit" else {
                "params": {"customer": intent.customer, "idempotency_key": intent.idempotency_key}}
            path = "/orders"
            if self.durable_intake:
                headers["x-order-customer"] = intent.customer
                path = "/order-intake" if acceptance is None else "/order-intake/" + acceptance
                if kind == "lookup":
                    kwargs = {}
            if self.journal.captures_uploads and kind == "submit":
                kwargs["extensions"] = {"trace": trace}
            with self.client.stream("POST" if kind == "submit" else "GET", self.origin + path,
                                    headers=headers, follow_redirects=False, **kwargs) as response:
                data = bytearray()
                for chunk in response.iter_bytes(chunk_size=4096):
                    data.extend(chunk)
                    if len(data) > 16384:
                        break
                receipt = None
                error = None
                if 200 <= response.status_code < 300:
                    try:
                        parsed = (json_document(data.decode(), 16384) if len(data) <= 16384
                                  and response.headers.get("content-encoding", "identity") == "identity" else None)
                    except (ValueError, UnicodeError):
                        parsed = None
                    if self.durable_intake:
                        receipt = _intake_receipt(parsed, intent, response.status_code, kind, response.headers, acceptance)
                    elif response.status_code in (200, 201) and receipt_matches(parsed, {
                        "customer": intent.customer, "idempotency_key": intent.idempotency_key, "amount": intent.amount,
                    }):
                        receipt = parsed
                    if receipt is None:
                        error = "invalid_receipt"
                status = response.status_code
        except httpx.HTTPError:
            # Do not put tokens, URLs, response bodies or provider errors in the journal.
            self.journal.finish(attempt, error="transport_error", upload_sent_ns=sent_ns)
            return None
        self.journal.finish(attempt, status=status, error=error, receipt=receipt, upload_sent_ns=sent_ns)
        return status
