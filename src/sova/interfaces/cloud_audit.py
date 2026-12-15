"""Read a registered cloud audit scope and append observations using a dedicated login."""

from collections import Counter
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import re

from sova.adapters.kubernetes.https import private_text
from sova.domain.contracts import ContractError, digest, identifier
from sova.domain.json_documents import json_document


class AuditCollectionIncomplete(ContractError):
    """Sanitized progress for a failed run that may have appended some events."""

    def __init__(self, stage):
        self.stage = stage
        super().__init__("Cloud audit collection incomplete")


def registration(path, expected_digest):
    raw = private_text(path, limit=32_768)
    if sha256(raw.encode()).hexdigest() != digest(expected_digest):
        raise ContractError("Audit registration digest mismatch")
    document = json_document(raw, limit=32_768)
    if type(document) is not dict:
        raise ContractError("Audit registration object required")
    shared = {"provider", "tenant_id", "application_id", "collector_id", "lookback_minutes", "resources"}
    provider = document.get("provider")
    provider_fields = {"aws": {"account_id", "region"}, "gcp": {"project"}, "azure": {"subscription_id"}}
    if type(provider) is not str or provider not in provider_fields or set(document) != shared | provider_fields[provider]:
        raise ContractError("Exact cloud audit registration fields required")
    if provider == "aws":
        if not re.fullmatch(r"[0-9]{12}", identifier(document["account_id"], limit=12)):
            raise ContractError("Registered AWS account required")
        if not re.fullmatch(r"[a-z]{2}(?:-[a-z][a-z0-9]*)+-[1-9][0-9]*", identifier(document["region"], limit=40)):
            raise ContractError("Registered AWS region required")
    elif provider == "gcp" and not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", identifier(document["project"], limit=30)):
        raise ContractError("Registered Google Cloud project required")
    for field in ("tenant_id", "application_id", "collector_id"):
        identifier(document[field], field, limit=160 if field == "collector_id" else 256)
    minutes, resources = document["lookback_minutes"], document["resources"]
    if type(minutes) is not int or not 1 <= minutes <= 1440 or type(resources) is not dict or not 1 <= len(resources) <= 20:
        raise ContractError("Bounded audit lookback and one to twenty resource bindings required")
    for name, binding in resources.items():
        identifier(name, "provider resource", limit=512)
        if type(binding) is not list or len(binding) != 2 or '"' in name or "\\" in name:
            raise ContractError("Expected registered environment and resource UID")
        identifier(binding[0], "environment_id")
        identifier(binding[1], "resource_uid")
    if provider == "azure":
        from sova.adapters.azure_activity_collector import activity_resource

        paths = {activity_resource(document["subscription_id"], name) for name in resources}
        if len(paths) != len(resources):
            raise ContractError("Azure Activity Log resource registrations must be distinct")
    return document


def connection_factory(path):
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    try:
        dsn = conninfo_to_dict(private_text(path, limit=8192).strip())
    except psycopg.Error:
        raise ContractError("Invalid private observation DSN") from None
    if (dsn.get("sslmode") != "verify-full" or not all(dsn.get(key) for key in
            ("host", "port", "dbname", "user", "sslrootcert")) or "service" in dsn
            or dsn["host"].startswith("/") or any("," in dsn.get(key, "") for key in ("host", "hostaddr", "port"))):
        raise ContractError("One certificate and hostname-verified observation database is required")
    dsn.update(connect_timeout=5, gssencmode="disable",
               options="-c statement_timeout=5000 -c lock_timeout=1500 -c idle_in_transaction_session_timeout=5000")

    def connect():
        conn = psycopg.connect(**dsn)
        if not conn.pgconn.ssl_in_use or conn.info.user != dsn["user"] or conn.info.dbname != dsn["dbname"]:
            conn.close()
            raise ContractError("Observation database identity or verified transport changed")
        return conn

    return connect


def provider_collector(document, aws_profile, options):
    if document["provider"] == "aws":
        import boto3
        from botocore.config import Config
        from sova.adapters.aws_cloudtrail_collector import AwsCloudTrailCollector

        session = boto3.Session(profile_name=aws_profile, region_name=document["region"])
        limits = Config(connect_timeout=5, read_timeout=15, retries={"total_max_attempts": 4, "mode": "standard"},
                        ignore_configured_endpoint_urls=True)
        identity = session.client("sts", config=limits).get_caller_identity()
        if identity.get("Account") != document["account_id"]:
            raise ContractError("Audit reader AWS account does not match its registration")
        return AwsCloudTrailCollector(cloudtrail=session.client("cloudtrail", config=limits), **options)

    if document["provider"] == "azure":
        from sova.adapters.azure_activity_collector import AzureActivityCollector

        if aws_profile is not None:
            raise ContractError("AWS profile cannot be used for an Azure Activity Log reader")
        return AzureActivityCollector(subscription_id=document["subscription_id"], **options)

    from sova.adapters.gcp_audit_log_collector import GcpAuditLogCollector
    from sova.adapters.gcp_rest import GcpRest

    if aws_profile is not None:
        raise ContractError("AWS profile cannot be used for a Google Cloud audit reader")
    return GcpAuditLogCollector(rest=GcpRest.default(document["project"]), **options)


def collect(path, expected_digest, dsn_path, *, aws_profile=None, azure_token_file=None):
    from sova.adapters.postgres_change_feed import PostgresExternalChangeObserver

    stage = "registration"
    try:
        document = registration(path, expected_digest)
        provider = document["provider"]
        if (provider == "azure") != (azure_token_file is not None):
            raise ContractError("An Azure ARM token file is required exactly for Azure Activity Logs")
        feed = PostgresExternalChangeObserver(connection_factory(dsn_path))
        options = {key: document[key] for key in ("tenant_id", "application_id", "collector_id", "resources")}
        stage = "database_binding"
        feed.require_bindings(provider=provider, **options)
        options.update(feed=feed, clock=lambda: datetime.now(UTC), lookback=timedelta(minutes=document["lookback_minutes"]))
        stage = "provider_connection"
        if provider == "azure":
            from sova.adapters.azure_arm_inventory import ARM_SCOPE, AzureFileCredential

            options.update(credential=AzureFileCredential(azure_token_file, ARM_SCOPE),
                           authorize=lambda: registration(path, expected_digest) == document)
        collector = provider_collector(document, aws_profile, options)
        stage = "inventory_and_append"
        counts = Counter(str(event.kind) for event in collector.poll())
    except Exception:
        raise AuditCollectionIncomplete(stage) from None
    return {"provider": provider, "new_observations": sum(counts.values()), "counts_by_kind": dict(counts),
            "coverage": "UNKNOWN", "observational_only": True, "authorizes_execution": False}
