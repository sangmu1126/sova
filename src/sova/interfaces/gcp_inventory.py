"""Read a private operator registration before and after Cloud SQL inspection."""

from datetime import UTC, datetime
from hashlib import sha256

from sova.adapters.gcp_cloud_sql_inventory import CloudSqlBinding, inventory_cloud_sql
from sova.adapters.gcp_rest import GcpRest
from sova.adapters.kubernetes.https import private_text
from sova.domain.contracts import ContractError, ResourceScope, canonical_json, digest
from sova.domain.json_documents import json_document


def collect_registered_cloud_sql(path, expected_sha256):
    digest(expected_sha256)

    def registration():
        data = json_document(private_text(path, limit=16384), 16384)
        if sha256(canonical_json(data, limit=16384).encode()).hexdigest() != expected_sha256:
            raise ContractError("Cloud SQL registration differs from the operator's pin")
        return data

    value = registration()
    fields = {"version", "scope", "project", "instance", "region", "private_network", "valid_until"}
    if (type(value) is not dict or set(value) != fields or type(value["version"]) is not int or value["version"] != 1
            or type(value["scope"]) is not dict
            or set(value["scope"]) != {"tenant_id", "application_id", "environment_id", "resource_id"}
            or type(value["valid_until"]) is not str):
        raise ContractError("Exact Cloud SQL registration version 1 required")
    binding = CloudSqlBinding(ResourceScope(**value["scope"]), value["project"], value["instance"], value["region"],
                              value["private_network"], datetime.fromisoformat(value["valid_until"]))
    return inventory_cloud_sql(GcpRest.default(binding.project), binding, authorize=lambda: registration() == value,
                               clock=lambda: datetime.now(UTC))
