"""ID token verification against a locally generated key and a mock issuer.

The real-provider tests sign in at Keycloak; these cover the cases a correct
provider never produces: a validly signed token with the wrong issuer,
audience or lifetime, an unsigned token, an unknown key.
"""

import base64
import json
from urllib.parse import parse_qs

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
import pytest

httpx = pytest.importorskip("httpx")

from sova.adapters.oidc_probes import OidcProbes  # noqa: E402
from sova.domain.contracts import ContractError  # noqa: E402

ISSUER = "https://idp.example.test/realms/orders"
NOW = 1_800_000_000
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _uint(value):
    return _b64(value.to_bytes((value.bit_length() + 7) // 8, "big"))


def transport(issuer=ISSUER, kid="k1"):
    numbers = KEY.public_key().public_numbers()

    def handle(request):
        if request.url.path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(200, json={
                "issuer": issuer, "jwks_uri": issuer + "/certs",
                "token_endpoint": issuer + "/token"})
        if request.url.path.endswith("/certs"):
            return httpx.Response(200, json={"keys": [
                {"kty": "RSA", "kid": kid, "n": _uint(numbers.n), "e": _uint(numbers.e)}]})
        return httpx.Response(404)
    return httpx.MockTransport(handle)


def token(*, alg="RS256", kid="k1", key=KEY, **claims):
    body = {"iss": ISSUER, "aud": "orders-web", "sub": "s-1", "iat": NOW - 10,
            "exp": NOW + 300, **claims}
    head = _b64(json.dumps({"alg": alg, "kid": kid}).encode())
    payload = _b64(json.dumps(body).encode())
    signature = key.sign(f"{head}.{payload}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{payload}.{_b64(signature)}"


def probes(**kwargs):
    return OidcProbes(client_id="orders-web", clock=lambda: NOW,
                      transport=kwargs.pop("transport", transport()), **kwargs)


def test_a_valid_token_verifies():
    assert probes().verify(ISSUER, token())["sub"] == "s-1"
    assert probes(trusted_audiences=("registered-other",)).verify(
        ISSUER, token(aud=["registered-other", "orders-web"], azp="orders-web"))["sub"] == "s-1"


@pytest.mark.parametrize("claims", [
    {"iss": "https://idp.example.test/realms/other"},  # signed, but someone else's
    {"aud": "another-client"},
    {"exp": NOW - 120},
    {"iat": NOW + 600},
    {"exp": None},
    {"iat": "yesterday"},
    {"iat": NOW + 15, "exp": NOW + 10},
    {"sub": None},
    {"sub": ""},
    {"azp": "another-client"},
    {"aud": ["orders-web", "unregistered-other"], "azp": "orders-web"},
    {"aud": {"orders-web": True}},
    {"aud": ["orders-web", None]},
])
def test_a_correctly_signed_token_with_wrong_claims_is_refused(claims):
    with pytest.raises(ContractError):
        probes().verify(ISSUER, token(**claims))


@pytest.mark.parametrize('extra', [{}, {'azp': 'registered-other'}])
def test_shared_registered_audience_requires_the_correct_authorized_party(extra):
    with pytest.raises(ContractError):
        probes(trusted_audiences=('registered-other',)).verify(
            ISSUER, token(aud=['orders-web', 'registered-other'], **extra))


def test_unsigned_unknown_key_and_other_signer_are_refused():
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(ContractError):
        probes().verify(ISSUER, token(key=other))
    with pytest.raises(ContractError):
        probes().verify(ISSUER, token(kid="k2"))
    with pytest.raises(ContractError):
        probes().verify(ISSUER, token(alg="HS256"))
    _, payload, _ = token().split(".")
    unsigned = _b64(b'{"alg": "none"}')
    with pytest.raises(ContractError):
        probes().verify(ISSUER, f"{unsigned}.{payload}.")
    with pytest.raises(ContractError):
        probes().verify(ISSUER, "not-a-token")


def test_discovery_must_name_the_issuer_asked_for():
    impostor = probes(transport=transport(issuer="https://evil.example.test/realms/orders"))
    with pytest.raises(ContractError):
        impostor.verify(ISSUER, token())


@pytest.mark.parametrize("key_url", ["https://other.example.test/keys", ISSUER + '/../other/certs',
                                      "http://idp.example.test/realms/orders/certs", None])
def test_discovery_cannot_move_keys_outside_the_registered_issuer(key_url):
    def handle(request):
        assert request.url.path.endswith("/.well-known/openid-configuration")
        return httpx.Response(200, json={"issuer": ISSUER, "jwks_uri": key_url})

    with pytest.raises(ContractError, match="outside the registered issuer"):
        probes(transport=httpx.MockTransport(handle)).verify(ISSUER, token())


@pytest.mark.parametrize("ambiguous", [False, True])
def test_explicit_external_key_endpoint_is_exact_and_must_have_distinct_keys(ambiguous):
    pinned = "https://registered.example.test/public/keys"
    numbers = KEY.public_key().public_numbers()
    key = {"kty": "RSA", "kid": "k1", "n": _uint(numbers.n), "e": _uint(numbers.e)}
    hits = []

    def handle(request):
        hits.append(str(request.url))
        if len(hits) == 1:
            return httpx.Response(200, json={"issuer": ISSUER, "jwks_uri": pinned})
        assert str(request.url) == pinned
        return httpx.Response(200, json={"keys": [key, key] if ambiguous else [key]})

    probe = probes(transport=httpx.MockTransport(handle), trusted_key_urls={ISSUER: pinned})
    if ambiguous:
        with pytest.raises(ContractError, match="ambiguous issuer key identifier"):
            probe.verify(ISSUER, token())
    else:
        assert probe.verify(ISSUER, token())["sub"] == "s-1"
    assert len(hits) == 2


def test_an_unreachable_issuer_fails_closed():
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)
    down = probes(transport=httpx.MockTransport(refuse))
    with pytest.raises(ContractError):
        down.verify(ISSUER, token())
    assert down.login(ISSUER, "alice", "pw") == (None, "unreachable")
    # Unreachable is never mistaken for a refusal: the denial probe fails.
    assert down.cross_tenant_denied(ISSUER, "mallory", "pw")[0] is False


@pytest.mark.parametrize("status, body, expected", [
    (400, {"error": "invalid_grant"}, True),
    (400, {"error": "invalid_client"}, False),
    (400, {"error": "unsupported_grant_type"}, False),
    (401, {"error": "invalid_client"}, False),
    (403, {"error": "invalid_grant"}, False),
    (404, {"error": "invalid_grant"}, False),
    (429, {"error": "invalid_grant"}, False),
    (503, {"error": "invalid_grant"}, False),
    (400, [{"error": "invalid_grant"}], False),
])
def test_only_an_explicit_oauth_grant_refusal_proves_identity_denial(status, body, expected):
    probe, source = grant_probe(status, body)
    assert probe.cross_tenant_denied(ISSUER, "outsider", "fixture-password")[0] is expected
    assert probe.refresh_not_portable(source, ISSUER, "member", "fixture-password")[0] is expected


def grant_probe(status, body, *, source_refresh_status=200, source_subject='s-1', discovery_status=200):
    source = ISSUER + "-source"
    numbers = KEY.public_key().public_numbers()

    def handle(request):
        if request.method == "GET":
            if request.url.path.endswith('/certs'):
                return httpx.Response(200, json={"keys": [
                    {"kty": "RSA", "kid": "k1", "n": _uint(numbers.n), "e": _uint(numbers.e)}]})
            discovered = str(request.url).removesuffix("/.well-known/openid-configuration")
            if discovered == ISSUER and discovery_status != 200:
                return httpx.Response(discovery_status)
            return httpx.Response(200, json={"issuer": discovered, "token_endpoint": discovered + "/token",
                                             "jwks_uri": discovered + "/certs"})
        if str(request.url) == source + "/token":
            grant = parse_qs(request.content.decode())
            if grant['grant_type'] == ['password']:
                return httpx.Response(200, json={"refresh_token": "synthetic-source-refresh",
                                                 "id_token": token(iss=source)})
            assert grant['refresh_token'] == ['synthetic-source-refresh']
            if source_refresh_status == 200:
                return httpx.Response(200, json={"id_token": token(iss=source, sub=source_subject)})
            return httpx.Response(source_refresh_status, json={"error": "invalid_grant"})
        return httpx.Response(status, json=body)

    return probes(transport=httpx.MockTransport(handle)), source


@pytest.mark.parametrize('source_status,subject', [(400, 's-1'), (200, 'different-subject')])
def test_refresh_denial_requires_the_same_token_and_subject_to_work_at_its_issuer(source_status, subject):
    probe, source = grant_probe(400, {'error': 'invalid_grant'}, source_refresh_status=source_status,
                                source_subject=subject)
    passed, evidence = probe.refresh_not_portable(source, ISSUER, 'member', 'fixture-password')
    assert not passed and evidence['source_control_confirmed'] is False


@pytest.mark.parametrize('status,reason,expected', [
    (403, 'access_denied', True),
    (400, 'invalid_grant', False),
    (401, 'invalid_client', False),
    (403, 'invalid_grant', False),
    (503, 'access_denied', False),
])
def test_source_offline_qualification_does_not_infer_a_block_from_an_unrelated_oauth_failure(status, reason, expected):
    probe, other = grant_probe(status, {'error': reason})
    passed, result = probe.source_blocked_login(ISSUER, other, 'member', 'source-fixture', 'target-fixture')
    assert passed is expected and result['target'] == 'verified'


def test_source_discovery_error_is_not_evidence_of_an_outage_or_intentional_block():
    probe, other = grant_probe(403, {'error': 'access_denied'}, discovery_status=503)
    passed, result = probe.source_blocked_login(ISSUER, other, 'member', 'source-fixture', 'target-fixture')
    assert not passed and result['source'] == 'discovery_http_503' and result['target'] == 'verified'


def test_discovery_failure_is_not_a_tenant_policy_denial():
    probe = probes(transport=transport(issuer=ISSUER + "-unrelated"))
    passed, observation = probe.cross_tenant_denied(ISSUER, "outsider", "fixture-password")
    assert not passed and observation["outcome"] == "discovery_names_another_issuer"


@pytest.mark.parametrize('endpoint', [
    'https://different.example.test/realms/orders/token',
    'https://idp.example.test:8443/realms/orders/token',
    'https://idp.example.test/realms/other/token',
    'https://idp.example.test/realms/orders-other/token',
    'https://idp.example.test/realms/orders/%2e%2e/other/token',
    'http://idp.example.test/realms/orders/token',
])
def test_token_probe_never_sends_synthetic_credentials_outside_its_registered_issuer(endpoint):
    def handle(request):
        assert request.method == 'GET'
        return httpx.Response(200, json={'issuer': ISSUER, 'token_endpoint': endpoint})

    probe = probes(transport=httpx.MockTransport(handle))
    assert probe.login(ISSUER, 'fixture', 'synthetic-password') == (None, 'token_endpoint_outside_issuer')
    assert probe.refresh(ISSUER, 'synthetic-refresh') == (None, 'token_endpoint_outside_issuer')


def test_remote_cleartext_issuer_never_receives_a_request():
    def unexpected(request):
        pytest.fail(f'Unexpected cleartext request: {request.method}')

    probe = probes(transport=httpx.MockTransport(unexpected))
    assert probe.login('http://idp.example.test/realms/orders', 'fixture', 'synthetic-password') == (
        None, 'issuer_transport_not_allowed')
