"""Independent OIDC probes for identity obligations (Part II §9).

The probes sign in for real at an issuer's token endpoint and verify what
comes back the way a relying party must: the ID token's RS256 signature
against the issuer's published keys, its issuer, audience and lifetime.
Nothing here trusts the migration adapter's view of the target. Each probe
returns ``(passed, observation)``; the observation carries no token, password
or secret, only what was decided and why, so a signed evidence record can be
taken over it.

The sign-in uses the resource-owner password grant of a test client, which a
production identity provider should not enable for real users; it is how a
synthetic test account proves the flow end to end.
"""

import base64
import json
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
import httpx

from sova.adapters.oidc_signing_keys import read_issuer_json, rs256_keys, unique_json_members
from sova.domain.contracts import ContractError

_SKEW = 60  # seconds of clock difference tolerated on iat/exp
_GRANT_REFUSED = "invalid_grant"
_CLIENT_ERROR_CODES = frozenset({
    "invalid_request", "invalid_client", _GRANT_REFUSED,
    "unauthorized_client", "unsupported_grant_type", "invalid_scope",
})


def _b64(segment):
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


def _grant_url(value):
    if type(value) is not str:
        return None
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL:
        return None
    if (not url.host or url.userinfo or url.query or url.fragment or b"%" in url.raw_path
            or not (url.scheme == "https" or (url.scheme == "http" and url.host in {"127.0.0.1", "localhost", "::1"}))):
        return None
    return url


def _within_issuer(endpoint, issuer):
    return (endpoint is not None and (endpoint.scheme, endpoint.host, endpoint.port)
            == (issuer.scheme, issuer.host, issuer.port)
            and endpoint.raw_path.startswith(issuer.raw_path.rstrip(b"/") + b"/"))


class OidcProbes:
    def __init__(self, *, client_id, timeout=10.0, clock=time.time, transport=None, trusted_audiences=(),
                 trusted_key_urls=None):
        if (type(trusted_audiences) is not tuple or len(trusted_audiences) > 16
                or any(type(value) is not str or not 1 <= len(value) <= 255
                       for value in (client_id, *trusted_audiences))):
            raise ContractError("Expected a registered client and bounded trusted audiences")
        if trusted_key_urls is None:
            trusted_key_urls = {}
        if type(trusted_key_urls) is not dict or len(trusted_key_urls) > 16:
            raise ContractError("Expected bounded issuer key endpoint pins")
        self.trusted_key_urls = {}
        for name, key_url in trusted_key_urls.items():
            parsed = _grant_url(key_url)
            if _grant_url(name) is None or parsed is None or parsed.scheme != "https":
                raise ContractError("Expected a pinned HTTPS issuer key endpoint")
            self.trusted_key_urls[name] = parsed
        self.client_id, self.timeout, self.clock = client_id, timeout, clock
        self.trusted_audiences = frozenset((client_id, *trusted_audiences))
        self.transport = transport  # an httpx transport; the network when None

    def _http(self):
        return httpx.Client(timeout=self.timeout, transport=self.transport, trust_env=False, follow_redirects=False)

    # -- protocol --------------------------------------------------------------
    def _discover(self, http, issuer):
        config = read_issuer_json(http, issuer.rstrip("/") + "/.well-known/openid-configuration", timeout=self.timeout)
        if type(config) is not dict or config.get("issuer") != issuer:
            raise ContractError("Discovery names a different issuer")
        return config

    def _token(self, issuer, data):
        """Return a token response or a bounded outcome without provider text."""
        registered = _grant_url(issuer)
        if registered is None:
            return None, "issuer_transport_not_allowed"
        try:
            with self._http() as http:
                config = self._discover(http, issuer)
                endpoint = _grant_url(config.get("token_endpoint"))
                if not _within_issuer(endpoint, registered):
                    return None, "token_endpoint_outside_issuer"
                response = http.post(endpoint, data={"client_id": self.client_id, **data})
        except httpx.HTTPStatusError as error:
            return None, f"discovery_http_{error.response.status_code}"
        except httpx.TransportError:
            return None, "unreachable"
        except ContractError:
            return None, "discovery_names_another_issuer"
        try:
            body = response.json()
        except ValueError:
            body = None
        if response.status_code == 200:
            return (body, None) if isinstance(body, dict) else (None, "invalid_token_response")
        error = body.get("error") if isinstance(body, dict) else None
        if response.status_code == 400 and isinstance(error, str) and error in _CLIENT_ERROR_CODES:
            return None, error
        if response.status_code == 401 and error == "invalid_client":
            return None, error
        if response.status_code == 403 and error == "access_denied":
            return None, error
        return None, f"token_endpoint_http_{response.status_code}"

    def login(self, issuer, username, password):
        return self._token(issuer, {"grant_type": "password", "username": username,
                                    "password": password, "scope": "openid"})

    def refresh(self, issuer, refresh_token):
        if type(refresh_token) is not str or not 1 <= len(refresh_token) <= 32768:
            return None, "invalid_refresh_credential"
        return self._token(issuer, {"grant_type": "refresh_token",
                                    "refresh_token": refresh_token})

    def verify(self, issuer, id_token):
        """Claims of a verified ID token; ContractError when anything is off."""
        if type(id_token) is not str or len(id_token) > 32768:
            raise ContractError("Expected a bounded ID token")
        registered = _grant_url(issuer)
        if registered is None:
            raise ContractError("Issuer transport not allowed")
        try:
            header_b64, payload_b64, signature_b64 = id_token.split(".")
            header = json.loads(_b64(header_b64), object_pairs_hook=unique_json_members)
            claims = json.loads(_b64(payload_b64), object_pairs_hook=unique_json_members)
            signature = _b64(signature_b64)
        except (ValueError, RecursionError):
            raise ContractError("Malformed ID token") from None
        if (type(header) is not dict or type(claims) is not dict or header.get("alg") != "RS256"
                or type(header.get("kid")) is not str or not 1 <= len(header["kid"]) <= 512
                or not header["kid"].isprintable() or "crit" in header):
            raise ContractError("Only RS256 ID tokens are accepted")
        try:
            with self._http() as http:
                endpoint = _grant_url(self._discover(http, issuer).get("jwks_uri"))
                pinned = self.trusted_key_urls.get(issuer)
                trusted = endpoint == pinned if pinned is not None else _within_issuer(endpoint, registered)
                if not trusted:
                    raise ContractError("Key endpoint outside the registered issuer")
                keys = rs256_keys(read_issuer_json(http, endpoint, timeout=self.timeout))
        except httpx.HTTPError:
            raise ContractError("Issuer keys unavailable") from None
        key = keys.get(header["kid"])
        if key is None:
            raise ContractError("Signing key not published by the issuer")
        try:
            key.verify(signature, f"{header_b64}.{payload_b64}".encode(), padding.PKCS1v15(), hashes.SHA256())
        except InvalidSignature as error:
            raise ContractError("ID token signature does not verify") from error
        raw_audience = claims.get("aud")
        audience = [raw_audience] if type(raw_audience) is str else raw_audience
        if (type(audience) is not list or not audience or len(audience) > len(self.trusted_audiences)
                or any(type(value) is not str or value not in self.trusted_audiences for value in audience)
                or len(set(audience)) != len(audience) or self.client_id not in audience
                or ((len(audience) > 1 or "azp" in claims) and claims.get("azp") != self.client_id)):
            raise ContractError("ID token issued for a different or unregistered audience")
        now = self.clock()
        subject = claims.get("sub")
        if (claims.get("iss") != issuer or type(subject) is not str or not 1 <= len(subject) <= 255
                or not subject.isascii() or not subject.isprintable() or not subject.strip()):
            raise ContractError("ID token issuer or subject differs from the required contract")
        issued, expires = claims.get("iat"), claims.get("exp")
        if (type(issued) is not int or type(expires) is not int
                or issued >= expires or issued > now + _SKEW or expires <= now - _SKEW):
            raise ContractError("ID token outside its lifetime")
        return claims

    def _signed_in(self, issuer, username, password):
        tokens, error = self.login(issuer, username, password)
        if tokens is None:
            return None, error
        try:
            return (tokens, self.verify(issuer, tokens["id_token"])), None
        except (ContractError, KeyError) as failure:
            return None, f"verification failed: {failure}"

    def _refreshed_subject(self, issuer, refresh_token):
        refreshed, error = self.refresh(issuer, refresh_token)
        if refreshed is None:
            return None, error
        try:
            return self.verify(issuer, refreshed["id_token"])["sub"], None
        except (ContractError, KeyError) as failure:
            return None, f"verification failed: {failure}"

    # -- probes ----------------------------------------------------------------
    def fresh_login(self, issuer, username, password):
        """IAM-02: a new sign-in at ``issuer`` yields a verified ID token."""
        result, error = self._signed_in(issuer, username, password)
        return result is not None, {"probe": "fresh_login", "issuer": issuer,
                                    "outcome": "verified" if result else error,
                                    "subject": result[1]["sub"] if result else None}

    def fresh_refresh(self, issuer, username, password):
        """IAM-02: a refresh token from ``issuer`` is redeemed there for a newly
        verified ID token."""
        result, error = self._signed_in(issuer, username, password)
        if result is None:
            return False, {"probe": "fresh_refresh", "issuer": issuer, "outcome": error}
        subject, error = self._refreshed_subject(issuer, result[0].get("refresh_token"))
        if subject is None:
            return False, {"probe": "fresh_refresh", "issuer": issuer, "outcome": error}
        same_subject = subject == result[1]["sub"]
        return same_subject, {
            "probe": "fresh_refresh", "issuer": issuer, "outcome": "verified",
            "same_subject": same_subject}

    def refresh_not_portable(self, source, target, username, password):
        """A refresh token from the source is refused by the target (the reason
        the contract may never assume portability, §8.1)."""
        source_login, error = self._signed_in(source, username, password)
        if source_login is None:
            return False, {"probe": "refresh_not_portable", "outcome": f"source: {error}",
                           "source_control_confirmed": False}
        tokens, claims = source_login
        refresh_token = tokens.get("refresh_token")
        refreshed, error = self.refresh(target, refresh_token)
        source_control_confirmed = False
        if refreshed is None and error == _GRANT_REFUSED:
            subject, _ = self._refreshed_subject(source, refresh_token)
            source_control_confirmed = subject == claims["sub"]
        return source_control_confirmed, {
            "probe": "refresh_not_portable",
            "outcome": "accepted" if refreshed is not None else error,
            "source_control_confirmed": source_control_confirmed}

    def cross_tenant_denied(self, issuer, username, password):
        """IAM-04: another tenant's account cannot sign in at this issuer."""
        tokens, error = self.login(issuer, username, password)
        return tokens is None and error == _GRANT_REFUSED, {
            "probe": "cross_tenant_denied", "issuer": issuer,
            "outcome": "signed_in" if tokens is not None else error}

    def permission_equivalence(self, source, target, username, source_password,
                               target_password, claim="groups"):
        """IAM-04: the same person carries the same permission claim at both."""
        observed = {}
        for side, issuer, password in (("source", source, source_password),
                                       ("target", target, target_password)):
            result, error = self._signed_in(issuer, username, password)
            if result is None:
                return False, {"probe": "permission_equivalence", side: error}
            observed[side] = sorted(result[1].get(claim) or [])
        return observed["source"] == observed["target"], {
            "probe": "permission_equivalence", "claim": claim, **observed}

    def source_blocked_login(self, source, target, username, source_password,
                             target_password):
        """IAM-08: with the source identity provider refusing sign-ins, the
        target still signs the user in."""
        blocked, source_error = self.login(source, username, source_password)
        result, target_error = self._signed_in(target, username, target_password)
        source_blocked = blocked is None and source_error in {"unreachable", "access_denied"}
        return source_blocked and result is not None, {
            "probe": "source_blocked_login",
            "source": "signed_in" if blocked is not None else source_error,
            "target": "verified" if result is not None else target_error}
