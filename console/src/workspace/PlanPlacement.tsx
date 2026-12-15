import { Fragment, useEffect, useState } from "react";
import { api } from "./auth";

const verifier = "independent-placement-v1";
const categories: Record<string, string> = {
  audit: "감사 로그",
  backups: "백업",
  business_data: "업무 데이터",
};
const results = { pass: "위치 확인", fail: "허용 범위 밖", unknown: "미확인" };

type PlannedPlacement = {
  id: string;
  scope: { environment_id: string; resource_id: string };
};
type Row = {
  obligation_id: string;
  verifier: string;
  category: string;
  environment_id: string;
  resource_id: string;
  allowed_zones: string[];
  observation_result: keyof typeof results;
  evidence_id: string | null;
  artifact_sha256: string | null;
  valid_until: string | null;
};
type Snapshot = {
  plan_id: string;
  plan_digest: string;
  compiled_digest: string;
  evaluated_at: string;
  usable_until: string;
  authorizes_execution: false;
  requirements: Row[];
};

export function independentPlacement(obligations: unknown[]) {
  return obligations.flatMap((obligation) => {
    const item = obligation as (PlannedPlacement & { verifier: string }) | null;
    if (
      item?.verifier === verifier &&
      typeof item.id === "string" &&
      typeof item.scope?.environment_id === "string" &&
      typeof item.scope?.resource_id === "string"
    )
      return [{ id: item.id, scope: item.scope }];
    return [];
  });
}

export function checkPlacement(
  raw: unknown,
  expected: {
    plan: string;
    digest: string;
    compiled: string;
    obligations: PlannedPlacement[];
  },
  now: number,
) {
  const snapshot = raw as Snapshot | null;
  const invalid = () => new Error("이 계획의 위치 증거를 확인할 수 없습니다.");
  if (
    !snapshot ||
    snapshot.plan_id !== expected.plan ||
    snapshot.plan_digest !== expected.digest ||
    snapshot.compiled_digest !== expected.compiled ||
    snapshot.authorizes_execution !== false ||
    !Array.isArray(snapshot.requirements) ||
    snapshot.requirements.length !== expected.obligations.length
  )
    throw invalid();
  const at = Date.parse(snapshot.evaluated_at);
  const until = Date.parse(snapshot.usable_until);
  if (!(at <= now + 5_000 && until > now && until > at && until <= at + 15_000))
    throw invalid();
  const matched = new Set<string>();
  for (const row of snapshot.requirements) {
    const planRow = expected.obligations.find(
      (item) => item.id === row?.obligation_id,
    );
    if (
      !planRow ||
      matched.has(planRow.id) ||
      row.verifier !== verifier ||
      row.obligation_id !== `residency.${row.category}` ||
      row.environment_id !== planRow.scope.environment_id ||
      row.resource_id !== planRow.scope.resource_id ||
      !Object.hasOwn(results, row.observation_result) ||
      !Array.isArray(row.allowed_zones) ||
      row.allowed_zones.length === 0 ||
      row.allowed_zones.some((zone) => typeof zone !== "string" || !zone.length)
    )
      throw invalid();
    if (row.evidence_id === null) {
      if (
        row.observation_result !== "unknown" ||
        row.artifact_sha256 !== null ||
        row.valid_until !== null
      )
        throw invalid();
    } else if (
      typeof row.evidence_id !== "string" ||
      !row.evidence_id.length ||
      !/^[0-9a-f]{64}$/.test(row.artifact_sha256 || "") ||
      !(Date.parse(row.valid_until || "") >= until)
    ) {
      throw invalid();
    }
    matched.add(planRow.id);
  }
  return snapshot;
}

export function PlanPlacement({
  path,
  plan,
  digest,
  compiled,
  obligations,
}: {
  path: string;
  plan: string;
  digest: string;
  compiled: string;
  obligations: unknown[];
}) {
  const [snapshot, setSnapshot] = useState<Snapshot>();
  const [status, setStatus] = useState("위치 증거 조회 중");
  const [sequence, refresh] = useState(0);
  useEffect(() => {
    const planned = independentPlacement(obligations);
    if (!planned.length) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    api<unknown>(path + "/placement-observations")
      .then((raw) => {
        const now = Date.now();
        const checked = checkPlacement(
          raw,
          { plan, digest, compiled, obligations: planned },
          now,
        );
        if (!active) return;
        setSnapshot(checked);
        setStatus(
          checked.requirements.some((row) => row.evidence_id === null)
            ? "확인되지 않은 위치가 있습니다."
            : "등록된 서명 증거를 조회했습니다.",
        );
        timer = setTimeout(
          () => {
            setSnapshot(undefined);
            setStatus("조회 유효기간 만료 · 다시 조회해 주세요.");
          },
          Date.parse(checked.usable_until) - now,
        );
      })
      .catch(() => {
        if (!active) return;
        setSnapshot(undefined);
        setStatus("현재 위치 증거 미확인");
      });
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [path, plan, digest, compiled, obligations, sequence]);
  if (!independentPlacement(obligations).length) return null;

  return (
    <section aria-label="데이터 위치 증거">
      <h3>데이터 위치 증거</h3>
      <p aria-live="polite">{status}</p>
      <dl className="workspace-binding">
        {snapshot?.requirements.map((row) => (
          <Fragment key={row.obligation_id}>
            <dt>{categories[row.category] ?? row.category}</dt>
            <dd>
              <strong>{results[row.observation_result]}</strong>
              <span> · 허용 위치 {row.allowed_zones.join(", ")}</span>
              {row.evidence_id && <small> · 증거 {row.evidence_id}</small>}
            </dd>
          </Fragment>
        ))}
      </dl>
      <button
        className="button secondary"
        type="button"
        onClick={() => {
          setSnapshot(undefined);
          setStatus("위치 증거 조회 중");
          refresh((value) => value + 1);
        }}
      >
        위치 증거 새로고침
      </button>
      <p>전환 시 이전 게이트가 최신 증거와 승인 상태를 다시 확인합니다.</p>
    </section>
  );
}
