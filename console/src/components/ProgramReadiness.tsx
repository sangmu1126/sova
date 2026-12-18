import { useEffect, useState } from "react";
import { CircleHelp, FileCheck2 } from "lucide-react";
import { request } from "../api";
import { currentReadinessReport, readiness } from "../readiness";
import type {
  EvidenceClock,
  Readiness,
  ReadinessBinding,
  RunVerification,
  ServiceLevelProof,
} from "../readiness";

const runReasons: Record<
  Extract<RunVerification, { status: "incomplete" }>["reason"],
  string
> = {
  evidence_missing: "같은 실행의 필수 검증 근거 누락",
  client_completion_missing: "독립 클라이언트 완료 영수증 미확인",
  cutover_unverified: "전환 영수증 미확인",
  postcheck_unverified: "전환 후 검증 영수증 미확인",
  slo_window_unverified: "전환 전후의 서비스 수준 측정 기간 미확인",
  active_security_hold: "활성 보안 보류",
  evidence_predates_hold_release: "보안 보류 해제 이후 다시 검증 필요",
  hold_state_unverified: "보안 보류 원장 미확인",
  environment_profiles_changed: "환경 등록이 변경되어 새 계획에서 재검증 필요",
};

const loadPreview = (signal: AbortSignal) =>
  request<unknown>("/api/migration/readiness", undefined, signal);

const evidenceClock = (): EvidenceClock => ({
  wallTime: Date.now(),
  monotonicTime: performance.now(),
});

const observationTime = new Intl.DateTimeFormat("ko-KR", {
  dateStyle: "medium",
  timeStyle: "long",
  timeZone: "UTC",
});

const evidenceReasons = new Map([
  ["ambiguous_latest_evidence", "같은 시각에 제출된 근거가 여러 개입니다"],
  [
    "harbor_candidate_unverified",
    "현재 Harbor 후보의 검증 근거를 다시 확인해야 합니다",
  ],
  [
    "unverified_evidence_binding",
    "현재 계획에 연결된 근거를 확인하지 못했습니다",
  ],
  ["verifier_trust_unavailable", "검증기 신뢰 등록을 읽지 못했습니다"],
  [
    "evidence_authentication_unverified",
    "서명과 검증기 신뢰의 유효성을 확인하지 못했습니다",
  ],
  [
    "evidence_revisions_changed",
    "현재 정책 또는 환경 버전의 근거가 필요합니다",
  ],
  ["evidence_predates_hold_release", "보안 보류 해제 이후 근거가 필요합니다"],
  ["independent_exemption_unverified", "적용 제외 승인 확인 필요"],
]);

function ServiceLevelReadback({ value }: { value: ServiceLevelProof }) {
  return (
    <small>
      {(["before", "after"] as const).map((side) => {
        const window = value[side];
        return (
          <span key={side}>
            {side === "before" ? "전환 전" : "전환 후"} · 요청{" "}
            {window.requests.toLocaleString("ko-KR")}건 · 오류{" "}
            {window.errors.toLocaleString("ko-KR")}건 ·{" "}
            {value.latency_ms.toLocaleString("ko-KR")}ms 이내 성공{" "}
            {window.within_latency.toLocaleString("ko-KR")}건
            {window.peak_in_flight !== undefined &&
              ` · 동시 요청 최대 ${window.peak_in_flight}/${value.maximum_concurrency}건`}
            <br />
            환경 <code>{window.environment_id}</code> · 측정{" "}
            <time dateTime={window.started_at}>
              {observationTime.format(new Date(window.started_at))}
            </time>{" "}
            ~{" "}
            <time dateTime={window.ended_at}>
              {observationTime.format(new Date(window.ended_at))}
            </time>
            <br />
            측정 원문 SHA-256 <code>{window.report_sha256}</code>
            <br />
          </span>
        );
      })}
    </small>
  );
}

export function ProgramReadiness({
  loadReadiness = loadPreview,
  native = false,
  binding,
}: {
  loadReadiness?: (signal: AbortSignal) => Promise<unknown>;
  native?: boolean;
  binding?: ReadinessBinding;
} = {}) {
  const programSha256 = binding?.programSha256;
  const runId = binding?.runId;
  const [data, setData] = useState<Readiness | null>(null);
  const [received, setReceived] = useState<EvidenceClock | null>(null);
  const [tick, setTick] = useState(evidenceClock);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    let busy = false;
    let controller: AbortController | null = null;
    async function load() {
      if (busy) return;
      busy = true;
      controller = new AbortController();
      const timer = setTimeout(() => controller?.abort(), 9000);
      try {
        const response = await loadReadiness(controller.signal);
        const readAt = evidenceClock();
        const next = readiness(
          response,
          readAt.wallTime,
          programSha256 && runId ? { programSha256, runId } : undefined,
        );
        if (
          native &&
          next.status === "connected" &&
          next.evidence_boundary !== "registered_program_signed_observations"
        )
          throw new Error("등록된 프로그램의 서명 근거를 확인하지 못했습니다.");
        if (active) {
          setData(next);
          setError("");
          setReceived(readAt);
          setTick(readAt);
        }
      } catch (e) {
        if (active) {
          setReceived(null);
          setError(e instanceof Error ? e.message : "검증 목록 연결 미확인");
        }
      } finally {
        clearTimeout(timer);
        busy = false;
      }
    }
    void load();
    const poll = setInterval(() => void load(), 5000);
    const clock = setInterval(() => setTick(evidenceClock()), 1000);
    return () => {
      active = false;
      controller?.abort();
      clearInterval(poll);
      clearInterval(clock);
    };
  }, [loadReadiness, native, programSha256, runId]);
  const current = currentReadinessReport(data, received, tick, binding);
  const areas = current?.areas || data?.catalog || [];
  const run = current?.run_verification;
  return (
    <section
      className="panel program-readiness"
      aria-label="여섯 영역 검증 의무"
    >
      <div className="panel-heading">
        <FileCheck2 size={19} />
        <h2>전체 이전에 필요한 여섯 영역</h2>
      </div>
      <p>
        경로 전환 성공과 전체 이전 완료를 구분합니다. 아래는 같은 실행본에
        연결해야 할 필수 검증 의무이며, 화면에서 실행 권한을 부여하지 않습니다.
      </p>
      {error && <p role="status">{error}</p>}
      {!current && (
        <p className="readiness-warning">
          <CircleHelp size={14} />
          현재 근거 미확인 · 목록과 과거 이력이 있더라도 통과로 표시하지
          않습니다.
        </p>
      )}
      {native && current && (
        <p aria-label="동일 실행 검증">
          {run ? (
            <>
              동일 실행 <code>{run.run_id}</code> ·{" "}
              {run.status === "verified" ? "검증 완료" : runReasons[run.reason]}
              {run.status === "verified" && (
                <small>
                  <br />
                  전환 영수증 <code>{run.phase_receipts.cutover}</code>
                  <br />
                  전환 후 검증 영수증{" "}
                  <code>{run.phase_receipts.postcheck}</code>
                </small>
              )}
            </>
          ) : (
            "동일 실행 결속 미등록"
          )}
        </p>
      )}
      <div className="readiness-grid">
        {areas.map((area) => {
          const verified = current
            ? area.requirements.filter((r) => r.result === "pass").length
            : 0;
          const excluded = current
            ? area.requirements.filter((r) => r.result === "not_applicable")
                .length
            : 0;
          return (
            <article key={area.id} className="readiness-area">
              <h3>{area.title}</h3>
              <strong>
                {verified} / {area.requirements.length} 검증 통과
                {excluded > 0 && <small> · 적용 제외 {excluded}</small>}
              </strong>
              <details>
                <summary>요구사항·근거 보기</summary>
                <ul>
                  {area.requirements.map((req) => (
                    <li key={req.id}>
                      <span
                        className={`readiness-result ${current ? req.result || "unknown" : "unknown"}`}
                      >
                        {current && req.result === "pass"
                          ? "확인"
                          : current && req.result === "fail"
                            ? "미충족"
                            : current && req.result === "not_applicable"
                              ? "적용 제외 승인"
                              : "미검증"}
                      </span>
                      <span>
                        {req.objective}
                        <small>
                          G{req.due_gate} ·{" "}
                          {req.evidence_id || "연결된 검증 근거 없음"}
                        </small>
                        {current &&
                          req.reason &&
                          evidenceReasons.has(req.reason) && (
                            <small>{evidenceReasons.get(req.reason)}</small>
                          )}
                        {current && req.proof && (
                          <small>
                            검증기 {req.proof.verifier} · 관측{" "}
                            {new Date(req.proof.observed_at).toLocaleString(
                              "ko-KR",
                            )}
                            <br />
                            근거 SHA-256{" "}
                            <code>{req.proof.artifact_digest}</code>
                          </small>
                        )}
                        {current && req.proof?.service_level && (
                          <ServiceLevelReadback
                            value={req.proof.service_level}
                          />
                        )}
                        {current && req.proof?.telemetry_window && (
                          <small>
                            최근 HTTP 성공 표본{" "}
                            {req.proof.telemetry_window.environments
                              .map(
                                ({
                                  environment_id,
                                  sampled_successes,
                                  counter_gap_ms,
                                  alert_gap_ms,
                                }) => {
                                  const count = `${environment_id} ${sampled_successes.toLocaleString("ko-KR")}건`;
                                  return counter_gap_ms !== undefined &&
                                    alert_gap_ms !== undefined
                                    ? `${count} (최대 수집 간격 ${Math.max(counter_gap_ms, alert_gap_ms).toLocaleString("ko-KR")}ms)`
                                    : count;
                                },
                              )
                              .join(" · ")}
                            {req.proof.telemetry_window
                              .maximum_sample_gap_ms !== undefined &&
                              ` · 허용 ${req.proof.telemetry_window.maximum_sample_gap_ms.toLocaleString("ko-KR")}ms`}
                            {req.proof.telemetry_window.require_success_only &&
                              " · 2xx 이외 응답 0건"}
                          </small>
                        )}
                        {current && req.proof?.azure_blob_parity && (
                          <small>
                            Blob{" "}
                            {req.proof.azure_blob_parity.objects_verified.toLocaleString(
                              "ko-KR",
                            )}
                            개 ·{" "}
                            {req.proof.azure_blob_parity.bytes_verified.toLocaleString(
                              "ko-KR",
                            )}
                            바이트 일치
                          </small>
                        )}
                        {current && req.proof?.azure_vault_parity && (
                          <small>Key Vault 시크릿 버전 1건 일치</small>
                        )}
                        {current && req.proof?.ai_dispatch_evidence && (
                          <small>
                            공급자 시도·응답 검증{" "}
                            {req.proof.ai_dispatch_evidence.verified_requests}건
                          </small>
                        )}
                        {current && req.proof?.ai_quality_evidence && (
                          <small>
                            모델 시험 {req.proof.ai_quality_evidence.correct}/
                            {req.proof.ai_quality_evidence.cases}건 일치 · 최장{" "}
                            {req.proof.ai_quality_evidence.longest_case_ms.toLocaleString(
                              "ko-KR",
                            )}
                            ms
                            {req.result === "fail" && " · 등록 기준 미달"}
                          </small>
                        )}
                        {current && req.proof?.harbor_runtime_evidence && (
                          <small>
                            검증한 Harbor 이미지와 실행 이미지 일치{" "}
                            <code
                              title={
                                req.proof.harbor_runtime_evidence.image_sha256
                              }
                            >
                              {req.proof.harbor_runtime_evidence.image_sha256.slice(
                                0,
                                12,
                              )}
                            </code>
                          </small>
                        )}
                        {current && req.proof?.priced_comparison && (
                          <small>
                            비용 추정 · 기준{" "}
                            {req.proof.priced_comparison.period_hours}시간 ·
                            비교 {req.proof.priced_comparison.horizon_hours}시간
                            · {req.proof.priced_comparison.currency}
                            {" · "}
                            <code
                              title={req.proof.priced_comparison.record_sha256}
                            >
                              {req.proof.priced_comparison.record_sha256.slice(
                                0,
                                12,
                              )}
                            </code>
                          </small>
                        )}
                        {current && req.proof?.audit_continuity && (
                          <small>
                            기존 감사 기록{" "}
                            {req.proof.audit_continuity.matched_records.toLocaleString(
                              "ko-KR",
                            )}
                            건 일치 · 후속 기록{" "}
                            {req.proof.audit_continuity.new_records.toLocaleString(
                              "ko-KR",
                            )}
                            건
                            <br />
                            공급자 감사 수집 범위 미확인
                          </small>
                        )}
                        {current && req.proof?.retained_restore && (
                          <small>
                            보존 백업 복구{" "}
                            {req.proof.retained_restore.recovered_rows.toLocaleString(
                              "ko-KR",
                            )}
                            건 · 지정 시점 이후{" "}
                            {req.proof.retained_restore.excluded_later_rows.toLocaleString(
                              "ko-KR",
                            )}
                            건 제외
                            <br />
                            복구 시간 {
                              req.proof.retained_restore.recovery_ms
                            } / {req.proof.retained_restore.maximum_recovery_ms}
                            ms · 기준 시점 차이{" "}
                            {
                              req.proof.retained_restore.recovery_point_gap_ms
                            } /{" "}
                            {
                              req.proof.retained_restore
                                .maximum_recovery_point_gap_ms
                            }
                            ms
                          </small>
                        )}
                        {current && req.proof?.client_completion && (
                          <small>
                            요청 {req.proof.client_completion.requests}건 완료 ·
                            최대 완료{" "}
                            {req.proof.client_completion.maximum_completion_ms}{" "}
                            / {req.proof.client_completion.completion_budget_ms}
                            ms
                            <br />
                            쓰기 정지 상한{" "}
                            {
                              req.proof.client_completion
                                .write_admission_pause_ms
                            }{" "}
                            /{" "}
                            {req.proof.client_completion.write_pause_budget_ms}
                            ms
                            {req.proof.client_completion.first_upload && (
                              <>
                                <br />첫 전송 상한{" "}
                                {
                                  req.proof.client_completion.first_upload
                                    .maximum_delay_ms
                                }
                                {" / "}
                                {
                                  req.proof.client_completion.first_upload
                                    .budget_ms
                                }
                                ms
                              </>
                            )}
                            {req.proof.client_completion
                              .workload_profile_sha256 && (
                              <>
                                <br />
                                부하 프로필{" "}
                                <code>
                                  {
                                    req.proof.client_completion
                                      .workload_profile_sha256
                                  }
                                </code>
                              </>
                            )}
                            {req.proof.client_completion.fenced_intake && (
                              <>
                                <br />
                                쓰기 차단 중 접수·확정{" "}
                                {
                                  req.proof.client_completion.fenced_intake
                                    .confirmed
                                }
                                건
                              </>
                            )}
                          </small>
                        )}
                        {current && req.proof?.first_upload_overage && (
                          <small>
                            주문{" "}
                            {req.proof.first_upload_overage.completed_requests.toLocaleString(
                              "ko-KR",
                            )}
                            건 DB 대조 완료
                            {req.proof.first_upload_overage.late_requests !==
                              undefined && (
                              <>
                                {" · "}첫 전송 기한 초과{" "}
                                {req.proof.first_upload_overage.late_requests.toLocaleString(
                                  "ko-KR",
                                )}
                                건
                              </>
                            )}
                            <br />첫 전송 최장{" "}
                            {req.proof.first_upload_overage.maximum_delay_ms.toLocaleString(
                              "ko-KR",
                            )}
                            ms · 허용{" "}
                            {req.proof.first_upload_overage.budget_ms.toLocaleString(
                              "ko-KR",
                            )}
                            ms
                          </small>
                        )}
                      </span>
                    </li>
                  ))}
                </ul>
              </details>
            </article>
          );
        })}
      </div>
      <p className="panel-note">
        {native
          ? "이 앱에 등록된 이전 프로그램과 현재 유효한 서명 검증을 표시합니다."
          : "AWS·VM 시험의 실제 요청 응답을 연결합니다. 운영 이전 자격은 별도로 확인합니다."}
      </p>
    </section>
  );
}
