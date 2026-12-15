import { useEffect, useState } from "react";
import { api } from "./auth";

const states = {
  evidence_satisfied: "독립 검증 근거 충족",
  blocked: "독립 검증 근거 미충족",
  held: "보안 보류",
  withdrawn: "후보 철회",
  unavailable: "현재 검증 근거 미확인",
};
const checks = {
  "input-binding": "원본·테스트·이미지 일치",
  "egress-denial": "허용되지 않은 외부 통신 차단",
  "independent-verifier": "독립 검증 결과",
};
const results = {
  pass: "통과",
  fail: "실패",
  unknown: "미확인",
  not_applicable: "적용 제외",
};
const sha256 = /^[0-9a-f]{64}$/;
const refreshIntervalMs = 10_000;

type Evidence = {
  application_id: string;
  candidate_id: string;
  registration_sha256: string;
  environment_id: string;
  resource_id: string;
  image_digest: string;
  image_architecture?: "arm64" | "amd64";
  image_index_digest?: string;
  execution_authorized: false;
  state: keyof typeof states;
  valid_until?: string;
  results?: { id: string; result: keyof typeof results }[];
};

export function checkHarborEvidence(
  raw: unknown,
  application: string,
  candidate: string,
): Evidence {
  const evidence = raw as Evidence;
  if (
    !evidence ||
    evidence.application_id !== application ||
    evidence.candidate_id !== candidate ||
    !sha256.test(evidence.registration_sha256) ||
    !sha256.test(evidence.image_digest) ||
    typeof evidence.environment_id !== "string" ||
    !evidence.environment_id ||
    typeof evidence.resource_id !== "string" ||
    !evidence.resource_id ||
    evidence.execution_authorized !== false ||
    !Object.hasOwn(states, evidence.state)
  ) {
    throw new Error("등록한 Harbor 검증 범위를 확인할 수 없습니다.");
  }
  if (
    evidence.image_architecture !== undefined ||
    evidence.image_index_digest !== undefined
  ) {
    if (
      !["arm64", "amd64"].includes(evidence.image_architecture || "") ||
      !sha256.test(evidence.image_index_digest || "") ||
      evidence.image_index_digest === evidence.image_digest
    )
      throw new Error("등록한 Harbor 이미지 아키텍처를 확인할 수 없습니다.");
  }
  if (evidence.state === "evidence_satisfied" || evidence.state === "blocked") {
    const rows = evidence.results;
    if (
      !Number.isFinite(Date.parse(evidence.valid_until || "")) ||
      !Array.isArray(rows) ||
      rows.length !== Object.keys(checks).length ||
      rows.some(
        (row) =>
          !row ||
          typeof row.id !== "string" ||
          !row.id.startsWith("sandbox-artifact:") ||
          !Object.hasOwn(checks, row.id.split(":").at(-1) || "") ||
          !Object.hasOwn(results, row.result),
      ) ||
      new Set(rows.map((row) => row.id.split(":").at(-1))).size !==
        rows.length ||
      (evidence.state === "evidence_satisfied") !==
        rows.every((row) => row.result === "pass")
    ) {
      throw new Error("후보 검증 결과를 확인할 수 없습니다.");
    }
  } else if (
    evidence.results !== undefined ||
    evidence.valid_until !== undefined
  ) {
    throw new Error("현재 검증 결과를 확인할 수 없습니다.");
  }
  return evidence;
}

export function HarborEvidence({
  application,
  candidate,
}: {
  application: string;
  candidate: string;
}) {
  const [data, setData] = useState<Evidence>();
  const [error, setError] = useState(false);
  const [version, refresh] = useState(0);
  const [expired, setExpired] = useState(false);
  useEffect(() => {
    const request = new AbortController();
    let expiryTimer: ReturnType<typeof setTimeout> | undefined;
    let refreshTimer: ReturnType<typeof setTimeout> | undefined;
    setData(undefined);
    setError(false);
    setExpired(false);
    async function read() {
      try {
        const raw = await api<unknown>(
          `/applications/${encodeURIComponent(application)}/harbor-evidence/${candidate}`,
          undefined,
          undefined,
          request.signal,
        );
        if (request.signal.aborted) return;
        const evidence = checkHarborEvidence(raw, application, candidate);
        clearTimeout(expiryTimer);
        const remaining = evidence.valid_until
          ? Date.parse(evidence.valid_until) - Date.now()
          : null;
        setError(false);
        setExpired(remaining !== null && remaining <= 0);
        setData(evidence);
        if (remaining !== null && remaining > 0) {
          expiryTimer = setTimeout(
            () => setExpired(true),
            Math.min(remaining, refreshIntervalMs * 2),
          );
        }
      } catch {
        if (request.signal.aborted) return;
        clearTimeout(expiryTimer);
        setData(undefined);
        setError(true);
      }
      refreshTimer = setTimeout(() => void read(), refreshIntervalMs);
    }
    void read();
    return () => {
      request.abort();
      clearTimeout(expiryTimer);
      clearTimeout(refreshTimer);
    };
  }, [application, candidate, version]);

  return (
    <section className="native-card" aria-label="Harbor 후보 검증">
      <h2>Harbor 후보 검증</h2>
      <button
        type="button"
        className="button secondary"
        onClick={() => refresh((value) => value + 1)}
      >
        후보 증거 새로고침
      </button>
      <p aria-live="polite">
        {error
          ? "후보 증거를 읽지 못했습니다."
          : expired
            ? "후보 증거를 다시 확인해야 합니다."
            : data
              ? states[data.state]
              : "후보 증거 조회 중"}
      </p>
      {data && !expired && (
        <>
          <p>
            {data.environment_id} / {data.resource_id}
          </p>
          <p>
            이미지 <code>sha256:{data.image_digest}</code>
          </p>
          {data.image_index_digest && (
            <p>
              Linux {data.image_architecture} · OCI 인덱스{" "}
              <code>sha256:{data.image_index_digest}</code>
            </p>
          )}
          {data.results && (
            <ul>
              {data.results.map((row) => (
                <li key={row.id}>
                  {checks[row.id.split(":").at(-1) as keyof typeof checks]} ·{" "}
                  {results[row.result]}
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  );
}
