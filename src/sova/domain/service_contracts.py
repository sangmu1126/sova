"""Bounded, immutable requirements; normalization is never registration or approval.

The alpha format preserves all accepted fields in its digest. Identity/incident
extensions are retained but explicitly unevaluated by this first compiler stage.
No runtime observation is inferred from a service owner's requirements.
"""

from dataclasses import dataclass
from enum import StrEnum
import hashlib

from sova.domain.json_documents import json_document
from sova.domain.contracts import ContractError, canonical_json, digest, identifier
from sova.domain import (
    ai_dispatch_evidence, ai_quality_evidence, audit_continuity, azure_blob_parity, azure_vault_parity,
    harbor_runtime_evidence, priced_comparison,
)
from sova.domain.post_change_slo import check_policy as check_post_change_slo
from sova.domain.retained_restore import check_policy as check_retained_restore
from sova.domain.telemetry_window import POLICY_FIELD as TELEMETRY_WINDOW, check_policy as check_telemetry_window


MAX_CONTRACT_BYTES = 65536
MAX_SAFE_INTEGER = 2**53 - 1
MAX_CLIENT_WORKLOAD_REQUESTS = 10000


def first_upload_deadline(profile):
    """Return the unit and exact value of the one registered deadline, if any."""
    if profile is None:
        return None
    if type(profile) is not dict:
        raise ContractError("A structured client workload profile is required")
    values = [(unit, profile[f"max_first_upload_delay_{unit}"]) for unit in ("ms", "us")
              if f"max_first_upload_delay_{unit}" in profile]
    if len(values) > 1:
        raise ContractError("Initial transmission must use one deadline unit")
    if values:
        unit, value = values[0]
        maximum = 60_000 if unit == "ms" else 60_000_000
        if type(value) is not int or not 1 <= value <= maximum:
            raise ContractError("Initial transmission deadline exceeds the supported bound")
        return unit, value
    return None


def registered_offer_schedule(profile):
    if profile is None:
        return None
    if type(profile) is not dict:
        raise ContractError("A structured client workload profile is required")
    if "offer_schedule" not in profile:
        return None
    schedule = profile["offer_schedule"]
    _object(schedule, ("interval_us", "client_processes"))
    interval, clients = schedule["interval_us"], schedule["client_processes"]
    _integer(interval, minimum=1)
    _integer(clients, minimum=1)
    requests = profile.get("scheduled_requests")
    _integer(requests, minimum=1)
    if (interval > 60_000_000 or clients > min(16, requests)
            or first_upload_deadline(profile) is None):
        raise ContractError("A bounded offer schedule requires a registered transmission deadline")
    return interval, clients


class MigrationProfile(StrEnum):
    OBSERVE = "OBSERVE"
    PREPARE = "PREPARE"
    SINGLE_AUTHORITY = "PLANNED_SINGLE_AUTHORITY"
    PARTITIONED = "PARTITIONED_HANDOFF"
    REVERSE = "REVERSE_MIGRATION"
    FAILBACK = "FAILBACK"
    DISASTER_RECOVERY = "DISASTER_RECOVERY"


EXTENSIONS = frozenset(
    (
        "identity",
        "security_hold_policy",
        "evidence_freshness",
        "incident_recovery_objectives",
    )
)


def _object(value, required, optional=()):
    if type(value) is not dict or not set(required) <= set(value) <= set(
        required
    ) | set(optional):
        raise ContractError("Service contract fields do not match the schema")


def _text(value, *, limit=256):
    return identifier(value, "service contract value", limit=limit)


def _boolean(value):
    if type(value) is not bool:
        raise ContractError("Service contract boolean required")


def _integer(value, minimum=0):
    if type(value) is not int or not minimum <= value <= MAX_SAFE_INTEGER:
        raise ContractError("Bounded service contract integer required")


def _texts(value, *, minimum=1):
    if type(value) is not list or not minimum <= len(value) <= 256:
        raise ContractError("Bounded service contract list required")
    for item in value:
        _text(item)
    if len(value) != len(set(value)):
        raise ContractError("Duplicate service contract item")


def _records(value, fields, *, minimum=0):
    if type(value) is not list or not minimum <= len(value) <= 256:
        raise ContractError("Bounded service contract records required")
    ids = set()
    for item in value:
        _object(item, fields)
        for key in fields:
            _text(item[key], limit=2048 if key == "description" else 256)
        if item["id"] in ids:
            raise ContractError("Duplicate service contract record")
        ids.add(item["id"])


def _json_numbers(value):
    # Alpha canonical encoding is deliberately narrower than arbitrary JSON/JCS.
    # Large precise quantities are strings, never rounded floating-point values.
    if type(value) is float:
        raise ContractError("Floating point quantities are not supported")
    if type(value) is int:
        _integer(value)
    elif type(value) is dict:
        for item in value.values():
            _json_numbers(item)
    elif type(value) is list:
        for item in value:
            _json_numbers(item)


def _protection_policies(policies):
    if type(policies) is not list or not 1 <= len(policies) <= 64:
        raise ContractError("Bounded directional protection policy list required")
    directions = set()
    for policy in policies:
        _object(policy, ("source_environment", "target_environment", "policy_sha256"))
        source = _text(policy["source_environment"])
        target = _text(policy["target_environment"])
        digest(policy["policy_sha256"])
        if source == target or (source, target) in directions:
            raise ContractError("Unique directional protection policy required")
        directions.add((source, target))


def _validate(data):
    _object(data, ("apiVersion", "kind", "metadata", "spec"))
    if (
        data["apiVersion"] != "migration.platform/v1alpha1"
        or data["kind"] != "ServiceContract"
    ):
        raise ContractError("Unsupported service contract version or kind")
    metadata, spec = data["metadata"], data["spec"]
    _object(metadata, ("tenant_id", "id", "revision"))
    _text(metadata["tenant_id"])
    _text(metadata["id"])
    _integer(metadata["revision"], 1)
    _object(
        spec,
        (
            "owner",
            "acknowledgment_semantics",
            "business",
            "migration",
            "data",
            "availability",
            "security",
            "residency",
            "operations",
            "approval",
            "exit",
        ),
        EXTENSIONS,
    )
    _text(spec["owner"])
    ack = spec["acknowledgment_semantics"]
    _object(ack, ("accepted", "completed"))
    _text(ack["accepted"])
    _text(ack["completed"])
    business = spec["business"]
    _object(business, ("invariants", "external_effects"))
    _records(business["invariants"], ("id", "description"), minimum=1)
    _records(
        business["external_effects"],
        ("id", "idempotency", "result_lookup", "on_unknown"),
    )
    migration = spec["migration"]
    _object(migration, ("profile", "units"))
    try:
        MigrationProfile(migration["profile"])
    except (TypeError, ValueError) as exc:
        raise ContractError("Unsupported migration profile") from exc
    units = migration["units"]
    if type(units) is not dict:
        raise ContractError("Migration unit contract required")
    if units.get("mode") == "whole_service":
        _object(units, ("mode",))
    elif units.get("mode") == "verified_partition":
        _object(
            units,
            (
                "mode",
                "partition_key",
                "partition_contract_ref",
                "reject_cross_partition_transactions",
            ),
        )
        _text(units["partition_key"])
        _text(units["partition_contract_ref"])
        if units["reject_cross_partition_transactions"] is not True:
            raise ContractError(
                "Verified partition must reject cross-partition transactions"
            )
    else:
        raise ContractError("Unsupported migration unit mode")
    data_rules = spec["data"]
    _object(
        data_rules,
        ("protected_sets", "preserve_completed_operations", "comparison_contract_ref"),
    )
    _texts(data_rules["protected_sets"])
    _boolean(data_rules["preserve_completed_operations"])
    _text(data_rules["comparison_contract_ref"])
    availability = spec["availability"]
    _object(
        availability,
        (
            "max_write_admission_pause_ms",
            "max_client_completion_wait_ms",
            "latency_budget_ref",
            "read_consistency_during_handoff",
        ),
        ("min_fenced_intake_receipts", "client_workload_profile", "post_change_slo", TELEMETRY_WINDOW),
    )
    for key in ("max_write_admission_pause_ms", "max_client_completion_wait_ms"):
        _integer(availability[key])
    _text(availability["latency_budget_ref"])
    _text(availability["read_consistency_during_handoff"])
    if "client_workload_profile" in availability:
        profile = availability["client_workload_profile"]
        _object(profile, ("sha256", "scheduled_requests"),
                ("max_first_upload_delay_ms", "max_first_upload_delay_us", "offer_schedule"))
        digest(profile["sha256"])
        _integer(profile["scheduled_requests"], minimum=1)
        if profile["scheduled_requests"] > MAX_CLIENT_WORKLOAD_REQUESTS:
            raise ContractError("Client workload profile exceeds the supported request count")
        first_upload_deadline(profile)
        registered_offer_schedule(profile)
    if "min_fenced_intake_receipts" in availability:
        minimum = availability["min_fenced_intake_receipts"]
        _integer(minimum, minimum=1)
        profile = availability.get("client_workload_profile", {})
        if minimum > profile.get("scheduled_requests", MAX_CLIENT_WORKLOAD_REQUESTS):
            raise ContractError("Fenced intake sample requirement exceeds the supported workload bound")
    security = spec["security"]
    _object(security, ("required_controls",), ("protection_policies", "program_gate_required"))
    _texts(security["required_controls"])
    if "program_gate_required" in security:
        _boolean(security["program_gate_required"])
    if "min_fenced_intake_receipts" in availability and security.get("program_gate_required") is not True:
        raise ContractError("Fenced intake verification requires the independent migration program gate")
    if "client_workload_profile" in availability and security.get("program_gate_required") is not True:
        raise ContractError("A pinned client workload profile requires the independent migration program gate")
    if "post_change_slo" in availability:
        if security.get("program_gate_required") is not True:
            raise ContractError("Post-change SLO verification requires the independent migration program gate")
        check_post_change_slo(availability["post_change_slo"])
    if TELEMETRY_WINDOW in availability:
        if security.get("program_gate_required") is not True:
            raise ContractError("Current telemetry verification requires the independent migration program gate")
        check_telemetry_window(availability[TELEMETRY_WINDOW])
    if "protection_policies" in security:
        _protection_policies(security["protection_policies"])
    _object(spec["residency"], ("business_data", "backups", "audit", "ai_inputs"))
    for key, value in spec["residency"].items():
        _texts(value, minimum=0 if key == "ai_inputs" else 1)
    operations = spec["operations"]
    _object(operations, ("restore_test_required", "source_retirement_requires_separate_approval"),
            ("retained_restore", azure_blob_parity.POLICY_FIELD, azure_vault_parity.POLICY_FIELD, ai_dispatch_evidence.POLICY_FIELD,
             ai_quality_evidence.POLICY_FIELD,
             harbor_runtime_evidence.POLICY_FIELD, priced_comparison.POLICY_FIELD, audit_continuity.POLICY_FIELD))
    for field in ("restore_test_required", "source_retirement_requires_separate_approval"):
        _boolean(operations[field])
    if "retained_restore" in operations:
        if not operations["restore_test_required"] or security.get("program_gate_required") is not True:
            raise ContractError("Retained restore evidence requires a restore test and the independent program gate")
        check_retained_restore(operations["retained_restore"])
    if azure_blob_parity.POLICY_FIELD in operations:
        if security.get("program_gate_required") is not True:
            raise ContractError("Azure Blob parity requires the independent migration program gate")
        azure_blob_parity.check_policy(operations[azure_blob_parity.POLICY_FIELD])
    if azure_vault_parity.POLICY_FIELD in operations:
        if security.get("program_gate_required") is not True:
            raise ContractError("Azure Key Vault parity requires the independent migration program gate")
        azure_vault_parity.check_policy(operations[azure_vault_parity.POLICY_FIELD])
    if ai_dispatch_evidence.POLICY_FIELD in operations:
        if security.get("program_gate_required") is not True:
            raise ContractError("AI dispatch evidence requires the independent migration program gate")
        ai_dispatch_evidence.check_policy(operations[ai_dispatch_evidence.POLICY_FIELD])
    if ai_quality_evidence.POLICY_FIELD in operations:
        if ai_dispatch_evidence.POLICY_FIELD not in operations:
            raise ContractError("AI quality requires same-run provider dispatch evidence")
        ai_quality_evidence.check_policy(operations[ai_quality_evidence.POLICY_FIELD], operations[ai_dispatch_evidence.POLICY_FIELD])
    if harbor_runtime_evidence.POLICY_FIELD in operations:
        if security.get("program_gate_required") is not True:
            raise ContractError("Harbor runtime evidence requires the independent migration program gate")
        harbor_runtime_evidence.check_policy(operations[harbor_runtime_evidence.POLICY_FIELD])
    if priced_comparison.POLICY_FIELD in operations:
        if security.get("program_gate_required") is not True:
            raise ContractError("Priced comparison requires the independent migration program gate")
        priced_comparison.check_policy(operations[priced_comparison.POLICY_FIELD], availability)
    if audit_continuity.POLICY_FIELD in operations:
        if security.get("program_gate_required") is not True:
            raise ContractError("Audit continuity requires the independent migration program gate")
        audit_continuity.check_policy(operations[audit_continuity.POLICY_FIELD])
    _object(spec["approval"], ("separation_of_duties", "high_risk_handoff"))
    _boolean(spec["approval"]["separation_of_duties"])
    _text(spec["approval"]["high_risk_handoff"])
    _object(spec["exit"], ("remove", "allowed_remaining"))
    _texts(spec["exit"]["remove"], minimum=0)
    _texts(spec["exit"]["allowed_remaining"], minimum=0)
    if set(spec["exit"]["remove"]) & set(spec["exit"]["allowed_remaining"]):
        raise ContractError("An exit dependency cannot be both removed and retained")
    for extension in EXTENSIONS & set(spec):
        if type(spec[extension]) is not dict or not spec[extension]:
            raise ContractError("Non-empty extension contract required")
    _json_numbers(data)


@dataclass(frozen=True, slots=True)
class ServiceContract:
    canonical: str

    def __post_init__(self):
        data = json_document(self.canonical, limit=MAX_CONTRACT_BYTES)
        _validate(data)
        object.__setattr__(
            self, "canonical", canonical_json(data, limit=MAX_CONTRACT_BYTES)
        )

    @classmethod
    def from_document(cls, data):
        return cls(canonical_json(data, limit=MAX_CONTRACT_BYTES))

    @property
    def document(self):
        # A fresh copy prevents caller mutation from changing the frozen contract.
        return json_document(self.canonical, limit=MAX_CONTRACT_BYTES)

    @property
    def fingerprint(self):
        return hashlib.sha256(self.canonical.encode()).hexdigest()

    @property
    def tenant_id(self):
        return self.document["metadata"]["tenant_id"]

    @property
    def service_id(self):
        return self.document["metadata"]["id"]

    @property
    def profile(self):
        return MigrationProfile(self.document["spec"]["migration"]["profile"])

    def inspect(self, *, expected_tenant):
        _text(expected_tenant)
        if expected_tenant != self.tenant_id:
            raise ContractError("Service contract tenant scope mismatch")
        data = self.document
        return {
            "schema_version": 1,
            "status": "NORMALIZED",
            "tenant_id": self.tenant_id,
            "service_id": self.service_id,
            "revision": data["metadata"]["revision"],
            "contract_digest": self.fingerprint,
            "profile": str(self.profile),
            "required_controls": data["spec"]["security"]["required_controls"],
            "protected_sets": data["spec"]["data"]["protected_sets"],
            "unevaluated_extensions": sorted(EXTENSIONS & set(data["spec"])),
            "registered": False,
            "executable": False,
            "live_verified": False,
            "blockers": [
                "AUTHENTICATED_REGISTRATION_REQUIRED",
                "SEMANTIC_AND_DEPENDENCY_ANALYSIS_REQUIRED",
                "DIRECTIONAL_QUALIFICATION_REQUIRED",
                "APPROVAL_REQUIRED",
            ],
        }
