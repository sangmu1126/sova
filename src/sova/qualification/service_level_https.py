"""Independent HTTPS readback for one pinned business canary."""

import asyncio
from hashlib import sha256
import re
from urllib.parse import urlsplit

import httpx

from sova.domain.contracts import ContractError, digest
from sova.domain.json_documents import json_document
from sova.domain.post_change_slo import CONCURRENCY_FIELD
from sova.qualification.service_level import MAX_REPORT_REQUESTS, measure_parallel_window, measure_request_window


def read_probe(raw, policy, *, requests):
    if sha256(raw).hexdigest() != policy["probe_sha256"]:
        raise ContractError("HTTPS probe differs from the registered digest")
    probe = json_document(raw.decode(), 8192)
    if (type(probe) is not dict or set(probe) != {
        "schema_version", "url", "auth", "ca_sha256", "timeout_ms", "response_sha256",
    } or type(probe["schema_version"]) is not int or probe["schema_version"] != 1):
        raise ContractError("Exact HTTPS probe registration required")
    origin = probe["url"]
    if (type(origin) is not str or not origin.isascii() or len(origin) > 2048
            or any(ord(character) < 33 or ord(character) == 127 for character in origin)
            or "\\" in origin):
        raise ContractError("A fixed HTTPS canary URL is required")
    parsed = urlsplit(origin)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment or not parsed.path
            or (parsed.port is not None and parsed.port < 1)):
        raise ContractError("A fixed HTTPS canary URL is required")
    if probe["auth"] not in ("none", "bearer"):
        raise ContractError("Registered probe authentication is invalid")
    digest(probe["ca_sha256"])
    expected = probe["response_sha256"]
    if type(expected) is not dict or set(expected) != {"source", "target"}:
        raise ContractError("Both probe response digests are required")
    for value in expected.values():
        digest(value)
    if (type(requests) is not int or not policy["minimum_requests"] <= requests <= MAX_REPORT_REQUESTS
            or type(probe["timeout_ms"]) is not int
            or not 1 <= probe["timeout_ms"] <= 30_000
            or probe["timeout_ms"] * requests >= policy["window_seconds"] * 1000 * policy.get(CONCURRENCY_FIELD, 1)):
        raise ContractError("HTTPS probe timeout must fit the scheduled request rate and registered concurrency")
    return probe


async def _get_and_verify(client, url, *, headers, expected_environment, expected_digest, timeout):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    try:
        async with asyncio.timeout_at(deadline):
            async with client.stream("GET", url, headers=headers, timeout=timeout) as response:
                if (response.status_code != 200
                        or response.headers.get_list("x-sova-environment") != [expected_environment]
                        or response.headers.get_list("content-encoding") not in ([], ["identity"])):
                    return False
                hashed, length = sha256(), 0
                async for chunk in response.aiter_raw(chunk_size=4096):
                    length += len(chunk)
                    if length > 65536:
                        return False
                    hashed.update(chunk)
                matches = length > 0 and hashed.hexdigest() == expected_digest
        return matches and loop.time() < deadline
    except (httpx.HTTPError, TimeoutError):
        return False


def measure_https_window(reference, scope, policy, *, probe, side, requests, tls, token):
    headers = {"accept-encoding": "identity", "cache-control": "no-store"}
    if probe["auth"] == "bearer":
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,2048}", token):
            raise ContractError("A scoped bearer token file is required by the registered probe")
        headers["authorization"] = "Bearer " + token
    elif token is not None:
        raise ContractError("The registered probe does not accept authentication")
    concurrency = policy.get(CONCURRENCY_FIELD, 1)
    with asyncio.Runner() as runner:
        client = httpx.AsyncClient(verify=tls, trust_env=False, follow_redirects=False,
                                  limits=httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency))
        try:
            def probe_once():
                return _get_and_verify(
                    client, probe["url"], headers=headers, expected_environment=scope.environment_id,
                    expected_digest=probe["response_sha256"][side], timeout=probe["timeout_ms"] / 1000,
                )

            if concurrency > 1:
                return runner.run(measure_parallel_window(reference, scope, policy, requests=requests, probe=probe_once))
            return measure_request_window(reference, scope, policy, requests=requests, probe=lambda: runner.run(probe_once()))
        finally:
            runner.run(client.aclose())
