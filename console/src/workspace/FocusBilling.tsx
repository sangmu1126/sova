const PROVIDERS = { aws: "AWS", gcp: "Google Cloud", azure: "Azure" } as const;
const UNAVAILABLE = {
  no_matching_charge_rows: "등록 범위에 해당하는 청구 항목 없음",
  unverified_billing_extract: "등록한 청구 자료를 확인할 수 없음",
} as const;
const noPrevious = {
  previous_export_without_matching_charges:
    "이전 자료에 귀속 청구 항목이 없습니다.",
  previous_export_unverified: "이전 청구 자료를 확인할 수 없습니다.",
} as const;
const delta = /^-?[0-9]{1,25}(\.[0-9]{1,18})?$/;

type ExportChange =
  | { state: "unavailable"; reason: keyof typeof noPrevious }
  | {
      state: "compared";
      previous_collected_at: string;
      prior_file_sha256: string;
      billed_cost_delta: string;
      effective_cost_delta: string;
    };

type Source = {
  provider: keyof typeof PROVIDERS;
  environment_id: string;
  period_start: string;
  period_end_exclusive: string;
  valid_until: string;
  charge_window?: { start: string; end: string };
} & (
  | { state: "unavailable"; reason?: keyof typeof UNAVAILABLE }
  | { state: "expired" }
  | {
      state: "observed";
      currency: string;
      matched_rows: number;
      billed_cost: string;
      effective_cost: string;
      file_sha256: string;
      collected_at?: string;
      export_change?: ExportChange;
    }
);

export type FocusBillingFrame = {
  source: "operator_pinned_focus_export";
  sources: Source[];
  complete_invoice: false;
  comparison_authorized: false;
  authorizes_execution: false;
};

export function checkFocusBilling(raw: unknown) {
  const frame = raw as FocusBillingFrame;
  if (
    frame?.source !== "operator_pinned_focus_export" ||
    frame.complete_invoice !== false ||
    frame.comparison_authorized !== false ||
    frame.authorizes_execution !== false ||
    !Array.isArray(frame.sources) ||
    frame.sources.length < 1 ||
    frame.sources.length > 3
  ) {
    throw new Error("비용 내보내기 범위를 확인할 수 없습니다.");
  }
  const environments = new Set<string>();
  for (const row of frame.sources) {
    if (
      !row ||
      !Object.hasOwn(PROVIDERS, row.provider) ||
      typeof row.environment_id !== "string" ||
      !row.environment_id ||
      environments.has(row.environment_id) ||
      !/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(row.period_start) ||
      !/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(row.period_end_exclusive) ||
      !(Date.parse(row.period_start) < Date.parse(row.period_end_exclusive)) ||
      !Number.isFinite(Date.parse(row.valid_until)) ||
      !["observed", "unavailable", "expired"].includes(row.state)
    ) {
      throw new Error("비용 내보내기의 환경과 날짜가 올바르지 않습니다.");
    }
    environments.add(row.environment_id);
    if (
      "reason" in row &&
      (row.state !== "unavailable" ||
        (row.reason !== undefined && !Object.hasOwn(UNAVAILABLE, row.reason)))
    ) {
      throw new Error("비용 내보내기 확인 상태가 올바르지 않습니다.");
    }
    const window = row.charge_window;
    if (
      window !== undefined &&
      (!window ||
        typeof window.start !== "string" ||
        typeof window.end !== "string" ||
        !window.start.endsWith("+00:00") ||
        !window.end.endsWith("+00:00") ||
        !(
          Date.parse(row.period_start) <= Date.parse(window.start) &&
          Date.parse(window.start) < Date.parse(window.end) &&
          Date.parse(window.end) <= Date.parse(row.period_end_exclusive)
        ))
    ) {
      throw new Error("비용 내보내기의 실제 과금 기간이 올바르지 않습니다.");
    }
    if (
      row.state === "observed" &&
      (!/^[A-Z]{3}$/.test(row.currency) ||
        !Number.isInteger(row.matched_rows) ||
        row.matched_rows < 1 ||
        row.matched_rows > 250_000 ||
        !/^[a-f0-9]{64}$/.test(row.file_sha256) ||
        [row.billed_cost, row.effective_cost].some(
          (item) =>
            typeof item !== "string" ||
            !/^-?[0-9]{1,24}(\.[0-9]{1,18})?$/.test(item),
        ))
    ) {
      throw new Error("비용 내보내기의 금액이나 근거를 확인할 수 없습니다.");
    }
    if ("export_change" in row || "collected_at" in row) {
      if (row.state !== "observed" || !row.export_change || !row.collected_at)
        throw new Error("비용 내보내기 변경 기록을 확인할 수 없습니다.");
      const collected = Date.parse(row.collected_at);
      const change = row.export_change;
      if (
        !Number.isFinite(collected) ||
        !(collected < Date.parse(row.valid_until)) ||
        (change.state === "unavailable"
          ? !Object.hasOwn(noPrevious, change.reason)
          : change.state !== "compared" ||
            !(Date.parse(change.previous_collected_at) < collected) ||
            !/^[a-f0-9]{64}$/.test(change.prior_file_sha256) ||
            ![change.billed_cost_delta, change.effective_cost_delta].every(
              (value) => typeof value === "string" && delta.test(value),
            ))
      )
        throw new Error("이전 청구 자료와 변경액의 근거를 확인할 수 없습니다.");
    }
  }
}

export function FocusBilling({
  data,
  tick,
}: {
  data: FocusBillingFrame;
  tick: number;
}) {
  return (
    <section aria-label="클라우드별 앱 귀속 비용">
      <h3>클라우드별 앱 귀속 비용</h3>
      <p>
        등록된 비용 파일에서 앱에 귀속된 항목만 표시합니다. 통화와 청구 기간은
        환경별로 확인할 수 있습니다.
      </p>
      <table className="workspace-observations-table">
        <thead>
          <tr>
            <th>환경</th>
            <th>청구 기간</th>
            <th>청구 기준</th>
            <th>약정 상각 반영</th>
            <th>근거</th>
          </tr>
        </thead>
        <tbody>
          {data.sources.map((row) => {
            const current =
              row.state === "observed" && tick < Date.parse(row.valid_until);
            const status =
              row.state === "unavailable" ? "미확인" : "유효기간 만료";
            return (
              <tr key={row.environment_id}>
                <td>
                  {PROVIDERS[row.provider]} · {row.environment_id}
                </td>
                <td>
                  {row.period_start}–{row.period_end_exclusive} (종료일 제외)
                  {row.charge_window && (
                    <small>
                      <br />
                      과금 범위 (UTC){" "}
                      {row.charge_window.start.slice(0, -6).replace("T", " ")}–
                      {row.charge_window.end.slice(0, -6).replace("T", " ")}
                    </small>
                  )}
                </td>
                <td>
                  {current ? `${row.currency} ${row.billed_cost}` : status}
                </td>
                <td>
                  {current ? `${row.currency} ${row.effective_cost}` : "—"}
                </td>
                <td>
                  {row.state === "unavailable" &&
                    row.reason &&
                    UNAVAILABLE[row.reason]}
                  {current && (
                    <details>
                      <summary>{row.matched_rows}개 항목</summary>
                      <code>{row.file_sha256}</code>
                    </details>
                  )}
                  {current && row.export_change?.state === "compared" && (
                    <details>
                      <summary>직전 청구 자료와 비교</summary>
                      <div>
                        청구 기준 변화 {row.currency}{" "}
                        {row.export_change.billed_cost_delta}
                      </div>
                      <div>
                        약정 상각 반영 변화 {row.currency}{" "}
                        {row.export_change.effective_cost_delta}
                      </div>
                      <time dateTime={row.export_change.previous_collected_at}>
                        {row.export_change.previous_collected_at}
                      </time>
                      <br />
                      <code>{row.export_change.prior_file_sha256}</code>
                    </details>
                  )}
                  {current && row.export_change?.state === "unavailable" && (
                    <p>{noPrevious[row.export_change.reason]}</p>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}
