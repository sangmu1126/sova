"""Operator command for comparing one enrolled Azure Key Vault secret version."""

import re

from sova.adapters.azure_arm_inventory import ARM_SCOPE, VAULT_SCOPE, AzureFileCredential
from sova.adapters.azure_vault_verification import AzureVaultReadBinding, verify_azure_vault_secret
from sova.adapters.kubernetes.https import private_text
from sova.domain.contracts import ContractError
from sova.interfaces.azure_inventory import decode_azure_arm_registration, read_pinned_azure_registration


def observe_registered_vault_secret(path, sha256, arm_token_file, vault_token_file, ca_file, key_file, *,
                                    expected_scope=None, expected_version=None):
    value = read_pinned_azure_registration(path, sha256)
    fields = {"secret", "version_id", "expected_hmac_sha256", "ca_sha256"}
    if (type(value) is not dict or set(value) != {"version", "arm", *fields}
            or type(value["version"]) is not int or value["version"] != 1):
        raise ContractError("Exact Azure Key Vault verification registration version 1 required")
    binding = AzureVaultReadBinding(decode_azure_arm_registration(value["arm"]), **{field: value[field] for field in fields})
    scope = binding.vault.scope
    if expected_scope is not None and (scope.tenant_id, scope.application_id, scope.environment_id) != expected_scope:
        raise ContractError("Key Vault registration differs from the migration destination")
    if expected_version is not None and binding.version_identity_sha256 != expected_version:
        raise ContractError("Key Vault registration differs from the pinned version identity")
    key_hex = private_text(key_file, limit=65).removesuffix("\n")
    if not re.fullmatch(r"[0-9a-f]{64}", key_hex):
        raise ContractError("Key Vault comparison key must encode 32 private bytes")
    return verify_azure_vault_secret(
        "local-operator", binding, ca_file=ca_file, comparison_key=bytes.fromhex(key_hex),
        arm_credential=AzureFileCredential(arm_token_file, ARM_SCOPE),
        vault_credential=AzureFileCredential(vault_token_file, VAULT_SCOPE),
        authorize=lambda actor, candidate: actor == "local-operator" and candidate == binding
        and read_pinned_azure_registration(path, sha256) == value,
    )
