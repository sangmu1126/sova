"""Bearer tokens from the organisation's OIDC provider, turned into principals.

Every request carries an access token issued by the configured issuer. It is
accepted only if its RS256 signature verifies against a key the issuer
publishes (JWKS, cached for at most ``refresh_interval``), it names this service as audience, and it is
inside its lifetime (bounded clock skew). The principal is the token's
``sub``; its tenant and roles come from claims the provider is configured to
issue (``tenant_claim``, and roles as ``<role_prefix><role>`` in
``roles_claim``, e.g. realm roles ``sova:planner``). Anything else, an
unknown role included, grants nothing.
"""

import base64
import json
import math
import re
import threading
import time
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

from sova.adapters.oidc_signing_keys import rs256_keys
from sova.domain.contracts import ContractError
from sova.service.control_plane import Principal, Role

SKEW = 60
_MAX_JWKS_BYTES = 262_144
_JWT_SEGMENT = re.compile(r"[A-Za-z0-9_-]+")


def fetch_jwks_document(url):
    import httpx

    deadline = time.monotonic() + 5.0
    try:
        with httpx.stream("GET", url, timeout=5.0, follow_redirects=False,
                          headers={"Accept": "application/json", "Accept-Encoding": "identity"}) as response:
            response.raise_for_status()
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise ValueError("Unsupported key set encoding")
            body = bytearray()
            for chunk in response.iter_bytes():
                if len(body) + len(chunk) > _MAX_JWKS_BYTES or time.monotonic() >= deadline:
                    raise ValueError("Key set outside response limits")
                body.extend(chunk)
            if time.monotonic() >= deadline:
                raise ValueError("Key set outside response deadline")
            return json.loads(body, object_pairs_hook=_unique_members)
    except (httpx.HTTPError, ValueError, RecursionError):
        raise AuthenticationUnavailable("Identity provider unavailable") from None


def oidc_url(value):
    if not isinstance(value,str):
        return False
    try:
        parsed=urlsplit(value)
        return (bool(parsed.hostname) and parsed.username is None and parsed.password is None
            and not parsed.query and not parsed.fragment and not any(c.isspace() for c in value)
            and (parsed.scheme=="https" or (parsed.scheme=="http" and parsed.hostname=="127.0.0.1")))
    except ValueError:
        return False


class Unauthenticated(ContractError):
    pass


class AuthenticationUnavailable(ContractError):
    """No new principal can be verified while its configured provider fails."""


def _b64(part):
    if not _JWT_SEGMENT.fullmatch(part):
        raise ValueError("Invalid JWT encoding")
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _unique_members(members):
    result = dict(members)
    if len(result) != len(members):
        raise ValueError("Duplicate JWT member")
    return result


def _claim(claims, path):
    value = claims
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


class BearerAuthenticator:
    def __init__(self, *, issuer, audience, fetch_jwks, tenant_claim="sova_tenant",
                 roles_claim="realm_access.roles", role_prefix="sova:",
                 refresh_interval=60.0, clock=time.time, cache_clock=time.monotonic):
        if not oidc_url(issuer):
            raise ContractError("An HTTPS issuer is required")
        if (type(refresh_interval) not in (int, float) or not math.isfinite(refresh_interval)
                or not 0 < refresh_interval <= 300):
            raise ContractError("Issuer key cache must last at most five minutes")
        self.issuer, self.audience, self.fetch_jwks = issuer, audience, fetch_jwks
        self.tenant_claim, self.roles_claim, self.role_prefix = (
            tenant_claim, roles_claim, role_prefix)
        self.refresh_interval, self.clock, self.cache_clock = refresh_interval, clock, cache_clock
        self._keys, self._expires, self._retry_after = {}, float("-inf"), float("-inf")
        self._lock = threading.Lock()

    def _key(self, kid):
        with self._lock:
            # A known key must expire too: otherwise withdrawing it at the IdP
            # would never be observed by a long-lived API process.
            now = self.cache_clock()
            if now >= self._expires:
                if now < self._retry_after:
                    raise AuthenticationUnavailable("Identity provider unavailable")
                try:
                    self._keys = rs256_keys(self.fetch_jwks())
                except ContractError:
                    self._keys = {}
                    self._retry_after = self.cache_clock() + min(1.0, self.refresh_interval)
                    raise AuthenticationUnavailable("Identity provider unavailable") from None
                self._expires = now + self.refresh_interval
            return self._keys.get(kid)

    def __call__(self, authorization):
        if not isinstance(authorization, str) or not authorization.startswith("Bearer "):
            raise Unauthenticated("A bearer token is required")
        token = authorization[len("Bearer "):].strip()
        if len(token) > 32768:
            raise Unauthenticated("Token exceeds the accepted size")
        try:
            header_b64, payload_b64, signature_b64 = token.split(".")
            header = json.loads(_b64(header_b64), object_pairs_hook=_unique_members)
            claims = json.loads(_b64(payload_b64), object_pairs_hook=_unique_members)
            signature = _b64(signature_b64)
        except (ValueError, RecursionError):
            raise Unauthenticated("Malformed token") from None
        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise Unauthenticated("Token header and claims must be objects")
        if (header.get("alg") != "RS256" or not isinstance(header.get("kid"), str)
                or not 1 <= len(header["kid"]) <= 512 or not header["kid"].isprintable() or "crit" in header):
            raise Unauthenticated("Only RS256 tokens with a key ID are accepted")
        key = self._key(header["kid"])
        if key is None:
            raise Unauthenticated("The token's key is not published by the issuer")
        try:
            key.verify(signature, f"{header_b64}.{payload_b64}".encode(), padding.PKCS1v15(),
                       hashes.SHA256())
        except InvalidSignature:
            raise Unauthenticated("The token's signature does not verify") from None
        audience = claims.get("aud")
        audience = [audience] if isinstance(audience, str) else audience
        if (not isinstance(audience, list) or not audience
                or not all(type(value) is str for value in audience)):
            raise Unauthenticated("The token names no valid audience")
        if claims.get("iss") != self.issuer or self.audience not in audience:
            raise Unauthenticated("The token was issued by or for someone else")
        now, expires, issued = self.clock(), claims.get("exp"), claims.get("iat")
        not_before = claims.get("nbf", issued)
        if (type(expires) is not int or type(issued) is not int or type(not_before) is not int
                or expires <= issued or expires <= now - SKEW
                or issued > now + SKEW or not_before > now + SKEW):
            raise Unauthenticated("The token is outside its lifetime")
        tenant = claims.get(self.tenant_claim)
        granted = _claim(claims, self.roles_claim)
        if not isinstance(granted, list) or not all(type(role) is str for role in granted):
            raise Unauthenticated("The token names no valid role array")
        roles = frozenset(Role(r[len(self.role_prefix):]) for r in granted
                          if isinstance(r, str) and r.startswith(self.role_prefix)
                          and r[len(self.role_prefix):] in {x.value for x in Role})
        try:
            return Principal(claims.get("sub"), tenant, roles)
        except ContractError:
            raise Unauthenticated("The token names no valid subject or tenant") from None
