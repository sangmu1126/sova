"""Compare the current bytes of a registered Azure prefix with a pinned source manifest."""

import asyncio
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from sova.adapters.azure_blob_inventory import AzureBlobInventoryBinding, _list_blob_versions
from sova.adapters.azure_blob_verification import AzureBlobReadBinding, _read_version, observe_blob_data, registered_blob_name
from sova.domain.contracts import ContractError, canonical_json, digest, identifier


def _expected(binding, source):
    if (type(source) is not dict or set(source) != {"version", "tenant_id", "application_id", "environment_id", "prefix", "objects"}
            or type(source["version"]) is not int or source["version"] != 1 or source["prefix"] != binding.prefix
            or (source["tenant_id"], source["application_id"]) != (binding.account.scope.tenant_id, binding.account.scope.application_id)
            or identifier(source["environment_id"]) == binding.account.scope.environment_id
            or type(source["objects"]) is not list or len(source["objects"]) > 32):
        raise ContractError("An exact, independently captured source object manifest is required")
    expected = {}
    for item in source["objects"]:
        if type(item) is not dict or set(item) != {"blob", "size", "content_sha256"}:
            raise ContractError("Every source object must include its byte count and SHA-256")
        name, size = item["blob"], item["size"]
        registered_blob_name(binding.container, name)
        if not name.startswith(binding.prefix) or name in expected or type(size) is not int or not 0 <= size <= 32 * 1024**2:
            raise ContractError("Source object falls outside the bounded Azure prefix verification")
        expected[name] = size, digest(item["content_sha256"])
    if sum(size for size, _ in expected.values()) > 32 * 1024**2:
        raise ContractError("Source manifest exceeds the byte verification budget")
    return expected


def verify_azure_blob_prefix(actor, binding, source, source_sha256, *, arm_credential, blob_credential, ca_file, authorize,
                             clock=lambda: datetime.now(UTC), inventory_transport=None, blob_transport=None):
    if not isinstance(binding, AzureBlobInventoryBinding):
        raise ContractError("Typed Azure Blob prefix registration required")
    expected = _expected(binding, source)
    if sha256(canonical_json(source, limit=65536).encode()).hexdigest() != digest(source_sha256):
        raise ContractError("Source object manifest differs from its pin")

    async def compare(token, tls, _now, budget, transport, require_current):
        async with asyncio.timeout(budget):
            initial = await _list_blob_versions(binding, token, tls, budget, transport, require_current)
            current = {row["blob"]: row for row in initial if row["current"]}
            if current.keys() != expected.keys() or any(row["size"] != expected[name][0] for name, row in current.items()):
                raise ContractError("Current Azure objects and sizes differ from the source manifest")
            for name, row in current.items():
                size, content = expected[name]
                item = AzureBlobReadBinding(binding.account, binding.container, name, row["version_id"], row["etag"],
                                            content, size, binding.ca_sha256)
                await _read_version(item, token, tls, require_current(), budget, transport)
            final = await _list_blob_versions(binding, token, tls, budget, transport, require_current)
            if initial != final:
                raise ContractError("Azure Blob versions changed during the byte comparison")
        return list(current.values())

    matched, facts, finished, valid_until = observe_blob_data(actor, binding, compare, arm_credential=arm_credential,
        blob_credential=blob_credential, ca_file=ca_file, authorize=authorize, clock=clock,
        inventory_transport=inventory_transport, blob_transport=blob_transport)
    destination = {"account_id": binding.account.resource_id, "container": binding.container,
                   "prefix": binding.prefix, "current_versions": matched}
    return {"source_manifest_sha256": source_sha256, "destination_versions_sha256": sha256(canonical_json(destination).encode()).hexdigest(),
            "arm_observation_sha256": facts["observation_sha256"], "objects_verified": len(matched),
            "bytes_verified": sum(size for size, _ in expected.values()), "observed_at": finished.isoformat(),
            "valid_until": min(valid_until, finished + timedelta(minutes=10)).isoformat(), "authorizes_execution": False}
