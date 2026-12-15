"""Project one authorized Cloud SQL for PostgreSQL instance into safe findings."""

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import re

from sova.adapters.gcp_rest import GcpApiError
from sova.domain.contracts import ContractError, ResourceScope, utc


_PROJECT = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
_INSTANCE = re.compile(r"[a-z](?:[a-z0-9-]{0,96}[a-z0-9])?")
_REGION = re.compile(r"[a-z]+-[a-z]+[1-9][0-9]*")
_POSTGRES_VERSION = re.compile(r"POSTGRES_[1-9][0-9]*(?:_[0-9]+)?")
_NETWORK = re.compile(r"projects/(?:[0-9]{6,24}|[a-z][a-z0-9-]{4,28}[a-z0-9])/global/networks/"
                      r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
_KMS_KEY = re.compile(r"projects/[a-zA-Z0-9-]{1,64}/locations/[a-z0-9-]{1,64}/"
                      r"keyRings/[a-zA-Z0-9_-]{1,63}/cryptoKeys/[a-zA-Z0-9_-]{1,63}")
_FIELDS = (
    "kind,name,project,region,connectionName,databaseVersion,state,"
    "settings(availabilityType,connectorEnforcement,deletionProtectionEnabled,"
    "ipConfiguration(ipv4Enabled,privateNetwork,sslMode,serverCaMode,authorizedNetworks(value),pscConfig(pscEnabled)),"
    "backupConfiguration(enabled,pointInTimeRecoveryEnabled,transactionLogRetentionDays,backupTier,"
    "backupRetentionSettings(retentionUnit,retainedBackups)),databaseFlags(name,value)),"
    "diskEncryptionConfiguration(kmsKeyName),diskEncryptionStatus(kmsKeyVersionName)"
)


@dataclass(frozen=True, slots=True)
class CloudSqlBinding:
    scope: ResourceScope
    project: str
    instance: str
    region: str
    private_network: str | None
    valid_until: datetime

    def __post_init__(self):
        if (not isinstance(self.scope, ResourceScope) or not _matches(_PROJECT, self.project)
                or not _matches(_INSTANCE, self.instance) or not _matches(_REGION, self.region)
                or (self.private_network is not None and not _matches(_NETWORK, self.private_network))):
            raise ContractError("An exact Cloud SQL project, PostgreSQL instance and network scope is required")
        object.__setattr__(self, "valid_until", utc(self.valid_until))


def _matches(pattern, value):
    return type(value) is str and pattern.fullmatch(value) is not None


def _section(body, key):
    value = body.get(key)
    return value if type(value) is dict else {}


def _boolean(value):
    return value if type(value) is bool else None


def _one_of(value, *options):
    return value if type(value) is str and value in options else None


def _positive(value, maximum):
    return value if type(value) is int and 0 < value <= maximum else None


def _network_findings(settings, binding):
    ip = _section(settings, "ipConfiguration")
    network = ip.get("privateNetwork")
    if type(network) is str:
        network = network.removeprefix("https://www.googleapis.com/compute/v1/")
    if network is not None and not _matches(_NETWORK, network):
        raise ContractError("Cloud SQL returned a malformed private network")
    if network is not None and binding.private_network is not None and network != binding.private_network:
        raise ContractError("Cloud SQL private network differs from the registered network")
    networks = ip.get("authorizedNetworks")
    if networks is not None and (type(networks) is not list or len(networks) > 4096
            or any(type(network) is not dict or type(network.get("value")) is not str for network in networks)):
        raise ContractError("Cloud SQL returned malformed authorized networks")
    return {
        "public_ipv4_enabled": _boolean(ip.get("ipv4Enabled")),
        "registered_private_network_matches": (network == binding.private_network
                                               if network is not None and binding.private_network is not None else None),
        "private_service_connect_enabled": _boolean(_section(ip, "pscConfig").get("pscEnabled")),
        "authorized_network_count": len(networks) if networks is not None else None,
        "ssl_mode": _one_of(ip.get("sslMode"), "ALLOW_UNENCRYPTED_AND_ENCRYPTED", "ENCRYPTED_ONLY",
                            "TRUSTED_CLIENT_CERTIFICATE_REQUIRED"),
        "server_ca_mode": _one_of(ip.get("serverCaMode"), "GOOGLE_MANAGED_INTERNAL_CA", "GOOGLE_MANAGED_CAS_CA",
                                  "CUSTOMER_MANAGED_CAS_CA"),
        "connector_enforcement": _one_of(settings.get("connectorEnforcement"), "REQUIRED", "NOT_REQUIRED"),
    }


def _recovery_findings(settings, document):
    backup = _section(settings, "backupConfiguration")
    retention = _section(backup, "backupRetentionSettings")
    enabled, pitr = _boolean(backup.get("enabled")), _boolean(backup.get("pointInTimeRecoveryEnabled"))
    key = _section(document, "diskEncryptionConfiguration").get("kmsKeyName")
    version = _section(document, "diskEncryptionStatus").get("kmsKeyVersionName")
    key_matches = None
    if _matches(_KMS_KEY, key) and type(version) is str:
        key_matches = re.fullmatch(re.escape(key) + r"/cryptoKeyVersions/[1-9][0-9]*", version) is not None
    return {
        "availability_type": _one_of(settings.get("availabilityType"), "ZONAL", "REGIONAL"),
        "automated_backups_enabled": enabled,
        "backup_tier": _one_of(backup.get("backupTier"), "STANDARD", "ENHANCED"),
        "retained_backups": (_positive(retention.get("retainedBackups"), 366)
                             if enabled and retention.get("retentionUnit") == "COUNT" else None),
        "point_in_time_recovery_enabled": pitr,
        "transaction_log_retention_days": _positive(backup.get("transactionLogRetentionDays"), 35) if pitr else None,
        "deletion_protection_enabled": _boolean(settings.get("deletionProtectionEnabled")),
        "kms_key_version_matches_configuration": key_matches,
    }


def _logical_decoding(settings):
    flags = settings.get("databaseFlags")
    if flags is None:
        return None
    if type(flags) is not list or len(flags) > 512 or any(type(flag) is not dict for flag in flags):
        raise ContractError("Cloud SQL database flag inventory is malformed")
    values = [flag.get("value") for flag in flags if flag.get("name") == "cloudsql.logical_decoding"]
    if len(values) > 1:
        raise ContractError("Cloud SQL logical decoding flag is ambiguous")
    return {"on": True, "off": False}.get(values[0]) if values and type(values[0]) is str else None


def inventory_cloud_sql(client, binding, *, authorize, clock):
    started = utc(clock())
    if (client.project != binding.project or not started < binding.valid_until <= started + timedelta(days=1)
            or not authorize()):
        raise ContractError("Current registered Cloud SQL read access is required")
    try:
        document = client.get(f"https://sqladmin.googleapis.com/v1/projects/{binding.project}/instances/{binding.instance}",
                              params={"fields": _FIELDS})
    except GcpApiError as error:
        raise ContractError(f"Registered Cloud SQL configuration unavailable (HTTP {error.status})") from None
    expected = {"kind": "sql#instance", "name": binding.instance, "region": binding.region, "project": binding.project,
                "connectionName": f"{binding.project}:{binding.region}:{binding.instance}"}
    if type(document) is not dict or any(document.get(key) != value for key, value in expected.items()):
        raise ContractError("Cloud SQL returned a different instance or region")
    if not _matches(_POSTGRES_VERSION, document.get("databaseVersion")):
        raise ContractError("The registered Cloud SQL instance is not PostgreSQL")
    observed = utc(clock())
    if not started <= observed < binding.valid_until or not authorize():
        raise ContractError("Cloud SQL read scope expired or changed during collection")
    settings = _section(document, "settings")
    return {
        "scope": asdict(binding.scope), "provider": "gcp", "backend": "cloud-sql-postgres",
        "observed_at": observed.isoformat(), "version": document["databaseVersion"],
        "state": _one_of(document.get("state"), "RUNNABLE", "SUSPENDED", "PENDING_CREATE", "MAINTENANCE", "FAILED"),
        "network": _network_findings(settings, binding), "recovery": _recovery_findings(settings, document),
        "logical_decoding_declared": _logical_decoding(settings),
        "evidence_boundary": "provider_configuration_read", "authorizes_execution": False,
    }
