"""Read and compare one registered Key Vault secret without disclosing its value."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import re
from time import monotonic
from urllib.parse import urlsplit

import httpx

from sova.adapters.azure_arm_inventory import AzureArmBinding, AzureArmInventory, AzureResourceKind, VAULT_SCOPE
from sova.adapters.private_https import address_origin, registered_tls
from sova.domain.contracts import ContractError, canonical_json, digest, utc
from sova.domain.json_documents import json_document
from sova_security.contracts.authority import require_accept

_VERSION = "7.4"
_MAX_RESPONSE = 262_144
_MAX_SECRET_BYTES = 25 * 1024
_TIME_BUDGET = 25
_DOMAIN = b"sova.azure.key-vault.value.v1\0"


@dataclass(frozen=True, slots=True)
class AzureVaultReadBinding:
    vault: AzureArmBinding
    secret: str
    version_id: str
    expected_hmac_sha256: str
    ca_sha256: str

    def __post_init__(self):
        if (not isinstance(self.vault, AzureArmBinding) or self.vault.kind is not AzureResourceKind.KEY_VAULT
                or self.vault.private_endpoint_id is None):
            raise ContractError("Registered Key Vault and private endpoint required")
        if (type(self.secret) is not str or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,126}", self.secret)
                or type(self.version_id) is not str or not re.fullmatch(r"[0-9a-f]{32}", self.version_id)):
            raise ContractError("An exact Key Vault secret name and version required")
        digest(self.expected_hmac_sha256)
        digest(self.ca_sha256)

    @property
    def version_identity_sha256(self):
        identity = {"vault_id": self.vault.resource_id, "secret": self.secret, "version_id": self.version_id}
        return hashlib.sha256(canonical_json(identity).encode()).hexdigest()


async def _secret_version(binding, token, tls, seconds, transport):
    host = binding.vault.private_link_host
    origin = address_origin(urlsplit("https://" + host), binding.vault.private_endpoint_address)
    path = f"/secrets/{binding.secret}/{binding.version_id}"
    headers = {"authorization": "Bearer " + token, "host": host,
               "accept": "application/json", "accept-encoding": "identity"}
    async with asyncio.timeout(seconds):
        async with httpx.AsyncClient(verify=tls, transport=transport, trust_env=False, follow_redirects=False,
                                     timeout=httpx.Timeout(4, read=8)) as client:
            async with client.stream("GET", origin + path, params={"api-version": _VERSION}, headers=headers,
                                     extensions={"sni_hostname": host}) as response:
                if (response.status_code != 200 or "content-range" in response.headers
                        or response.headers.get("content-encoding", "identity") != "identity"):
                    raise ContractError("Key Vault did not return the registered secret version")
                body = bytearray()
                async for chunk in response.aiter_raw(chunk_size=8192):
                    if len(body) + len(chunk) > _MAX_RESPONSE:
                        raise ContractError("Key Vault response exceeded its size limit")
                    body.extend(chunk)
    try:
        document = json_document(body.decode(), _MAX_RESPONSE)
    except (UnicodeError, ContractError):
        raise ContractError("Key Vault returned an invalid version document") from None
    if (type(document) is not dict or document.get("id") not in ("https://" + host + path,
            "https://" + host + ":443" + path) or type(document.get("value")) is not str
            or type(document.get("attributes")) is not dict):
        raise ContractError("Key Vault response identity differs from the registered version")
    return document["attributes"], document["value"].encode()


def verify_azure_vault_secret(actor, binding, *, arm_credential, vault_credential, ca_file, comparison_key,
                             authorize, clock=lambda: datetime.now(UTC), inventory_transport=None,
                             vault_transport=None):
    if not isinstance(binding, AzureVaultReadBinding) or type(comparison_key) is not bytes or len(comparison_key) != 32:
        raise ContractError("Typed Key Vault registration and private comparison key required")
    vault, deadline = binding.vault, monotonic() + _TIME_BUDGET
    require_accept(authorize, actor, binding)

    def authorize_vault(subject, supplied):
        if supplied != vault:
            raise ContractError("Azure ARM read is outside the registered vault")
        require_accept(authorize, subject, binding)

    inventory = AzureArmInventory(credential=arm_credential, authorize=authorize_vault, clock=clock,
                                  transport=inventory_transport)
    facts = inventory.collect(actor, vault, deadline=deadline)
    declarations = facts["declarations"]
    if (declarations["public_network_access"] != "Disabled" or declarations["data_plane_rbac"] is not True
            or declarations["network_default_action"] != "Deny" or declarations["trusted_service_bypass"] != "None"
            or declarations["purge_protection"] is not True or declarations["soft_delete"] is not True
            or declarations["private_link_configuration_matches"] is not True):
        raise ContractError("Key Vault protection is unconfirmed")
    require_accept(authorize, actor, binding)
    tls = registered_tls(ca_file, binding.ca_sha256)
    try:
        credential = vault_credential.get_token(VAULT_SCOPE)
    except Exception:
        raise ContractError("Key Vault read credential unavailable") from None
    token, expires = getattr(credential, "token", None), getattr(credential, "expires_on", None)
    require_accept(authorize, actor, binding)
    now = utc(clock())
    if (type(token) is not str or not re.fullmatch(r"[A-Za-z0-9_.~/+\-=]{32,8192}", token)
            or type(expires) is not int or not 0 < expires - now.timestamp() <= 5400):
        raise ContractError("Current scoped Key Vault credential required")
    cutoff = min(vault.valid_until, datetime.fromtimestamp(expires, UTC), datetime.fromisoformat(facts["valid_until"]))
    budget = min(deadline - monotonic(), (cutoff - now).total_seconds())
    if budget <= 0 or now < datetime.fromisoformat(facts["observed_at"]):
        raise ContractError("No authorized Key Vault read window remains")
    try:
        attributes, value = asyncio.run(_secret_version(binding, token, tls, budget, vault_transport))
    except (httpx.HTTPError, OSError, UnicodeError):
        raise ContractError("Key Vault could not be read within the authorized connection") from None
    require_accept(authorize, actor, binding)
    data_at = utc(clock())
    if not now <= data_at < cutoff or monotonic() >= deadline:
        raise ContractError("Key Vault authorization expired during collection")
    begin, end = attributes.get("nbf", 0), attributes.get("exp")
    if (attributes.get("enabled") is not True or type(begin) is not int or type(end) is not int
            or not 0 <= begin <= now.timestamp() <= data_at.timestamp() < end <= 253402300799):
        raise ContractError("Registered Key Vault version is outside its active lifetime")
    if not 0 < len(value) <= _MAX_SECRET_BYTES or not hmac.compare_digest(
            hmac.digest(comparison_key, _DOMAIN + value, "sha256").hex(), binding.expected_hmac_sha256):
        raise ContractError("Registered Key Vault value does not match the private comparison")
    cutoff = min(cutoff, datetime.fromtimestamp(end, UTC))
    recheck = inventory.collect(actor, vault, deadline=min(deadline, monotonic() + (cutoff - data_at).total_seconds()))
    require_accept(authorize, actor, binding)
    observed = utc(clock())
    if (recheck["declarations"] != declarations or not data_at <= datetime.fromisoformat(recheck["observed_at"]) <= observed
            or not observed < cutoff or monotonic() >= deadline):
        raise ContractError("Key Vault protection or version validity changed during collection")
    result = {"version": 1, "source": "azure_key_vault", "assurance": "registered_secret_version_match",
              "scope": {"tenant_id": vault.scope.tenant_id, "application_id": vault.scope.application_id,
                        "environment_id": vault.scope.environment_id, "resource_id": vault.resource_id},
              "observed_at": observed.isoformat(), "valid_until": min(cutoff, observed + timedelta(minutes=10),
              datetime.fromisoformat(recheck["valid_until"])).isoformat(), "version_identity_sha256": binding.version_identity_sha256,
              "arm_observation_sha256": recheck["observation_sha256"], "authorizes_execution": False}
    return result | {"observation_sha256": hashlib.sha256(canonical_json(result).encode()).hexdigest()}
