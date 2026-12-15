"""Read bounded OIDC metadata and decode public RS256 keys."""

import base64
import json
import re
import time

from cryptography.hazmat.primitives.asymmetric import rsa

from sova.domain.contracts import ContractError

_BASE64URL = re.compile(r"[A-Za-z0-9_-]+")
_MAX_METADATA_BYTES = 262_144


def unique_json_members(members):
    result = dict(members)
    if len(result) != len(members):
        raise ValueError("Duplicate JSON member")
    return result


def read_issuer_json(http, url, *, timeout):
    deadline = time.monotonic() + timeout
    try:
        with http.stream("GET", url, follow_redirects=False,
                         headers={"Accept": "application/json", "Accept-Encoding": "identity"}) as response:
            response.raise_for_status()
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise ValueError("Unsupported metadata encoding")
            body = bytearray()
            for chunk in response.iter_bytes():
                if len(body) + len(chunk) > _MAX_METADATA_BYTES or time.monotonic() >= deadline:
                    raise ValueError("Issuer metadata outside response limits")
                body.extend(chunk)
            if time.monotonic() >= deadline:
                raise ValueError("Issuer metadata outside response deadline")
            return json.loads(body, object_pairs_hook=unique_json_members)
    except (ValueError, RecursionError):
        raise ContractError("Issuer metadata unavailable or invalid") from None


def _uint(encoded, limit):
    if type(encoded) is not str or not 1 <= len(encoded) <= limit or not _BASE64URL.fullmatch(encoded):
        raise ValueError("Invalid public integer")
    raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    if not raw or raw[0] == 0 or base64.urlsafe_b64encode(raw).decode().rstrip("=") != encoded:
        raise ValueError("Noncanonical public integer")
    return int.from_bytes(raw, "big")


def rs256_keys(document):
    """Return the issuer's distinct, eligible RS256 verification keys."""
    rows = document.get("keys") if type(document) is dict else None
    if type(rows) is not list or len(rows) > 64 or any(type(row) is not dict for row in rows):
        raise ContractError("Invalid issuer key set")
    keys = {}
    for row in rows:
        if row.get("kty") != "RSA" or row.get("alg", "RS256") != "RS256" or row.get("use", "sig") != "sig":
            continue
        operations = row.get("key_ops", ["verify"])
        if (type(operations) is not list or not 1 <= len(operations) <= 2
                or any(op not in ("sign", "verify") for op in operations)):
            raise ContractError("Invalid issuer key operations")
        if "verify" not in operations:
            continue
        if len(set(operations)) != len(operations):
            raise ContractError("Duplicate issuer key operation")
        kid = row.get("kid")
        if kid is None:
            continue
        if type(kid) is not str or not 1 <= len(kid) <= 512 or not kid.isprintable() or kid in keys:
            raise ContractError("Invalid or ambiguous issuer key identifier")
        try:
            n, e = _uint(row.get("n"), 1366), _uint(row.get("e"), 6)
            if not 2048 <= n.bit_length() <= 8192:
                raise ValueError("RSA key outside the accepted size")
            keys[kid] = rsa.RSAPublicNumbers(e, n).public_key()
        except ValueError:
            raise ContractError("Invalid issuer verification key") from None
    return keys
