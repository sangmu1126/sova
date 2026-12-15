"""Operator command for independently comparing one registered Azure Blob version."""

from sova.adapters.azure_arm_inventory import ARM_SCOPE, BLOB_SCOPE, AzureFileCredential
from sova.adapters.azure_blob_verification import AzureBlobReadBinding, verify_azure_blob
from sova.domain.contracts import ContractError
from sova.interfaces.azure_inventory import decode_azure_arm_registration, read_pinned_azure_registration


def observe_registered_blob(path, sha256, arm_token_file, blob_token_file, ca_file):
    value = read_pinned_azure_registration(path, sha256)
    fields = {"container", "blob", "version_id", "etag", "content_sha256", "size", "ca_sha256"}
    if (type(value) is not dict or set(value) != {"version", "arm", *fields}
            or type(value["version"]) is not int or value["version"] != 1):
        raise ContractError("Exact Azure Blob registration version 1 required")
    exact = AzureBlobReadBinding(decode_azure_arm_registration(value["arm"]), **{field: value[field] for field in fields})
    return verify_azure_blob(
        "local-operator", exact, ca_file=ca_file,
        arm_credential=AzureFileCredential(arm_token_file, ARM_SCOPE),
        blob_credential=AzureFileCredential(blob_token_file, BLOB_SCOPE),
        authorize=lambda actor, binding: actor == "local-operator" and binding == exact
        and read_pinned_azure_registration(path, sha256) == value,
    )
