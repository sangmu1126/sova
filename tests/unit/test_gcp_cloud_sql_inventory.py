from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from sova.adapters.gcp_cloud_sql_inventory import CloudSqlBinding, inventory_cloud_sql
from sova.adapters.gcp_rest import GcpRest
from sova.domain.contracts import ContractError, ResourceScope, canonical_json
from sova.interfaces.cli import main


NOW = datetime(2026, 12, 15, tzinfo=UTC)
PROJECT = "registered-project"
INSTANCE = "registered-database"
REGION = "asia-northeast3"
NETWORK = f"projects/{PROJECT}/global/networks/registered-network"
KEY = f"projects/{PROJECT}/locations/{REGION}/keyRings/private-ring/cryptoKeys/private-key"
SCOPE = ResourceScope("tenant", "orders", "google", "database")


def provider_document():
    return {
        "kind": "sql#instance", "project": PROJECT, "name": INSTANCE, "region": REGION,
        "connectionName": f"{PROJECT}:{REGION}:{INSTANCE}", "databaseVersion": "POSTGRES_17", "state": "RUNNABLE",
        "settings": {
            "ipConfiguration": {"privateNetwork": NETWORK, "ipv4Enabled": False, "sslMode": "ENCRYPTED_ONLY",
                                "serverCaMode": "GOOGLE_MANAGED_CAS_CA", "authorizedNetworks": [],
                                "pscConfig": {"pscEnabled": False}},
            "availabilityType": "REGIONAL", "connectorEnforcement": "NOT_REQUIRED", "deletionProtectionEnabled": True,
            "databaseFlags": [{"name": "cloudsql.logical_decoding", "value": "on"}],
            "backupConfiguration": {"enabled": True, "pointInTimeRecoveryEnabled": True, "backupTier": "STANDARD",
                                    "backupRetentionSettings": {"retentionUnit": "COUNT", "retainedBackups": 7},
                                    "transactionLogRetentionDays": 5},
        },
        "diskEncryptionConfiguration": {"kmsKeyName": KEY},
        "diskEncryptionStatus": {"kmsKeyVersionName": KEY + "/cryptoKeyVersions/1"},
        "serverCaCert": {"cert": "private cert ignored"},
    }


def rest(document, *, project=PROJECT, status=200, on_request=lambda: None):
    calls = []

    def request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        on_request()
        return SimpleNamespace(status_code=status, json=lambda: document, content=b"populated")

    return GcpRest(SimpleNamespace(request=request), project), calls


def observe(client, *, authorize=lambda: True, clock=lambda: NOW):
    return inventory_cloud_sql(client, CloudSqlBinding(SCOPE, PROJECT, INSTANCE, REGION, NETWORK, NOW + timedelta(minutes=5)),
                               authorize=authorize, clock=clock)


def test_exact_cloud_sql_get_projects_only_non_authoritative_findings():
    document = provider_document()
    document["settings"]["ipConfiguration"]["privateNetwork"] = "https://www.googleapis.com/compute/v1/" + NETWORK
    client, calls = rest(document)
    value = observe(client)
    assert len(calls) == 1 and calls[0][:2] == (
        "GET", f"https://sqladmin.googleapis.com/v1/projects/{PROJECT}/instances/{INSTANCE}")
    assert "serverCaCert" not in calls[0][2]["params"]["fields"]
    assert value["network"] == {
        "public_ipv4_enabled": False, "registered_private_network_matches": True,
        "private_service_connect_enabled": False, "authorized_network_count": 0, "ssl_mode": "ENCRYPTED_ONLY",
        "server_ca_mode": "GOOGLE_MANAGED_CAS_CA", "connector_enforcement": "NOT_REQUIRED",
    }
    assert value["recovery"]["retained_backups"] == 7 and value["recovery"]["kms_key_version_matches_configuration"]
    assert value["recovery"]["transaction_log_retention_days"] == 5 and value["logical_decoding_declared"]
    assert not value["authorizes_execution"] and value["evidence_boundary"] == "provider_configuration_read"
    assert all(identity not in json.dumps(value) for identity in (KEY, NETWORK, "private cert"))


@pytest.mark.parametrize("field, value", (
    ("project", "other-project"), ("region", "asia-east1"), ("connectionName", "wrong"),
    ("kind", "sql#operation"), ("databaseVersion", "MYSQL_8_4"), ("name", "other-instance"),
))
def test_foreign_or_non_postgres_instance_is_rejected(field, value):
    document = provider_document() | {field: value}
    with pytest.raises(ContractError):
        observe(rest(document)[0])


def test_absent_declarations_are_unknown_and_conflicting_private_network_is_rejected():
    document = provider_document()
    document["settings"] = {"ipConfiguration": {"requireSsl": False}}
    value = observe(rest(document)[0])
    assert all(item is None for item in value["network"].values())
    assert value["recovery"]["point_in_time_recovery_enabled"] is None and value["logical_decoding_declared"] is None
    document["settings"]["ipConfiguration"]["privateNetwork"] = NETWORK + "-other"
    with pytest.raises(ContractError, match="private network differs"):
        observe(rest(document)[0])


def test_expired_revoked_or_unavailable_read_never_emits_results():
    client, calls = rest(provider_document(), project="other-project")
    with pytest.raises(ContractError, match="Current registered"):
        observe(client)
    assert not calls
    times = iter((NOW, NOW + timedelta(minutes=5)))
    with pytest.raises(ContractError, match="scope expired"):
        observe(rest(provider_document())[0], clock=lambda: next(times))
    authorizations = iter((True, False))
    with pytest.raises(ContractError, match="scope expired"):
        observe(rest(provider_document())[0], authorize=lambda: next(authorizations))
    with pytest.raises(ContractError, match=r"unavailable \(HTTP 403\)") as denied:
        observe(rest({"error": {"status": "PERMISSION_DENIED"}}, status=403)[0])
    assert PROJECT not in str(denied.value) and INSTANCE not in str(denied.value)


def test_cli_rechecks_the_private_registration_before_returning_observations(tmp_path, capsys, monkeypatch):
    value = {"version": 1, "scope": {"tenant_id": "tenant", "application_id": "orders", "environment_id": "google",
                                   "resource_id": "database"}, "project": PROJECT, "instance": INSTANCE, "region": REGION,
             "private_network": NETWORK, "valid_until": (datetime.now(UTC) + timedelta(minutes=5)).isoformat()}
    config = tmp_path / "record.json"
    config.touch(mode=0o600)
    config.write_text(json.dumps(value))
    pin = sha256(canonical_json(value, limit=16384).encode()).hexdigest()
    args = ["discover-gcp-cloud-sql", "--registration", str(config), "--registration-sha256", pin]
    monkeypatch.setattr(GcpRest, "default", lambda project: rest(provider_document(), project=project)[0])
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["scope"]["application_id"] == "orders"
    mutated = deepcopy(value)
    mutated["scope"]["application_id"] = "other"
    monkeypatch.setattr(GcpRest, "default", lambda project: rest(
        provider_document(), project=project, on_request=lambda: config.write_text(json.dumps(mutated)))[0])
    assert main(args) != 0
    failure = capsys.readouterr()
    assert not failure.out and "invalid, expired or unreadable registration" in failure.err
