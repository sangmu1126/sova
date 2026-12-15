"""Check Azure Key Vault data-plane verification without creating Azure resources."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import hmac
import json
from types import SimpleNamespace

import httpx
import pytest
from qualification_postgres import certificates

from sova.adapters.azure_arm_inventory import ARM_SCOPE, VAULT_SCOPE, AzureArmBinding, AzureResourceKind
from sova.adapters.azure_vault_verification import AzureVaultReadBinding, verify_azure_vault_secret
from sova.domain.contracts import ContractError, ResourceScope, canonical_json
from sova.interfaces.cli import main

SUBSCRIPTION = "e7b524b1-a8e8-43c2-996b-f8f8c44728f5"
PREFIX = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/sova-fixture/providers"
VAULT_ID = PREFIX + "/Microsoft.KeyVault/vaults/sovaproof"
LINK_ID = PREFIX + "/Microsoft.Network/privateEndpoints/private-vault"
VALUE = "합성 검증 값"
KEY = bytes(range(32))
MAC = hmac.digest(KEY, b"sova.azure.key-vault.value.v1\0" + VALUE.encode(), "sha256").hex()


@pytest.fixture
def registered_vault(now, tmp_path):
    vault = AzureArmBinding(ResourceScope("tenant", "app", "azure", VAULT_ID), SUBSCRIPTION,
                            "sova-fixture", AzureResourceKind.KEY_VAULT, "sovaproof", "eastus",
                            now + timedelta(minutes=5), private_endpoint_id=LINK_ID,
                            private_endpoint_address="10.31.42.53")
    certificates(tmp_path, peer_hostname=vault.private_link_host)
    ca = tmp_path / "ca.pem"
    ca.chmod(0o600)
    return AzureVaultReadBinding(vault, "registered-secret", "e" * 32, MAC, sha256(ca.read_bytes()).hexdigest()), ca


def vault_arm(vault, mode=None):
    async def get(request):
        assert request.method == "GET" and request.url.host == "management.azure.com"
        assert request.headers["authorization"] == "Bearer " + "a" * 32
        path = request.url.path
        current_mode = mode() if callable(mode) else mode
        if path == VAULT_ID:
            payload = {"id": path, "type": str(vault.kind), "location": vault.region, "properties": {
                "enableRbacAuthorization": current_mode != "access-policy", "enablePurgeProtection": True,
                "enableSoftDelete": True, "publicNetworkAccess": "Enabled" if current_mode == "public" else "Disabled",
                "networkAcls": {"defaultAction": "Deny", "bypass": "AzureServices" if current_mode == "bypass" else "None"},
            }}
        else:
            assert path == LINK_ID
            payload = {"id": path, "type": "Microsoft.Network/privateEndpoints", "properties": {
                "provisioningState": "Succeeded", "privateLinkServiceConnections": [{"properties": {
                    "privateLinkServiceId": VAULT_ID, "groupIds": ["blob" if current_mode == "group" else "vault"],
                    "privateLinkServiceConnectionState": {"status": "Approved"},
                }}], "customDnsConfigs": [{"fqdn": "sovaproof.privatelink.vaultcore.azure.net",
                                          "ipAddresses": ["10.20.0.7" if current_mode == "address" else vault.private_endpoint_address]}],
            }}
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(payload).encode()))
    return httpx.MockTransport(get)


def secret_payload(binding, now):
    return {"id": f"https://{binding.vault.private_link_host}/secrets/{binding.secret}/{binding.version_id}",
            "attributes": {"enabled": True, "nbf": int(now.timestamp()) - 10, "exp": int(now.timestamp()) + 60},
            "value": VALUE, "tags": {"sensitive_note": "fixture-marker"}}


def peer(fixture, now, *, mode=None, payload=None, status=200, transport=None, allow=lambda *_: True):
    binding, ca = fixture
    reads = []

    def credential(scope, character):
        def get(requested):
            assert requested == scope
            reads.append(scope)
            return SimpleNamespace(token=character * 32, expires_on=int(now.timestamp()) + 600)
        return SimpleNamespace(get_token=get)

    async def get_secret(request):
        reads.append("secret")
        assert request.method == "GET" and request.url.host == binding.vault.private_endpoint_address
        assert request.headers["authorization"] == "Bearer " + "b" * 32
        assert request.headers["host"] == request.extensions["sni_hostname"] == binding.vault.private_link_host
        assert request.url.path == f"/secrets/{binding.secret}/{binding.version_id}"
        assert request.url.params.multi_items() == [("api-version", "7.4")]
        data = secret_payload(binding, now) if payload is None else payload
        return httpx.Response(status, headers={"location": "https://unregistered.example.test/"} if status == 307 else {},
                              stream=httpx.ByteStream(json.dumps(data).encode()))

    def verify():
        return verify_azure_vault_secret("auditor", binding, ca_file=ca, comparison_key=KEY,
            authorize=lambda *_: allow(reads), clock=lambda: now, arm_credential=credential(ARM_SCOPE, "a"),
            vault_credential=credential(VAULT_SCOPE, "b"), inventory_transport=vault_arm(
                binding.vault, lambda: "public" if mode == "public-after-read" and "secret" in reads else mode,
            ),
            vault_transport=transport or httpx.MockTransport(get_secret))
    return verify, reads


def test_exact_active_version_matches_without_disclosing_value_or_mac(registered_vault, now):
    verify, reads = peer(registered_vault, now)
    report = verify()
    assert reads == [ARM_SCOPE, VAULT_SCOPE, "secret", ARM_SCOPE]
    assert report["assurance"] == "registered_secret_version_match" and report["authorizes_execution"] is False
    assert report["valid_until"] == (now.replace(microsecond=0) + timedelta(seconds=60)).isoformat()
    raw = json.dumps(report, ensure_ascii=False)
    for private in (VALUE, MAC, "fixture-marker", "registered-secret", "a" * 32, "b" * 32):
        assert private not in raw


@pytest.mark.parametrize("mode", ["public", "access-policy", "bypass", "group", "address"])
def test_unknown_arm_protection_prevents_secret_credential_use(registered_vault, now, mode):
    verify, reads = peer(registered_vault, now, mode=mode)
    with pytest.raises(ContractError):
        verify()
    assert reads == [ARM_SCOPE]


@pytest.mark.parametrize("change", [
    {"id": "https://sovaproof.vault.azure.net/secrets/another/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
    {"id": {}}, {"value": "different"}, {"value": "x" * 262_144},
    {"attributes": {"enabled": False}}, {"attributes": {"enabled": True}},
    {"attributes": {"enabled": True, "exp": 1}}, {"attributes": {"enabled": True, "nbf": True}},
])
def test_wrong_version_or_value_does_not_generate_evidence(registered_vault, now, change):
    verify, reads = peer(registered_vault, now, payload=secret_payload(registered_vault[0], now) | change)
    with pytest.raises(ContractError) as denied:
        verify()
    assert VALUE not in str(denied.value) and reads.count("secret") == 1


@pytest.mark.parametrize("status", [307, 401, 403, 404, 503])
def test_failure_or_redirect_never_proves_a_current_secret(registered_vault, now, status):
    verify, reads = peer(registered_vault, now, status=status)
    with pytest.raises(ContractError):
        verify()
    assert reads.count("secret") == 1


def test_authorization_is_rechecked_after_receiving_the_value(registered_vault, now):
    verify, reads = peer(registered_vault, now, allow=lambda calls: "secret" not in calls)
    with pytest.raises(ContractError):
        verify()
    assert reads.count("secret") == 1


def test_correct_secret_cannot_establish_parity_when_public_access_opens_during_the_read(registered_vault, now):
    verify, reads = peer(registered_vault, now, mode="public-after-read")
    with pytest.raises(ContractError, match="Key Vault protection"):
        verify()
    assert reads == [ARM_SCOPE, VAULT_SCOPE, "secret", ARM_SCOPE]


def test_cli_reads_only_the_pinned_registration_and_comparison_material(registered_vault, monkeypatch, capsys, tmp_path):
    from sova.interfaces.azure_vault_verification import observe_registered_vault_secret

    binding, ca = registered_vault
    data = {"version": 1, "arm": {"version": 1, "scope": {
        "tenant_id": "tenant", "application_id": "app", "environment_id": "azure", "resource_id": VAULT_ID,
    }, "subscription": SUBSCRIPTION, "resource_group": "sova-fixture", "name": "sovaproof", "region": "eastus",
        "kind": str(binding.vault.kind), "valid_until": binding.vault.valid_until.isoformat(),
        "private_endpoint_id": LINK_ID, "private_endpoint_address": "10.31.42.53"},
        **{field: getattr(binding, field) for field in ("secret", "version_id", "expected_hmac_sha256", "ca_sha256")}}
    registry, key = tmp_path / "registration.json", tmp_path / "comparison-key"
    registry.write_text(json.dumps(data))
    key.write_text(KEY.hex() + "\n")
    for path in (registry, key):
        path.chmod(0o600)
    token = str(tmp_path / "token")
    args = ["observe-azure-vault-secret", "--registration", str(registry), "--ca-file", str(ca),
            "--arm-token-file", token + "-arm", "--vault-token-file", token + "-vault",
            "--comparison-key-file", str(key), "--registration-sha256"]

    def observed(actor, scope, *, comparison_key, authorize, **_):
        assert scope == binding and authorize(actor, scope) is True and comparison_key == KEY
        return {"authorizes_execution": False}

    monkeypatch.setattr("sova.interfaces.azure_vault_verification.verify_azure_vault_secret", observed)
    assert main(args + [sha256(canonical_json(data).encode()).hexdigest()]) == 0
    assert json.loads(capsys.readouterr().out) == {"authorizes_execution": False}
    assert main(args + ["b" * 64]) == 2
    pin = sha256(canonical_json(data).encode()).hexdigest()
    monkeypatch.setattr("sova.interfaces.azure_vault_verification.verify_azure_vault_secret",
                        lambda *_args, **_kwargs: pytest.fail("Unregistered Key Vault read"))
    for mismatch in ({"expected_scope": ("another-tenant", "app", "azure")},
                     {"expected_scope": ("tenant", "app", "other")}, {"expected_version": "c" * 64}):
        with pytest.raises(ContractError, match="registration differs"):
            observe_registered_vault_secret(registry, pin, token + "-arm", token + "-vault", ca, key, **mismatch)
    with pytest.raises(ContractError):
        replace(binding, version_id="latest")
