"""Deliver an already sealed telemetry observation to one enrolled HTTPS API."""

import asyncio
from hashlib import sha256
from pathlib import Path
import re
from urllib.parse import quote

import httpx

from sova.adapters.kubernetes.https import private_text
from sova.adapters.otel_collector import _require_backend
from sova.adapters.private_https import address_origin, checked_private_address, registered_tls
from sova.domain.contracts import ContractError, canonical_json, digest, utc
from sova.domain.json_documents import json_document
from sova.domain.migration_program import matches_program_observation
from sova.domain.telemetry_window import OBLIGATION, VERIFIER


def read_delivery(path, expected_digest, program):
    raw = private_text(path, limit=8192)
    if sha256(raw.encode()).hexdigest() != digest(expected_digest):
        raise ContractError("Publication profile differs from its pin")
    entry = json_document(raw, 8192)
    if (type(entry) is not dict or set(entry) != {
        "origin", "network_address", "ca_file", "ca_sha256", "bearer_token_file", "program_sha256",
    } or entry["program_sha256"] != program.fingerprint
            or any(type(entry[path]) is not str or not Path(entry[path]).is_absolute()
                   for path in ("ca_file", "bearer_token_file"))):
        raise ContractError("Publication requires an exact profile for this program")
    origin = _require_backend(entry["origin"])
    if origin.path or not origin.netloc.isascii() or "%" in origin.hostname:
        raise ContractError("An exact private HTTPS publication origin is required")
    address = checked_private_address(origin.hostname, entry["network_address"])
    scope = program.target_scope
    segments = (scope.tenant_id, scope.application_id)
    if any("/" in value or "\\" in value or value in (".", "..") for value in segments):
        raise ContractError("The enrolled scope cannot identify an API path")
    tenant, application = (quote(value, safe="") for value in segments)
    endpoint = f"{address_origin(origin, address)}/v1/tenants/{tenant}/applications/{application}/migration-observations"
    tls = registered_tls(entry["ca_file"], digest(entry["ca_sha256"]))
    return endpoint, origin.netloc, origin.hostname, tls, entry["bearer_token_file"]


def publish_telemetry(delivery, program, run, signed, *, clock):
    from sova.adapters.signed_evidence_codec import decode_envelope

    if type(signed) is not dict or set(signed) != {"artifact", "envelope"}:
        raise ContractError("One sealed window observation is required")
    envelope, artifact = decode_envelope(signed["envelope"]), signed["artifact"]
    record = envelope.evidence
    if (record.scope != program.target_scope or record.obligation_id != OBLIGATION or record.verifier_version != VERIFIER
            or envelope.issuer_id != dict(program.verifier_issuers).get(VERIFIER)
            or not matches_program_observation(artifact, program.fingerprint, program.service_contract_digest,
                                               OBLIGATION, run=run)
            or record.artifact_digest != sha256(canonical_json(artifact, limit=65536).encode()).hexdigest()):
        raise ContractError("The sealed window must belong to this program and verifier")
    now = utc(clock())
    if not program.issued_at <= record.observed_at <= now < record.valid_until <= program.valid_until:
        raise ContractError("The sealed window is outside its publication lifetime")
    endpoint, host, name, tls, token_file = delivery
    token = private_text(token_file, limit=16384).strip()
    if not re.fullmatch(r"[A-Za-z0-9._~-]+", token):
        raise ContractError("A current API bearer token is required")
    budget = min(4, (record.valid_until - utc(clock())).total_seconds())
    if budget <= 0:
        raise ContractError("The sealed window expired before publication")
    expected = {"evidence_id": record.evidence_id, "artifact_sha256": record.artifact_digest,
                "program_sha256": program.fingerprint, "authorizes_execution": False}

    async def send():
        headers = {"authorization": "Bearer " + token, "host": host, "accept-encoding": "identity"}
        async with asyncio.timeout(budget), httpx.AsyncClient(verify=tls, trust_env=False, follow_redirects=False) as client:
            async with client.stream("POST", endpoint, json=signed, headers=headers,
                                     extensions={"sni_hostname": name}) as response:
                if response.status_code != 201 or response.headers.get("content-encoding", "identity") != "identity":
                    raise ContractError("The API did not acknowledge the sealed window")
                body = bytearray()
                async for chunk in response.aiter_raw(chunk_size=1024):
                    body.extend(chunk)
                    if len(body) > 2048:
                        raise ContractError("Publication receipt exceeds its limit")
        return json_document(body.decode(), 2048)

    try:
        receipt = asyncio.run(send())
    except (TimeoutError, httpx.HTTPError, UnicodeError) as error:
        raise ContractError("Publication receipt unavailable") from error
    if type(receipt) is not dict or receipt != expected or receipt["authorizes_execution"] is not False or utc(clock()) >= record.valid_until:
        raise ContractError("The API receipt differs from the current sealed window")
    return expected | {"published": True, "result": record.result.value, "valid_until": record.valid_until.isoformat()}
