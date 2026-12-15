"""Operator entry point for a pinned Azure ARM resource observation."""

from datetime import datetime
import hashlib
from sova.adapters.azure_arm_inventory import ARM_SCOPE, DIAGNOSTIC_RESOURCES, AzureArmBinding, AzureArmInventory, AzureFileCredential, AzureResourceKind
from sova.adapters.azure_container_revision import AzureContainerRevision
from sova.adapters.kubernetes.https import private_text
from sova.domain.contracts import ContractError, ResourceScope, canonical_json, digest
from sova.domain.json_documents import json_document


def collect_registered_azure(path, sha256, token_file):
    value = read_pinned_azure_registration(path, sha256)
    bound = decode_azure_arm_registration(value)
    reader = AzureArmInventory(credential=AzureFileCredential(token_file, ARM_SCOPE),
                              authorize=lambda actor, binding: actor == "local-operator" and binding == bound
                              and read_pinned_azure_registration(path, sha256) == value)
    return reader.collect("local-operator", bound)


def read_pinned_azure_registration(path, sha256):
    digest(sha256)
    data = json_document(private_text(path, limit=16384), 16384)
    if hashlib.sha256(canonical_json(data, limit=16384).encode()).hexdigest() != sha256:
        raise ContractError("Azure registration differs from the operator's pin")
    return data


def decode_azure_arm_registration(value):
    if type(value) is not dict:
        raise ContractError("Exact Azure registration version 1 required")
    fields = {"version", "scope", "subscription", "resource_group", "kind", "name", "region", "valid_until"}
    required = fields
    if value.get("kind") == AzureResourceKind.FOUNDRY_DEPLOYMENT:
        required |= {"account"}
    elif isinstance(value.get("kind"), str) and value["kind"] in DIAGNOSTIC_RESOURCES and "diagnostics" in value:
        required |= {"diagnostics"}
    elif value.get("kind") == AzureResourceKind.STORAGE_ACCOUNT and "inspect_blob_service" in value:
        required |= {"inspect_blob_service"}
    elif value.get("kind") == AzureResourceKind.CONTAINER_APP and "container_revision" in value:
        required |= {"container_revision"}
    private_link = {"private_endpoint_id", "private_endpoint_address"}
    if (value.get("kind") in (AzureResourceKind.FOUNDRY_DEPLOYMENT, AzureResourceKind.STORAGE_ACCOUNT,
                              AzureResourceKind.KEY_VAULT)
            and value.keys() & private_link):
        required |= private_link
        if any(type(value.get(field)) is not str for field in private_link):
            raise ContractError("Exact Azure Private Link registration required")
    if (set(value) != required
            or type(value["version"]) is not int or value["version"] != 1 or type(value["scope"]) is not dict
            or set(value["scope"]) != {"tenant_id", "application_id", "environment_id", "resource_id"}
            or type(value["valid_until"]) is not str):
        raise ContractError("Exact Azure registration version 1 required")
    diagnostics = value.get("diagnostics", {})
    if "diagnostics" in value and (type(diagnostics) is not dict or set(diagnostics) != {"name", "workspace_resource_id"}
                                   or any(type(item) is not str for item in diagnostics.values())):
        raise ContractError("Exact Azure diagnostics registration required")
    revision = AzureContainerRevision.from_document(value["container_revision"]) if "container_revision" in value else None
    return AzureArmBinding(ResourceScope(**value["scope"]), value["subscription"], value["resource_group"],
                            AzureResourceKind(value["kind"]), value["name"], value["region"],
                            datetime.fromisoformat(value["valid_until"]), account=value.get("account"),
                            diagnostic_name=diagnostics.get("name"), diagnostic_workspace_id=diagnostics.get("workspace_resource_id"),
                            inspect_blob_service=value.get("inspect_blob_service", False),
                            private_endpoint_id=value.get("private_endpoint_id"),
                            private_endpoint_address=value.get("private_endpoint_address"),
                            container_revision=revision)
