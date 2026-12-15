"""Keep Azure Blob version names in a private, pinned operator manifest."""

from hashlib import sha256

from sova.adapters.azure_arm_inventory import ARM_SCOPE, BLOB_SCOPE, AzureFileCredential
from sova.adapters.azure_blob_inventory import MANIFEST_LIMIT, AzureBlobInventoryBinding, inventory_azure_blob
from sova.adapters.azure_blob_prefix_verification import verify_azure_blob_prefix
from sova.adapters.kubernetes.https import private_text
from sova.adapters.local_output import new_owned_output
from sova.domain.contracts import ContractError, canonical_json
from sova.domain.json_documents import json_document
from sova.interfaces.azure_inventory import decode_azure_arm_registration, read_pinned_azure_registration


def _binding(value, *, expected_source=False):
    fields = {"container", "prefix", "max_versions", "ca_sha256"}
    keys = {"version", "arm", *fields}
    if expected_source:
        keys.add("source_manifest_sha256")
    if (type(value) is not dict or set(value) != keys
            or type(value["version"]) is not int or value["version"] != 1):
        raise ContractError("Exact Azure Blob inventory registration required")
    return AzureBlobInventoryBinding(decode_azure_arm_registration(value["arm"]), **{field: value[field] for field in fields})


def inventory_registered_blob(path, pin, arm_token_file, blob_token_file, ca_file, output):
    value = read_pinned_azure_registration(path, pin)
    exact = _binding(value)
    with new_owned_output(output, label="Azure Blob version inventory") as destination:
        report = inventory_azure_blob(
            "local-operator", exact, ca_file=ca_file, arm_credential=AzureFileCredential(arm_token_file, ARM_SCOPE),
            blob_credential=AzureFileCredential(blob_token_file, BLOB_SCOPE),
            authorize=lambda actor, binding: actor == "local-operator" and binding == exact
            and read_pinned_azure_registration(path, pin) == value,
        )
        raw = canonical_json(report, limit=MANIFEST_LIMIT).encode()
        destination.write(raw)
    return {"manifest_sha256": sha256(raw).hexdigest(), "version_count": len(report["versions"]),
            "current_versions": sum(row["current"] for row in report["versions"]), "authorizes_execution": False}


def compare_registered_blob_prefix(path, pin, arm_token_file, blob_token_file, ca_file, source_file):
    value = read_pinned_azure_registration(path, pin)
    exact = _binding(value, expected_source=True)
    source = json_document(private_text(source_file, limit=65536), 65536)
    return verify_azure_blob_prefix("local-operator", exact, source, value["source_manifest_sha256"], ca_file=ca_file,
        arm_credential=AzureFileCredential(arm_token_file, ARM_SCOPE), blob_credential=AzureFileCredential(blob_token_file, BLOB_SCOPE),
        authorize=lambda actor, binding: actor == "local-operator" and binding == exact
        and read_pinned_azure_registration(path, pin) == value)
