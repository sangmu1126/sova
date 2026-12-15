import { Fragment, useEffect, useState } from "react";
import { api } from "./auth";

const labels = { pass: "통과", fail: "실패", unknown: "미확인" } as const;
const checks: Record<string, string> = {
  "runtime.linux_vm.prepared": "Linux VM 준비",
  "runtime.linux_vm.pre_activation": "쓰기 전환 직전 Linux VM 확인",
  "runtime.linux_vm.indexed.prepared": "Linux VM 준비",
  "runtime.linux_vm.indexed.pre_activation": "쓰기 전환 직전 Linux VM 확인",
  "fence.source_writes_denied": "출발지 쓰기 차단",
};
const reasons: Record<string, string> = {
  no_plan_measurement: "이 계획에서 받은 측정이 없습니다.",
  ambiguous_measurement: "같은 시각에 여러 측정이 기록됐습니다.",
  measurement_not_current_or_verifiable:
    "유효한 서명과 측정 기록을 확인할 수 없습니다.",
};
const sha = /^[a-f0-9]{64}$/;
const maxAge = 15_000;

type Check = {
  obligation_id: string;
  state: keyof typeof labels;
  reason?: string;
  evidence_id?: string;
  artifact_digest?: string;
  observed_at?: string;
  valid_until?: string;
};
type Report = {
  plan_id: string;
  plan_digest: string;
  evaluated_at: string;
  authorizes_execution: false;
  checks: Check[];
};

export function checkedWorkerEvidence(
  raw: unknown,
  plan: string,
  digest: string,
  obligations: Set<string>,
  now: number,
) {
  const value = raw as Report | null;
  const invalid = () => new Error("이 계획의 측정 기록을 확인할 수 없습니다.");
  if (
    value?.plan_id !== plan ||
    value.plan_digest !== digest ||
    value.authorizes_execution !== false ||
    !Array.isArray(value.checks) ||
    value.checks.length > obligations.size
  )
    throw invalid();
  const evaluated = Date.parse(value.evaluated_at);
  if (!(evaluated <= now + 5000 && evaluated > now - maxAge)) throw invalid();
  let expires = Math.min(now + maxAge, evaluated + maxAge);
  const seen = new Set<string>();
  for (const row of value.checks) {
    if (
      !row ||
      !obligations.has(row.obligation_id) ||
      seen.has(row.obligation_id) ||
      !Object.hasOwn(labels, row.state)
    )
      throw invalid();
    seen.add(row.obligation_id);
    if (row.state === "unknown") {
      if (
        !Object.hasOwn(reasons, row.reason || "") ||
        ["artifact_digest", "evidence_id", "observed_at", "valid_until"].some(
          (key) => Object.hasOwn(row, key),
        )
      )
        throw invalid();
    } else {
      const at = Date.parse(row.observed_at || "");
      const until = Date.parse(row.valid_until || "");
      if (
        typeof row.evidence_id !== "string" ||
        !/^ev-[a-f0-9]{16}$/.test(row.evidence_id) ||
        !sha.test(row.artifact_digest || "") ||
        !(at <= evaluated && until > Math.max(evaluated, now)) ||
        row.reason !== undefined
      )
        throw invalid();
      expires = Math.min(expires, until);
    }
  }
  return { report: value, expires };
}

export function PlanWorkerEvidence({
  path,
  plan,
  digest,
  obligations,
}: {
  path: string;
  plan: string;
  digest: string;
  obligations: unknown[];
}) {
  const ids = JSON.stringify(
    obligations.flatMap((entry) => {
      const value = entry as { id?: unknown } | null;
      return typeof value?.id === "string" ? [value.id] : [];
    }),
  );
  const [report, setReport] = useState<Report>();
  const [status, setStatus] = useState("측정 기록 조회 중");
  useEffect(() => {
    const lifetime = new AbortController();
    const expected = new Set<string>(JSON.parse(ids));
    let refresh: ReturnType<typeof setTimeout>;
    let expiry: ReturnType<typeof setTimeout>;
    async function read() {
      try {
        const raw = await api<unknown>(
          path + "/worker-evidence",
          undefined,
          undefined,
          AbortSignal.any([lifetime.signal, AbortSignal.timeout(4500)]),
        );
        if (lifetime.signal.aborted) return;
        const now = Date.now();
        const next = checkedWorkerEvidence(raw, plan, digest, expected, now);
        clearTimeout(expiry);
        setReport(next.report);
        setStatus(
          next.report.checks.length
            ? ""
            : "이 계획에 표시할 실행 측정이 없습니다.",
        );
        expiry = setTimeout(() => {
          setReport(undefined);
          setStatus("측정 기록 유효기간 만료");
        }, next.expires - now);
      } catch {
        if (lifetime.signal.aborted) return;
        clearTimeout(expiry);
        setReport(undefined);
        setStatus("측정 기록 미확인");
      }
      refresh = setTimeout(() => void read(), 5000);
    }
    void read();
    return () => {
      lifetime.abort();
      clearTimeout(refresh);
      clearTimeout(expiry);
    };
  }, [digest, ids, path, plan]);

  return (
    <section aria-label="계획별 실행 측정">
      <h3>계획별 실행 측정</h3>
      {status && <p aria-live="polite">{status}</p>}
      <dl className="workspace-binding">
        {report?.plan_id === plan &&
          report.plan_digest === digest &&
          report.checks.map((row) => (
            <Fragment key={row.obligation_id}>
              <dt>{checks[row.obligation_id] ?? row.obligation_id}</dt>
              <dd>
                <strong>{labels[row.state]}</strong>
                {row.reason && <p>{reasons[row.reason]}</p>}
                {row.evidence_id && (
                  <details>
                    <summary>서명 증거</summary>
                    <div>{row.evidence_id}</div>
                    <code>{row.artifact_digest}</code>
                    <div>
                      측정 시각{" "}
                      <time dateTime={row.observed_at}>{row.observed_at}</time>
                    </div>
                  </details>
                )}
              </dd>
            </Fragment>
          ))}
      </dl>
    </section>
  );
}
