"""Six-area requirement catalog; an assessment never grants execution rights.

Evidence authentication and security holds remain independent authorities. The
catalog makes future obligations visible rather than treating an early gate as
proof of full migration. Provider configuration checks cannot substitute for
runtime, data, sandbox or recovery verifier contracts.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
import hashlib
from math import ceil

from sova.domain import (
    ai_dispatch_evidence,
    ai_quality_evidence,
    audit_continuity,
    azure_blob_parity,
    azure_vault_parity,
    harbor_runtime_evidence,
    post_change_slo,
    priced_comparison,
    retained_restore,
    telemetry_window,
)
from sova.domain.contracts import (
    ContractError,
    ResourceScope,
    canonical_json,
    digest,
    identifier,
    utc,
)
from sova.domain.evidence import (
    Gate,
    RevisionSet,
    VerificationObligation,
    VerificationResult,
    evaluate_gate,
)
from sova.domain.service_contracts import MAX_CLIENT_WORKLOAD_REQUESTS, first_upload_deadline, registered_offer_schedule


CLIENT_COMPLETION_VERIFIER = "resource-client-completion-budget-v1"
CLIENT_COMPLETION_METHOD = "reconciled_client_receipts_v2"
FENCED_INTAKE_COMPLETION_METHOD = "reconciled_fenced_intake_receipts_v3"


class MigrationArea(StrEnum):
    MIGRATION = "migration"
    GOVERNANCE = "governance"
    DESTINATION = "destination"
    AI_RESIDENCY = "ai_residency"
    SANDBOX = "sandbox"
    COST_OBSERVABILITY = "cost_observability"


AREA_TITLES = {
    MigrationArea.MIGRATION: "앱·데이터 이전과 복구",
    MigrationArea.GOVERNANCE: "보안·거버넌스",
    MigrationArea.DESTINATION: "목적지 기능·보호 재현",
    MigrationArea.AI_RESIDENCY: "AI 리소스·데이터 레지던시",
    MigrationArea.SANDBOX: "AI 에이전트·샌드박스",
    MigrationArea.COST_OBSERVABILITY: "비용·횡단 관측",
}


@dataclass(frozen=True, slots=True)
class ProgramRequirement:
    area: MigrationArea
    obligation: VerificationObligation
    objective: str

    def __post_init__(self):
        if not isinstance(self.area, MigrationArea) or not isinstance(
            self.obligation, VerificationObligation
        ):
            raise ContractError("Typed migration area and obligation required")
        identifier(self.objective, limit=1024)


# Trusted, versioned verifier contract identifiers, not claims of implemented probes.
_SPECIFICATIONS = (
    (
        MigrationArea.MIGRATION,
        "target-http",
        Gate.STARTUP,
        "migration-http-readback-v1",
        "목적지 HTTPS 신원·헬스 응답",
    ),
    (
        MigrationArea.MIGRATION,
        "single-writer",
        Gate.PREFLIGHT,
        "all-writer-fencing-v1",
        "모든 쓰기 경로 통제와 단일 writer",
    ),
    (
        MigrationArea.MIGRATION,
        "final-data",
        Gate.PREFLIGHT,
        "final-barrier-manifest-v1",
        "최종 변경 경계·스키마·데이터 비교",
    ),
    (
        MigrationArea.MIGRATION,
        "sequence-safety",
        Gate.PREFLIGHT,
        "sequence-collision-denial-v1",
        "신규 ID 충돌 방지",
    ),
    (
        MigrationArea.MIGRATION,
        "recovery-ready",
        Gate.PREFLIGHT,
        "new-write-recovery-rehearsal-v1",
        "신규 데이터 보존 복구 리허설",
    ),
    (
        MigrationArea.MIGRATION,
        "post-cutover-write",
        Gate.POSTFLIGHT,
        "post-cutover-read-write-v1",
        "전환 후 신규 데이터 저장·재조회",
    ),
    (
        MigrationArea.GOVERNANCE,
        "required-controls",
        Gate.PROTECTION,
        "required-control-outcomes-v1",
        "필수 통제별 실제 허용·거부 결과",
    ),
    (
        MigrationArea.GOVERNANCE,
        "holds-clear",
        Gate.PREFLIGHT,
        "independent-hold-authority-v1",
        "독립 보안 보류와 승인 상태 재검사",
    ),
    (
        MigrationArea.GOVERNANCE,
        "ownership",
        Gate.REGISTRATION,
        "environment-ownership-v1",
        "등록된 앱·환경·실행 주체 소유권",
    ),
    (
        MigrationArea.DESTINATION,
        "identity",
        Gate.PROTECTION,
        "destination-cross-app-denial-v1",
        "목적지의 교차 앱 접근 거부",
    ),
    (
        MigrationArea.DESTINATION,
        "secrets",
        Gate.PROTECTION,
        "destination-secret-rotation-v1",
        "목적지 비밀 접근·회전·폐기",
    ),
    (
        MigrationArea.DESTINATION,
        "audit",
        Gate.PROTECTION,
        "destination-audit-delivery-v1",
        "목적지 감사 수집·무결성",
    ),
    (
        MigrationArea.DESTINATION,
        "restore",
        Gate.PROTECTION,
        "destination-restore-v1",
        "목적지 백업 복원과 업무 검증",
    ),
    (
        MigrationArea.AI_RESIDENCY,
        "location-policy",
        Gate.CHANGE,
        "ai-location-enforcement-v1",
        "처리·저장·로그·복제·지원 위치 정책",
    ),
    (
        MigrationArea.AI_RESIDENCY,
        "compatibility",
        Gate.BEHAVIOR,
        "ai-functional-quality-v1",
        "목적지 모델 기능·품질·지연",
    ),
    (
        MigrationArea.AI_RESIDENCY,
        "fallback-denial",
        Gate.PROTECTION,
        "ai-forbidden-fallback-denial-v1",
        "금지된 외부 fallback 실제 거부",
    ),
    (
        MigrationArea.SANDBOX,
        "input-binding",
        Gate.CHANGE,
        "sandbox-source-tests-binding-v1",
        "원본·독립 테스트·실행 이미지 결합",
    ),
    (
        MigrationArea.SANDBOX,
        "egress-denial",
        Gate.CHANGE,
        "sandbox-egress-denial-v1",
        "운영·metadata·비허용 외부 통신 거부",
    ),
    (
        MigrationArea.SANDBOX,
        "independent-verifier",
        Gate.CHANGE,
        "sandbox-independent-verifier-v1",
        "에이전트와 분리된 검증 결과",
    ),
    (
        MigrationArea.SANDBOX,
        "same-artifact",
        Gate.STARTUP,
        "sandbox-artifact-readback-v1",
        "검증·승인한 산출물과 실행 digest 일치",
    ),
    (
        MigrationArea.COST_OBSERVABILITY,
        priced_comparison.REQUIREMENT,
        Gate.REQUIREMENTS,
        priced_comparison.VERIFIER,
        "같은 기간·부하·범위의 출처 있는 비용 비교",
    ),
    (
        MigrationArea.COST_OBSERVABILITY,
        "cross-environment",
        Gate.BEHAVIOR,
        "cross-environment-telemetry-v1",
        "신원·revision에 결합된 횡단 관측",
    ),
    (
        MigrationArea.COST_OBSERVABILITY,
        "current-window",
        Gate.PREFLIGHT,
        "telemetry-window-freshness-v1",
        "지표의 신선도·범위·누락 확인",
    ),
    (
        MigrationArea.COST_OBSERVABILITY,
        "post-change-slo",
        Gate.POSTFLIGHT,
        "post-change-slo-v1",
        "변경 후 오류·지연·사용량 비교",
    ),
)


@dataclass(frozen=True, slots=True)
class MigrationProgram:
    source_scope: ResourceScope
    target_scope: ResourceScope
    revisions: RevisionSet
    issued_at: datetime
    valid_until: datetime
    requirements: tuple[ProgramRequirement, ...]
    run_digest: str | None = None
    verifier_issuers: tuple[tuple[str, str], ...] = ()
    service_contract_digest: str | None = None

    def __post_init__(self):
        a, b = self.source_scope, self.target_scope
        if self.run_digest is not None:
            digest(self.run_digest)
        if (
            not isinstance(a, ResourceScope)
            or not isinstance(b, ResourceScope)
            or not isinstance(self.revisions, RevisionSet)
        ):
            raise ContractError("Typed program scope and revisions required")
        if (a.tenant_id, a.application_id) != (
            b.tenant_id,
            b.application_id,
        ) or a.environment_id == b.environment_id:
            raise ContractError(
                "Distinct environments of the same application required"
            )
        object.__setattr__(self, "issued_at", utc(self.issued_at))
        object.__setattr__(self, "valid_until", utc(self.valid_until))
        if self.valid_until <= self.issued_at:
            raise ContractError("Positive program validity required")
        if (
            type(self.requirements) is not tuple
            or not 1 <= len(self.requirements) <= 256
            or any(not isinstance(r, ProgramRequirement) for r in self.requirements)
        ):
            raise ContractError("Bounded immutable program requirements required")
        ids = [r.obligation.obligation_id for r in self.requirements]
        if len(set(ids)) != len(ids) or set(r.area for r in self.requirements) != set(
            MigrationArea
        ):
            raise ContractError("Unique obligations covering all six areas required")
        for requirement in self.requirements:
            if (
                requirement.obligation.scope not in (a, b)
                or not requirement.obligation.required
            ):
                raise ContractError("Program cannot weaken or cross required scope")
        channels = self.verifier_issuers
        if type(channels) is not tuple:
            raise ContractError("Immutable verifier channels required")
        if bool(channels) != (self.service_contract_digest is not None):
            raise ContractError("A pinned contract and verifier channels must be provided together")
        if channels:
            digest(self.service_contract_digest)
            if (self.run_digest is None or len(channels) > 64
                    or any(type(item) is not tuple or len(item) != 2 for item in channels)):
                raise ContractError("Verifier channels must belong to a pinned migration run")
            for verifier, issuer in channels:
                identifier(verifier, "verifier version")
                identifier(issuer, "issuer")
            if (tuple(sorted(channels)) != channels or len({key for key, _ in channels}) != len(channels)
                    or {key for key, _ in channels} != {item.obligation.verifier_version for item in self.requirements}):
                raise ContractError("One configured issuer for each program verifier required")
        by_id = {r.obligation.obligation_id: r for r in self.requirements}
        for area, name, gate, verifier, _ in _SPECIFICATIONS:
            row = by_id.get(f"{area}:{name}")
            if (
                row is None
                or row.area != area
                or row.obligation.due_gate != gate
                or row.obligation.verifier_version != verifier
                or row.obligation.scope != b
            ):
                raise ContractError(
                    "Program omitted or weakened minimum six-area requirements"
                )

    @property
    def document(self):
        from dataclasses import asdict

        return {
            "schema_version": 3 if self.verifier_issuers else (2 if self.run_digest is not None else 1),
            **({"verifier_issuers": dict(self.verifier_issuers),
                "service_contract_digest": self.service_contract_digest} if self.verifier_issuers else {}),
            **({"run_digest": self.run_digest} if self.run_digest is not None else {}),
            "source_scope": asdict(self.source_scope),
            "target_scope": asdict(self.target_scope),
            "revisions": asdict(self.revisions),
            "issued_at": self.issued_at.isoformat(),
            "valid_until": self.valid_until.isoformat(),
            "requirements": [
                {
                    "area": str(r.area),
                    "id": r.obligation.obligation_id,
                    "scope": asdict(r.obligation.scope),
                    "gate": int(r.obligation.due_gate),
                    "verifier": r.obligation.verifier_version,
                    "required": r.obligation.required,
                    "objective": r.objective,
                }
                for r in self.requirements
            ],
        }

    @property
    def fingerprint(self):
        return hashlib.sha256(
            canonical_json(self.document, limit=131072).encode()
        ).hexdigest()

    def assess(self, evidence, gate, *, now):
        if not self.issued_at <= utc(now) < self.valid_until:
            raise ContractError("Program expired or from future")
        if type(evidence) is not tuple or len(evidence) > 4096:
            raise ContractError("Immutable evidence snapshot required")
        decision = evaluate_gate(
            gate,
            tuple(r.obligation for r in self.requirements),
            evidence,
            self.revisions,
            now=now,
        )
        by_id = {d.obligation.obligation_id: d for d in decision.decisions}
        areas = []
        for area in MigrationArea:
            items = []
            for requirement in self.requirements:
                if requirement.area != area:
                    continue
                d = by_id[requirement.obligation.obligation_id]
                excluded = d.result == VerificationResult.NOT_APPLICABLE
                items.append(
                    {
                        "id": d.obligation.obligation_id,
                        "objective": requirement.objective,
                        "due_gate": int(d.obligation.due_gate),
                        "result": str(VerificationResult.UNKNOWN if excluded else d.result),
                        "evidence_id": d.evidence_id,
                        "reason": "independent_exemption_unverified" if excluded else d.reason,
                    }
                )
            areas.append(
                {
                    "id": str(area),
                    "title": AREA_TITLES[area],
                    "requirements": items,
                    "fully_verified": all(i["result"] == "pass" for i in items),
                }
            )
        return {
            "program_digest": self.fingerprint,
            "status": "assessment-only",
            "execution_authorized": False,
            "gate": int(gate),
            "gate_accepted": decision.accepted and all(
                d.result == VerificationResult.PASS for d in decision.decisions
                if d.obligation.required and d.obligation.due_gate <= gate
            ),
            "all_areas_verified": all(a["fully_verified"] for a in areas),
            "carry_forward": list(decision.carry_forward),
            "areas": areas,
        }


def six_area_program(source_scope, target_scope, revisions, *, issued_at, valid_until,
                     run=None, issuers=None, service_contract_digest=None):
    if issuers is not None and (type(issuers) is not dict or not issuers or len(issuers) > 64
                                or any(type(key) is not str for key in issuers)):
        raise ContractError("An issuer mapping for all program verifiers is required")
    return MigrationProgram(
        source_scope,
        target_scope,
        revisions,
        issued_at,
        valid_until,
        tuple(
            ProgramRequirement(
                area,
                VerificationObligation(f"{area}:{name}", target_scope, gate, verifier),
                objective,
            )
            for area, name, gate, verifier, objective in _SPECIFICATIONS
        ),
        run_digest=program_run_digest(run) if run is not None else None,
        verifier_issuers=tuple(sorted(issuers.items())) if issuers else (),
        service_contract_digest=service_contract_digest,
    )


def check_program_run(run):
    if type(run) is not dict or set(run) != {"run_id", "cutover_operation_id", "postcheck_operation_id"}:
        raise ContractError("Exact migration run and phase operations required")
    checked = {
        "run_id": identifier(run["run_id"], "run_id", limit=128),
        "cutover_operation_id": identifier(run["cutover_operation_id"], "cutover operation"),
        "postcheck_operation_id": identifier(run["postcheck_operation_id"], "postcheck operation"),
    }
    if checked["cutover_operation_id"] == checked["postcheck_operation_id"]:
        raise ContractError("Cutover and postcheck require distinct operations")
    return checked


@dataclass(frozen=True, slots=True)
class MigrationProgramReference:
    program_sha256: str
    run_id: str
    cutover_operation_id: str
    postcheck_operation_id: str

    def __post_init__(self):
        digest(self.program_sha256)
        check_program_run(self.run)

    @property
    def run(self):
        return {"run_id": self.run_id, "cutover_operation_id": self.cutover_operation_id,
                "postcheck_operation_id": self.postcheck_operation_id}

    @property
    def document(self):
        return {"program_sha256": self.program_sha256, "run": self.run}

    @classmethod
    def from_document(cls, raw):
        if type(raw) is not dict or set(raw) != {"program_sha256", "run"}:
            raise ContractError("Exact migration program reference required")
        return cls(raw["program_sha256"], **check_program_run(raw["run"]))


def program_run_digest(run):
    return hashlib.sha256(canonical_json(check_program_run(run), limit=8192).encode()).hexdigest()


def bind_program_observation(program, contract_sha256, obligation_id, observation, *, run=None):
    """Build the artifact an independent verifier stores and signs by digest."""
    if not isinstance(program, MigrationProgram) or type(observation) is not dict or not observation:
        raise ContractError("A stored migration program and a measured observation are required")
    if not any(item.obligation.obligation_id == obligation_id for item in program.requirements):
        raise ContractError("Observation does not belong to this migration program")
    if program.service_contract_digest is not None and program.service_contract_digest != digest(contract_sha256):
        raise ContractError("Observation differs from the compiled service contract")
    if program.run_digest is not None and (run is None or program_run_digest(run) != program.run_digest):
        raise ContractError("Observation differs from the compiled migration run")
    document = {
        "artifact_type": "migration_program_observation_v1",
        "program_sha256": program.fingerprint,
        "contract_sha256": digest(contract_sha256),
        "obligation_id": obligation_id,
        "observation": observation,
    }
    if run is not None:
        document["artifact_type"] = "migration_program_run_observation_v2"
        document["run"] = check_program_run(run)
    return document


def matches_program_observation(document, program_sha256, contract_sha256, obligation_id,
                                *, require_client_receipts=False, availability=None, run=None):
    if type(document) is not dict:
        return False
    fields = {"artifact_type", "program_sha256", "contract_sha256", "obligation_id", "observation"}
    if document.get("artifact_type") == "migration_program_run_observation_v2":
        try:
            observed_run = check_program_run(document.get("run"))
        except ContractError:
            return False
        fields.add("run")
        if run is not None and observed_run != run:
            return False
    elif document.get("artifact_type") != "migration_program_observation_v1" or run is not None:
        return False
    bound = (
        set(document) == fields
        and document["program_sha256"] == program_sha256
        and document["contract_sha256"] == contract_sha256
        and document["obligation_id"] == obligation_id
        and type(document["observation"]) is dict
        and bool(document["observation"])
    )
    return bound and (not require_client_receipts or _within_client_completion_budget(document["observation"], availability))


def require_program_policy_observation(record, program, spec, observation, *, captured_after):
    availability, operations = spec["availability"], spec["operations"]
    if post_change_slo.applies(record, availability):
        post_change_slo.require_bound_observation(record, program, availability, observation)
    if retained_restore.applies(record, operations):
        retained_restore.require_bound_observation(record, program, operations, observation, captured_after=captured_after)
    if telemetry_window.applies(record, availability):
        telemetry_window.require_bound_observation(record, program, availability, observation, captured_after=captured_after)
    if azure_blob_parity.applies(record, operations):
        azure_blob_parity.check_observation(observation, operations[azure_blob_parity.POLICY_FIELD], program,
            observed_at=record.observed_at, valid_until=record.valid_until, captured_after=captured_after)
    if azure_vault_parity.applies(record, operations):
        azure_vault_parity.check_observation(observation, operations[azure_vault_parity.POLICY_FIELD], program,
            observed_at=record.observed_at, valid_until=record.valid_until, captured_after=captured_after)
    if ai_dispatch_evidence.applies(record, operations):
        ai_dispatch_evidence.check_observation(observation, operations[ai_dispatch_evidence.POLICY_FIELD], program,
            observed_at=record.observed_at, valid_until=record.valid_until, captured_after=captured_after)
    if ai_quality_evidence.applies(record, operations, observation):
        ai_quality_evidence.check_observation(observation, operations[ai_quality_evidence.POLICY_FIELD],
            operations[ai_dispatch_evidence.POLICY_FIELD], program, observed_at=record.observed_at,
            valid_until=record.valid_until, captured_after=captured_after, result=record.result)
    if harbor_runtime_evidence.applies(record, operations):
        harbor_runtime_evidence.check_observation(observation, operations[harbor_runtime_evidence.POLICY_FIELD], program,
            observed_at=record.observed_at, captured_after=captured_after)
    if priced_comparison.applies(record, operations):
        priced_comparison.check_observation(observation, operations[priced_comparison.POLICY_FIELD], program, availability,
            observed_at=record.observed_at, valid_until=record.valid_until, captured_after=captured_after)
    if audit_continuity.applies(record, operations):
        audit_continuity.check_observation(observation, operations[audit_continuity.POLICY_FIELD], program,
            observed_at=record.observed_at, valid_until=record.valid_until, captured_after=captured_after)


def reported_ai_dispatch(record, operations, observation):
    if ai_dispatch_evidence.applies(record, operations):
        return observation
    if ai_quality_evidence.applies(record, operations, observation):
        return observation["dispatch"]
    return None


def require_program_publication_summary(record, spec, observation):
    availability, operations = spec["availability"], spec["operations"]
    if (post_change_slo.applies(record, availability) or telemetry_window.applies(record, availability)
            or ai_quality_evidence.applies(record, operations, observation)
            or any(policy.applies(record, operations) for policy in (
                azure_blob_parity, azure_vault_parity, ai_dispatch_evidence, harbor_runtime_evidence, priced_comparison,
                retained_restore, audit_continuity,
            )) or (record.verifier_version == CLIENT_COMPLETION_VERIFIER and record.result == VerificationResult.PASS)):
        return
    if (record.verifier_version == CLIENT_COMPLETION_VERIFIER and record.result == VerificationResult.FAIL
            and public_first_upload_overage(observation, availability) is not None):
        return
    if type(observation) is not dict or observation.keys() != {"report_sha256"}:
        raise ContractError("General observations carry only the independently retained report digest")
    digest(observation["report_sha256"])


def public_first_upload_overage(observation, availability):
    """Publish only the bounded timing figures for a reconciled, failed load."""
    if (type(availability) is not dict or type(observation) is not dict
            or observation.keys() != {"report_sha256", "first_upload_overage"}):
        return None
    profile = availability.get("client_workload_profile")
    overage = observation["first_upload_overage"]
    if type(profile) is not dict or type(overage) is not dict:
        return None
    try:
        deadline = first_upload_deadline(profile)
        offer_schedule = registered_offer_schedule(profile)
    except ContractError:
        return None
    if deadline is None:
        return None
    unit, budget = deadline
    field = f"maximum_delay_{unit}"
    fields = {"workload_profile_sha256", "completed_requests", field}
    if offer_schedule is not None:
        fields.add("verified_offer_slots")
    if overage.keys() not in (fields, fields | {"late_requests"}):
        return None
    maximum = overage[field]
    scale = 1 if unit == "ms" else 1000
    requests = overage["completed_requests"]
    if (type(maximum) is not int or not budget < maximum <= 3_600_000 * scale
            or type(requests) is not int or not 1 <= requests <= 1_000_000
            or (overage["workload_profile_sha256"], requests) != (profile.get("sha256"), profile.get("scheduled_requests"))):
        return None
    if offer_schedule is not None and (type(overage["verified_offer_slots"]) is not int
                                       or overage["verified_offer_slots"] != requests):
        return None
    late = overage.get("late_requests")
    if "late_requests" in overage and (type(late) is not int or not 1 <= late <= requests):
        return None
    try:
        digest(observation["report_sha256"])
        digest(overage["workload_profile_sha256"])
    except ContractError:
        return None
    summary = {"completed_requests": requests, "maximum_delay_ms": maximum if unit == "ms" else maximum / 1000,
               "budget_ms": budget if unit == "ms" else budget / 1000}
    if late is not None:
        summary["late_requests"] = late
    return summary


def require_program_policy_channels(program, spec):
    requirements = {item.obligation.obligation_id: item for item in program.requirements}
    for policy, area, gate, title in (
        (azure_blob_parity, MigrationArea.DESTINATION, Gate.PROTECTION, "Azure Blob parity"),
        (azure_vault_parity, MigrationArea.DESTINATION, Gate.PROTECTION, "Azure Key Vault parity"),
        (ai_dispatch_evidence, MigrationArea.AI_RESIDENCY, Gate.BEHAVIOR, "AI dispatch evidence"),
        (ai_quality_evidence, MigrationArea.AI_RESIDENCY, Gate.BEHAVIOR, "AI model quality"),
        (audit_continuity, MigrationArea.DESTINATION, Gate.PROTECTION, "Audit continuity"),
    ):
        enabled = policy.POLICY_FIELD in spec["operations"]
        channel = requirements.get(policy.OBLIGATION)
        if not enabled and channel is None:
            continue
        if (not enabled or not program.verifier_issuers or channel is None or channel.area != area
                or (policy in (azure_vault_parity, ai_quality_evidence) and program.run_digest is None)
                or channel.obligation != VerificationObligation(policy.OBLIGATION, program.target_scope, gate, policy.VERIFIER)):
            raise ContractError(f"{title} requires its own pinned destination verification channel")
    if harbor_runtime_evidence.POLICY_FIELD in spec["operations"]:
        channel = requirements.get(harbor_runtime_evidence.OBLIGATION)
        if (program.run_digest is None or not program.verifier_issuers or channel is None or channel.area != MigrationArea.SANDBOX
                or channel.obligation != VerificationObligation(harbor_runtime_evidence.OBLIGATION, program.target_scope,
                                                                Gate.STARTUP, harbor_runtime_evidence.VERIFIER)):
            raise ContractError("Harbor runtime evidence requires the pinned startup verifier and exact run")
    if priced_comparison.POLICY_FIELD in spec["operations"]:
        channel = requirements.get(priced_comparison.OBLIGATION)
        if (program.run_digest is None or not program.verifier_issuers or channel is None
                or channel.area != MigrationArea.COST_OBSERVABILITY
                or channel.obligation != VerificationObligation(priced_comparison.OBLIGATION, program.target_scope,
                                                                Gate.REQUIREMENTS, priced_comparison.VERIFIER)):
            raise ContractError("Priced comparison requires the pinned cost verifier and exact run")


def _within_client_completion_budget(observation, availability):
    """A trusted verifier signs a bounded summary of independent client and database readbacks."""
    if type(availability) is not dict or type(observation) is not dict:
        return False
    fields = {
        "method", "latency_budget_ref", "report_sha256", "scheduled", "first_attempt_accepted",
        "client_confirmed", "database_reconciled", "maximum_completion_ms", "write_admission_pause_ms",
    }
    minimum = availability.get("min_fenced_intake_receipts")
    profile = availability.get("client_workload_profile")
    method = CLIENT_COMPLETION_METHOD
    if minimum is not None:
        fields.add("fenced_intake")
        method = FENCED_INTAKE_COMPLETION_METHOD
    if profile is not None:
        fields.add("workload_profile_sha256")
    try:
        deadline = first_upload_deadline(profile)
        offer_schedule = registered_offer_schedule(profile)
    except ContractError:
        return False
    if deadline is not None:
        unit, upload_budget = deadline
        upload_field = f"maximum_first_upload_delay_{unit}"
        fields.add(upload_field)
    if offer_schedule is not None:
        fields.add("verified_offer_slots")
    if (set(observation) != fields or observation["method"] != method
            or not availability.get("latency_budget_ref")
            or observation["latency_budget_ref"] != availability["latency_budget_ref"]):
        return False
    try:
        digest(observation["report_sha256"])
    except ContractError:
        return False
    total = observation["scheduled"]
    counts = (observation[key] for key in ("first_attempt_accepted", "client_confirmed", "database_reconciled"))
    if type(total) is not int or not 1 <= total <= MAX_CLIENT_WORKLOAD_REQUESTS:
        return False
    if offer_schedule is not None and (type(observation["verified_offer_slots"]) is not int
                                       or observation["verified_offer_slots"] != total):
        return False
    if profile is not None and (observation["workload_profile_sha256"], total) != (
        profile["sha256"], profile["scheduled_requests"],
    ):
        return False
    if deadline is not None:
        latency = observation[upload_field]
        if type(latency) is not int or not 0 <= latency <= upload_budget:
            return False
    if minimum is not None:
        witness = observation["fenced_intake"]
        if type(witness) is not dict or set(witness) != {"confirmed", "fenced_at", "observed_at"}:
            return False
        confirmed = witness["confirmed"]
        if type(confirmed) is not int or type(minimum) is not int or not 1 <= minimum <= confirmed <= total:
            return False
        try:
            if not utc(datetime.fromisoformat(witness["fenced_at"])) < utc(datetime.fromisoformat(witness["observed_at"])):
                return False
        except (ContractError, ValueError, TypeError):
            return False
    if not all(type(count) is int and count == total for count in counts):
        return False
    for measurement, budget in (("maximum_completion_ms", "max_client_completion_wait_ms"),
                                ("write_admission_pause_ms", "max_write_admission_pause_ms")):
        value = observation[measurement]
        limit = availability.get(budget)
        if type(value) is not int or type(limit) is not int or not 0 <= value <= limit:
            return False
    return True


def write_admission_pause_bound_ms(window):
    """Conservative duration from the durable pause dispatch to route confirmation."""
    if (type(window) is not tuple or len(window) != 2
            or any(not isinstance(stamp, datetime) for stamp in window)):
        raise ContractError("Two durable handoff timestamps are required")
    dispatch, confirmed = map(utc, window)
    if confirmed < dispatch:
        raise ContractError("Durable handoff timestamps are out of order")
    return ceil((confirmed - dispatch) / timedelta(milliseconds=1))


def six_area_catalog():
    """Public definitions, never environment facts or execution qualification."""
    return [
        {
            "id": str(area),
            "title": AREA_TITLES[area],
            "requirements": [
                {
                    "id": f"{area}:{name}",
                    "objective": objective,
                    "due_gate": int(gate),
                    "verifier": verifier,
                }
                for item_area, name, gate, verifier, objective in _SPECIFICATIONS
                if item_area == area
            ],
        }
        for area in MigrationArea
    ]
