import { ApiError } from "./api";

interface SloWindow {
  environment_id: string;
  started_at: string;
  ended_at: string;
  requests: number;
  errors: number;
  within_latency: number;
  report_sha256: string;
  peak_in_flight?: number;
}

export interface ServiceLevelProof {
  method: "request_slo_windows_v2";
  probe_sha256: string;
  latency_ms: number;
  maximum_concurrency?: number;
  before: SloWindow;
  after: SloWindow;
}

interface RetainedRestoreProof {
  recovered_rows: number;
  excluded_later_rows: number;
  recovery_ms: number;
  maximum_recovery_ms: number;
  recovery_point_gap_ms: number;
  maximum_recovery_point_gap_ms: number;
  retain_until: string;
}

interface TelemetryWindowProof {
  started_at: string;
  ended_at: string;
  minimum_successes: number;
  maximum_sample_gap_ms?: number;
  require_success_only?: true;
  environments: {
    environment_id: string;
    sampled_successes: number;
    counter_gap_ms?: number;
    alert_gap_ms?: number;
  }[];
}

export interface ReadinessRequirement {
  id: string;
  objective: string;
  due_gate: number;
  verifier?: string;
  result?: "pass" | "fail" | "unknown" | "not_applicable";
  evidence_id?: string | null;
  reason?: string;
  proof?: {
    artifact_digest: string;
    verifier: string;
    observed_at: string;
    valid_until: string;
    client_completion?: {
      requests: number;
      maximum_completion_ms: number;
      completion_budget_ms: number;
      write_admission_pause_ms: number;
      write_pause_budget_ms: number;
      workload_profile_sha256?: string;
      first_upload?: { maximum_delay_ms: number; budget_ms: number };
      fenced_intake?: {
        confirmed: number;
        fenced_at: string;
        observed_at: string;
      };
    };
    first_upload_overage?: {
      completed_requests: number;
      maximum_delay_ms: number;
      budget_ms: number;
      late_requests?: number;
    };
    service_level?: ServiceLevelProof;
    retained_restore?: RetainedRestoreProof;
    telemetry_window?: TelemetryWindowProof;
    azure_blob_parity?: { objects_verified: number; bytes_verified: number };
    azure_vault_parity?: { verified_secret_versions: 1 };
    ai_dispatch_evidence?: {
      verified_requests: number;
      delivery_confirmed: false;
    };
    ai_quality_evidence?: {
      cases: number;
      correct: number;
      longest_case_ms: number;
    };
    harbor_runtime_evidence?: {
      registration_sha256: string;
      image_sha256: string;
    };
    priced_comparison?: {
      record_sha256: string;
      currency: string;
      period_hours: string;
      horizon_hours: string;
    };
    audit_continuity?: {
      matched_records: number;
      new_records: number;
      provider_coverage: "UNKNOWN";
    };
  };
}
export interface ReadinessArea {
  id: string;
  title: string;
  requirements: ReadinessRequirement[];
  fully_verified?: boolean;
}
const runLedgerReasons = [
  "cutover_unverified",
  "postcheck_unverified",
  "slo_window_unverified",
  "active_security_hold",
  "evidence_predates_hold_release",
  "hold_state_unverified",
  "environment_profiles_changed",
] as const;

export type RunVerification = {
  run_id: string;
} & (
  | {
      status: "verified";
      reason: null;
      phase_receipts: { cutover: string; postcheck: string };
    }
  | {
      status: "incomplete";
      reason:
        | "evidence_missing"
        | "client_completion_missing"
        | (typeof runLedgerReasons)[number];
      phase_receipts: null;
    }
);

export interface Readiness {
  status: "connected" | "unavailable";
  catalog: ReadinessArea[];
  report: null | {
    program_digest: string;
    status: "assessment-only";
    execution_authorized: false;
    all_areas_verified: boolean;
    gate_accepted: boolean;
    gate: number;
    carry_forward: string[];
    areas: ReadinessArea[];
    run_verification?: RunVerification;
  };
  observed_at?: string;
  expires_at?: string;
  evidence_boundary?: string;
}

const areaIds = [
  "migration",
  "governance",
  "destination",
  "ai_residency",
  "sandbox",
  "cost_observability",
];
const object = (v: unknown): v is Record<string, unknown> =>
  !!v && typeof v === "object" && !Array.isArray(v);
function areas(value: unknown): value is ReadinessArea[] {
  if (!Array.isArray(value) || value.length !== 6) return false;
  const ids = new Set<string>();
  let obligationCount = 0;
  for (const area of value) {
    if (
      !object(area) ||
      typeof area.id !== "string" ||
      !areaIds.includes(area.id) ||
      ids.has(area.id) ||
      typeof area.title !== "string" ||
      !Array.isArray(area.requirements) ||
      !area.requirements.length ||
      obligationCount + area.requirements.length > 256
    )
      return false;
    ids.add(area.id);
    obligationCount += area.requirements.length;
    const obligations = new Set<string>();
    for (const req of area.requirements) {
      if (
        !object(req) ||
        typeof req.id !== "string" ||
        !req.id.startsWith(area.id + ":") ||
        obligations.has(req.id) ||
        typeof req.objective !== "string" ||
        !Number.isInteger(req.due_gate) ||
        Number(req.due_gate) < 0 ||
        Number(req.due_gate) > 8 ||
        (req.result !== undefined &&
          !["pass", "fail", "unknown", "not_applicable"].includes(
            String(req.result),
          ))
      )
        return false;
      obligations.add(req.id);
    }
  }
  return true;
}

const clientCompletionVerifier = "resource-client-completion-budget-v1";

function exactUploadMilliseconds(value: unknown): value is number {
  return (
    typeof value === "number" &&
    Number.isFinite(value) &&
    value === Number(value.toFixed(3))
  );
}

function firstUploadOverage(value: unknown) {
  if (!object(value)) return false;
  const hasLateRequests = Object.hasOwn(value, "late_requests");
  if (Object.keys(value).length !== 3 + Number(hasLateRequests)) return false;
  const { completed_requests, maximum_delay_ms, budget_ms, late_requests } =
    value;
  return (
    typeof completed_requests === "number" &&
    Number.isSafeInteger(completed_requests) &&
    completed_requests >= 1 &&
    completed_requests <= 1_000_000 &&
    (!hasLateRequests ||
      (typeof late_requests === "number" &&
        Number.isSafeInteger(late_requests) &&
        late_requests >= 1 &&
        late_requests <= completed_requests)) &&
    exactUploadMilliseconds(budget_ms) &&
    budget_ms >= 0.001 &&
    budget_ms <= 60_000 &&
    exactUploadMilliseconds(maximum_delay_ms) &&
    maximum_delay_ms > budget_ms &&
    maximum_delay_ms <= 3_600_000
  );
}

function clientCompletion(proof: unknown) {
  if (!object(proof)) return false;
  const fenced = Object.hasOwn(proof, "fenced_intake");
  const pinned = Object.hasOwn(proof, "workload_profile_sha256");
  const observedUpload = Object.hasOwn(proof, "first_upload");
  if (
    Object.keys(proof).length !==
    5 + Number(fenced) + Number(pinned) + Number(observedUpload)
  )
    return false;
  const {
    requests,
    maximum_completion_ms,
    completion_budget_ms,
    write_admission_pause_ms,
    write_pause_budget_ms,
    fenced_intake,
    workload_profile_sha256,
    first_upload,
  } = proof;
  return (
    [
      requests,
      maximum_completion_ms,
      completion_budget_ms,
      write_admission_pause_ms,
      write_pause_budget_ms,
    ].every(
      (value) =>
        typeof value === "number" && Number.isSafeInteger(value) && value >= 0,
    ) &&
    Number(requests) >= 1 &&
    Number(requests) <= 1_000_000 &&
    Number(maximum_completion_ms) <= Number(completion_budget_ms) &&
    Number(write_admission_pause_ms) <= Number(write_pause_budget_ms) &&
    (!pinned ||
      (typeof workload_profile_sha256 === "string" &&
        /^[a-f0-9]{64}$/.test(workload_profile_sha256))) &&
    (!observedUpload ||
      (pinned &&
        object(first_upload) &&
        Object.keys(first_upload).length === 2 &&
        exactUploadMilliseconds(first_upload.maximum_delay_ms) &&
        exactUploadMilliseconds(first_upload.budget_ms) &&
        first_upload.maximum_delay_ms >= 0 &&
        first_upload.budget_ms >= 0.001 &&
        first_upload.budget_ms <= 60000 &&
        first_upload.maximum_delay_ms <= first_upload.budget_ms)) &&
    (!fenced ||
      (object(fenced_intake) &&
        Object.keys(fenced_intake).length === 3 &&
        typeof fenced_intake.confirmed === "number" &&
        Number.isSafeInteger(fenced_intake.confirmed) &&
        fenced_intake.confirmed > 0 &&
        fenced_intake.confirmed <= Number(requests) &&
        typeof fenced_intake.fenced_at === "string" &&
        typeof fenced_intake.observed_at === "string" &&
        Date.parse(fenced_intake.fenced_at) <
          Date.parse(fenced_intake.observed_at)))
  );
}

function sloWindow(value: unknown, concurrency?: number): value is SloWindow {
  return (
    object(value) &&
    Object.keys(value).length === (concurrency === undefined ? 7 : 8) &&
    typeof value.environment_id === "string" &&
    !!value.environment_id &&
    typeof value.started_at === "string" &&
    typeof value.ended_at === "string" &&
    Date.parse(value.started_at) < Date.parse(value.ended_at) &&
    [value.requests, value.errors, value.within_latency].every(
      (count) =>
        typeof count === "number" && Number.isSafeInteger(count) && count >= 0,
    ) &&
    Number(value.requests) > 0 &&
    Number(value.requests) <= 1_000_000_000 &&
    (concurrency === undefined
      ? value.peak_in_flight === undefined
      : typeof value.peak_in_flight === "number" &&
        Number.isSafeInteger(value.peak_in_flight) &&
        value.peak_in_flight >= 1 &&
        value.peak_in_flight <=
          Math.min(concurrency, Number(value.requests))) &&
    Number(value.errors) + Number(value.within_latency) <=
      Number(value.requests) &&
    typeof value.report_sha256 === "string" &&
    /^[a-f0-9]{64}$/.test(value.report_sha256)
  );
}

function serviceLevel(value: unknown, observedAt: number) {
  if (!object(value)) return false;
  const { maximum_concurrency: concurrency } = value;
  if (
    concurrency !== undefined &&
    (typeof concurrency !== "number" ||
      !Number.isSafeInteger(concurrency) ||
      concurrency < 1 ||
      concurrency > 16)
  )
    return false;
  return (
    Object.keys(value).length === (concurrency === undefined ? 5 : 6) &&
    value.method === "request_slo_windows_v2" &&
    typeof value.probe_sha256 === "string" &&
    /^[a-f0-9]{64}$/.test(value.probe_sha256) &&
    typeof value.latency_ms === "number" &&
    Number.isSafeInteger(value.latency_ms) &&
    value.latency_ms >= 1 &&
    value.latency_ms <= 300_000 &&
    sloWindow(value.before, concurrency) &&
    sloWindow(value.after, concurrency) &&
    value.before.environment_id !== value.after.environment_id &&
    value.before.report_sha256 !== value.after.report_sha256 &&
    Date.parse(value.before.ended_at) <= Date.parse(value.after.started_at) &&
    Date.parse(value.after.ended_at) <= observedAt
  );
}

function retainedRestore(value: unknown, proofExpires: number) {
  if (!object(value) || Object.keys(value).length !== 7) return false;
  const {
    recovered_rows,
    excluded_later_rows,
    recovery_ms,
    maximum_recovery_ms,
    recovery_point_gap_ms,
    maximum_recovery_point_gap_ms,
    retain_until,
  } = value;
  return (
    [
      recovered_rows,
      excluded_later_rows,
      recovery_ms,
      maximum_recovery_ms,
      recovery_point_gap_ms,
      maximum_recovery_point_gap_ms,
    ].every(
      (number) =>
        typeof number === "number" &&
        Number.isSafeInteger(number) &&
        number >= 0,
    ) &&
    Number(recovered_rows) > 0 &&
    Number(excluded_later_rows) > 0 &&
    Number(recovery_ms) > 0 &&
    Number(recovery_ms) <= Number(maximum_recovery_ms) &&
    Number(recovery_point_gap_ms) <= Number(maximum_recovery_point_gap_ms) &&
    typeof retain_until === "string" &&
    Date.parse(retain_until) >= proofExpires
  );
}

function telemetryWindow(value: unknown, observed: number) {
  if (!object(value)) return false;
  const {
    started_at,
    ended_at,
    minimum_successes,
    maximum_sample_gap_ms,
    require_success_only,
    environments,
  } = value;
  if (
    typeof started_at !== "string" ||
    typeof ended_at !== "string" ||
    typeof minimum_successes !== "number" ||
    !Number.isSafeInteger(minimum_successes) ||
    minimum_successes < 1 ||
    !Array.isArray(environments) ||
    environments.length !== 2
  )
    return false;
  const start = Date.parse(started_at);
  const end = Date.parse(ended_at);
  const withinGap = (gap: unknown) =>
    typeof gap === "number" &&
    Number.isSafeInteger(gap) &&
    gap >= 1 &&
    typeof maximum_sample_gap_ms === "number" &&
    gap <= maximum_sample_gap_ms;
  return (
    end <= observed &&
    end - start >= 2000 &&
    end - start <= 30000 &&
    (require_success_only === undefined || require_success_only === true) &&
    (maximum_sample_gap_ms === undefined ||
      (typeof maximum_sample_gap_ms === "number" &&
        Number.isSafeInteger(maximum_sample_gap_ms) &&
        maximum_sample_gap_ms >= 100 &&
        maximum_sample_gap_ms <= end - start)) &&
    environments.every(
      (row) =>
        object(row) &&
        typeof row.environment_id === "string" &&
        row.environment_id.length > 0 &&
        [...row.environment_id].length <= 256 &&
        row.environment_id === row.environment_id.trim() &&
        ![...row.environment_id].some(
          (character) =>
            character.charCodeAt(0) < 32 || character.charCodeAt(0) === 127,
        ) &&
        typeof row.sampled_successes === "number" &&
        Number.isSafeInteger(row.sampled_successes) &&
        row.sampled_successes >= minimum_successes &&
        row.sampled_successes <= 16 * 10 ** 12 &&
        (maximum_sample_gap_ms === undefined
          ? row.counter_gap_ms === undefined && row.alert_gap_ms === undefined
          : withinGap(row.counter_gap_ms) && withinGap(row.alert_gap_ms)),
    ) &&
    environments[0].environment_id !== environments[1].environment_id
  );
}

function azureBlobParity(value: unknown) {
  if (!object(value) || Object.keys(value).length !== 2) return false;
  const { objects_verified, bytes_verified } = value;
  return (
    typeof objects_verified === "number" &&
    Number.isSafeInteger(objects_verified) &&
    objects_verified >= 0 &&
    objects_verified <= 32 &&
    typeof bytes_verified === "number" &&
    Number.isSafeInteger(bytes_verified) &&
    bytes_verified >= 0 &&
    bytes_verified <= 32 * 1024 ** 2 &&
    (objects_verified > 0 || bytes_verified === 0)
  );
}

function aiDispatchEvidence(value: unknown) {
  return (
    object(value) &&
    Object.keys(value).length === 2 &&
    value.delivery_confirmed === false &&
    typeof value.verified_requests === "number" &&
    Number.isSafeInteger(value.verified_requests) &&
    value.verified_requests >= 1 &&
    value.verified_requests <= 64
  );
}

function aiQualityEvidence(value: unknown, minimumCorrect: number) {
  if (!object(value) || Object.keys(value).length !== 3) return false;
  const { cases, correct, longest_case_ms } = value;
  return (
    typeof cases === "number" &&
    Number.isSafeInteger(cases) &&
    cases >= 1 &&
    cases <= 64 &&
    typeof correct === "number" &&
    Number.isSafeInteger(correct) &&
    correct >= minimumCorrect &&
    correct <= cases &&
    typeof longest_case_ms === "number" &&
    Number.isSafeInteger(longest_case_ms) &&
    longest_case_ms >= 1 &&
    longest_case_ms <= 30_000
  );
}

function pricedComparison(value: unknown) {
  const hours = (input: unknown) =>
    typeof input === "string" &&
    /^(?:0|[1-9][0-9]{0,3})(?:\.[0-9]{1,8})?$/.test(input) &&
    Number(input) > 0 &&
    Number(input) <= 8784;
  return (
    object(value) &&
    Object.keys(value).length === 4 &&
    typeof value.record_sha256 === "string" &&
    /^[a-f0-9]{64}$/.test(value.record_sha256) &&
    typeof value.currency === "string" &&
    /^[A-Z]{3}$/.test(value.currency) &&
    hours(value.period_hours) &&
    hours(value.horizon_hours)
  );
}

function auditContinuity(value: unknown) {
  return (
    object(value) &&
    Object.keys(value).length === 3 &&
    value.provider_coverage === "UNKNOWN" &&
    typeof value.matched_records === "number" &&
    Number.isSafeInteger(value.matched_records) &&
    value.matched_records >= 1 &&
    typeof value.new_records === "number" &&
    Number.isSafeInteger(value.new_records) &&
    value.new_records >= 0 &&
    value.matched_records + value.new_records <= 4096
  );
}

function currentProof(
  req: ReadinessRequirement,
  catalog: ReadinessRequirement | undefined,
  observed: number,
  expires: number,
) {
  const p = req.proof;
  const modelQuality =
    req.id === "ai_residency:approved-model-quality" &&
    p?.verifier === "ai-model-quality-v1";
  return (
    object(p) &&
    typeof req.evidence_id === "string" &&
    !!req.evidence_id &&
    typeof p.artifact_digest === "string" &&
    /^[a-f0-9]{64}$/.test(p.artifact_digest) &&
    typeof p.verifier === "string" &&
    !!p.verifier &&
    p.verifier === catalog?.verifier &&
    typeof p.observed_at === "string" &&
    Date.parse(p.observed_at) <= observed &&
    typeof p.valid_until === "string" &&
    Date.parse(p.valid_until) >= expires &&
    Date.parse(p.valid_until) > observed &&
    (p.verifier === clientCompletionVerifier && req.result === "pass"
      ? clientCompletion(p.client_completion)
      : p.client_completion === undefined) &&
    (p.first_upload_overage === undefined ||
      (p.verifier === clientCompletionVerifier &&
        req.result === "fail" &&
        firstUploadOverage(p.first_upload_overage))) &&
    (p.service_level === undefined ||
      (req.id === "cost_observability:post-change-slo" &&
        p.verifier === "post-change-slo-v1" &&
        req.result === "pass" &&
        serviceLevel(p.service_level, Date.parse(p.observed_at)))) &&
    (p.retained_restore === undefined ||
      (req.id === "destination:restore" &&
        p.verifier === "destination-restore-v1" &&
        req.result === "pass" &&
        retainedRestore(p.retained_restore, Date.parse(p.valid_until)))) &&
    (req.id === "destination:azure-blob-parity" &&
    p.verifier === "destination-azure-blob-parity-v1" &&
    req.result === "pass"
      ? azureBlobParity(p.azure_blob_parity)
      : p.azure_blob_parity === undefined) &&
    (req.id === "destination:azure-vault-parity" &&
    p.verifier === "destination-azure-vault-parity-v1" &&
    req.result === "pass"
      ? object(p.azure_vault_parity) &&
        Object.keys(p.azure_vault_parity).length === 1 &&
        p.azure_vault_parity.verified_secret_versions === 1
      : p.azure_vault_parity === undefined) &&
    (req.id === "ai_residency:approved-dispatch" &&
    p.verifier === "ai-approved-dispatch-v1" &&
    req.result === "pass"
      ? aiDispatchEvidence(p.ai_dispatch_evidence)
      : p.ai_dispatch_evidence === undefined) &&
    (modelQuality && req.result === "pass"
      ? aiQualityEvidence(p.ai_quality_evidence, 1)
      : p.ai_quality_evidence === undefined ||
        (modelQuality &&
          req.result === "fail" &&
          aiQualityEvidence(p.ai_quality_evidence, 0))) &&
    (p.harbor_runtime_evidence === undefined ||
      (req.id === "sandbox:same-artifact" &&
        p.verifier === "sandbox-artifact-readback-v1" &&
        req.result === "pass" &&
        object(p.harbor_runtime_evidence) &&
        Object.keys(p.harbor_runtime_evidence).length === 2 &&
        Object.values(p.harbor_runtime_evidence).every(
          (value) => typeof value === "string" && /^[a-f0-9]{64}$/.test(value),
        ) &&
        typeof p.harbor_runtime_evidence.registration_sha256 === "string" &&
        typeof p.harbor_runtime_evidence.image_sha256 === "string")) &&
    (p.priced_comparison === undefined ||
      (req.id === "cost_observability:priced-comparison" &&
        p.verifier === "priced-comparison-v1" &&
        req.result === "pass" &&
        pricedComparison(p.priced_comparison))) &&
    (req.id === "destination:audit-continuity" &&
    p.verifier === "destination-audit-continuity-v1" &&
    req.result === "pass"
      ? auditContinuity(p.audit_continuity)
      : p.audit_continuity === undefined) &&
    (req.id === "cost_observability:current-window" &&
    p.verifier === "telemetry-window-freshness-v1" &&
    req.result === "pass"
      ? telemetryWindow(p.telemetry_window, Date.parse(p.observed_at))
      : p.telemetry_window === undefined)
  );
}

function validRunVerification(
  value: unknown,
  actual: ReadinessRequirement[],
  allPassed: boolean,
) {
  if (
    !object(value) ||
    Object.keys(value).length !== 4 ||
    typeof value.run_id !== "string" ||
    value.run_id !== value.run_id.trim() ||
    !value.run_id ||
    /[\x00-\x1f\x7f]/.test(value.run_id) ||
    value.run_id.length > 128
  )
    return false;
  const hasClientProof = actual.some(
    (req) =>
      req.id.startsWith("migration:") &&
      req.due_gate === 8 &&
      req.proof?.client_completion,
  );
  if (value.status === "verified") {
    return (
      allPassed &&
      hasClientProof &&
      value.reason === null &&
      object(value.phase_receipts) &&
      Object.keys(value.phase_receipts).length === 2 &&
      [value.phase_receipts.cutover, value.phase_receipts.postcheck].every(
        (receipt) =>
          typeof receipt === "string" && /^[a-f0-9]{64}$/.test(receipt),
      ) &&
      value.phase_receipts.cutover !== value.phase_receipts.postcheck
    );
  }
  if (value.status !== "incomplete" || value.phase_receipts !== null)
    return false;
  if (value.reason === "active_security_hold") return true;
  if (value.reason === "evidence_predates_hold_release") return !allPassed;
  if (!allPassed) return value.reason === "evidence_missing";
  if (!hasClientProof) return value.reason === "client_completion_missing";
  return (runLedgerReasons as readonly unknown[]).includes(value.reason);
}

export type ReadinessBinding = { programSha256: string; runId: string };
export type EvidenceClock = { wallTime: number; monotonicTime: number };

export function currentReadinessReport(
  value: Readiness | null,
  received: EvidenceClock | null,
  now: EvidenceClock,
  binding?: ReadinessBinding,
): Readiness["report"] {
  if (!received || value?.status !== "connected" || !value.report) return null;
  const expires = Date.parse(value.expires_at || "");
  const elapsed = now.monotonicTime - received.monotonicTime;
  const remainingAtReceipt = Math.min(12000, expires - received.wallTime);
  if (
    now.wallTime < received.wallTime ||
    !(now.wallTime < expires && elapsed >= 0 && elapsed < remainingAtReceipt) ||
    (binding &&
      (value.report.program_digest !== binding.programSha256 ||
        value.report.run_verification?.run_id !== binding.runId))
  )
    return null;
  return value.report;
}

export function readiness(
  value: unknown,
  now = Date.now(),
  binding?: ReadinessBinding,
): Readiness {
  if (
    !object(value) ||
    !["connected", "unavailable"].includes(String(value.status)) ||
    !areas(value.catalog)
  )
    throw new ApiError("여섯 영역의 검증 목록을 확인하지 못했습니다.");
  if (value.status === "unavailable" && value.report === null)
    return value as unknown as Readiness;
  const r = value.report;
  if (
    value.status !== "connected" ||
    !object(r) ||
    r.status !== "assessment-only" ||
    r.execution_authorized !== false ||
    !/^[a-f0-9]{64}$/.test(String(r.program_digest)) ||
    typeof r.gate !== "number" ||
    !Number.isInteger(r.gate) ||
    r.gate < 0 ||
    r.gate > 8 ||
    typeof r.gate_accepted !== "boolean" ||
    typeof r.all_areas_verified !== "boolean" ||
    !Array.isArray(r.carry_forward) ||
    new Set(r.carry_forward).size !== r.carry_forward.length ||
    !areas(r.areas) ||
    typeof value.observed_at !== "string" ||
    typeof value.expires_at !== "string" ||
    !Number.isFinite(Date.parse(value.observed_at)) ||
    Date.parse(value.observed_at) > now + 1000 ||
    now - Date.parse(value.observed_at) > 12000 ||
    !Number.isFinite(Date.parse(value.expires_at)) ||
    Date.parse(value.expires_at) <= Date.parse(value.observed_at) ||
    now >= Date.parse(value.expires_at)
  )
    throw new ApiError("현재 이전 계획의 근거를 확인하지 못했습니다.");
  const expected = new Map(
    value.catalog.flatMap((a) => a.requirements.map((r) => [r.id, r] as const)),
  );
  const actual = r.areas.flatMap((a) => a.requirements);
  const observed = Date.parse(value.observed_at);
  const expires = Date.parse(value.expires_at);
  const native =
    value.evidence_boundary === "registered_program_signed_observations";
  const gate = r.gate;
  const future = new Set(
    actual.filter((req) => req.due_gate > gate).map((req) => req.id),
  );
  const duePassed = actual.every(
    (req) =>
      req.due_gate > gate ||
      req.result === "pass" ||
      (!native && req.result === "not_applicable"),
  );
  if (
    actual.length !== expected.size ||
    actual.some(
      (req) =>
        expected.get(req.id)?.due_gate !== req.due_gate ||
        expected.get(req.id)?.objective !== req.objective ||
        (native && req.result === "not_applicable") ||
        !["pass", "fail", "unknown", "not_applicable"].includes(
          String(req.result),
        ) ||
        ((req.result === "pass" || req.result === "not_applicable") &&
          (typeof req.evidence_id !== "string" || !req.evidence_id)) ||
        ((req.proof !== undefined ||
          (native && (req.result === "pass" || req.result === "fail"))) &&
          !currentProof(req, expected.get(req.id), observed, expires)),
    ) ||
    r.gate_accepted !== duePassed ||
    r.carry_forward.length !== future.size ||
    r.carry_forward.some((id) => typeof id !== "string" || !future.has(id)) ||
    r.areas.some(
      (area) =>
        area.fully_verified !==
        area.requirements.every(
          (req) => req.result === "pass" || req.result === "not_applicable",
        ),
    ) ||
    r.all_areas_verified !==
      r.areas.every((area) => area.fully_verified === true) ||
    (r.run_verification !== undefined &&
      (!native ||
        gate !== 8 ||
        !validRunVerification(
          r.run_verification,
          actual,
          r.all_areas_verified,
        )))
  )
    throw new ApiError("계획 요구사항과 검증 결과의 연결이 다릅니다.");
  if (
    binding &&
    (!native ||
      r.program_digest !== binding.programSha256 ||
      !object(r.run_verification) ||
      r.run_verification.run_id !== binding.runId)
  )
    throw new ApiError(
      "선택한 이전 계획과 연결된 검증 근거를 확인하지 못했습니다.",
    );
  return value as unknown as Readiness;
}
