const names = {
  compute: "컴퓨팅",
  storage: "저장소",
  network: "네트워크",
  backup: "백업",
  operations: "운영",
  shared: "공유 비용",
};

export type OnPremCostFrame =
  | { state: "unavailable"; reason: string }
  | {
      state: "fresh" | "historical";
      environment_id: string;
      kind: "estimated";
      currency: string;
      period_hours: string;
      total: string;
      depreciation: string;
      electricity: string;
      excluding_depreciation: string;
      items: { category: keyof typeof names; amount: string }[];
      observed_at: string;
      valid_until: string;
      record_sha256: string;
      comparison_authorized: false;
      energy_evidence?: {
        scope: "application" | "shared_host";
        allocated_kwh: string;
        start_at?: string;
        end_at?: string;
      };
    };

const decimal = (value: unknown) =>
  typeof value === "string" && /^\d{1,21}(\.\d{1,8})?$/.test(value);

function units(value: string) {
  const [whole, fraction = ""] = value.split(".");
  return BigInt(whole + fraction.padEnd(8, "0"));
}

export function checkOnPremCost(cost: OnPremCostFrame) {
  if (cost?.state === "unavailable" && typeof cost.reason === "string") return;
  if (
    !cost ||
    (cost.state !== "fresh" && cost.state !== "historical") ||
    cost.kind !== "estimated" ||
    cost.comparison_authorized !== false ||
    typeof cost.environment_id !== "string" ||
    !cost.environment_id ||
    !/^[A-Z]{3}$/.test(cost.currency) ||
    !/^[a-f0-9]{64}$/.test(cost.record_sha256) ||
    !(Date.parse(cost.valid_until) > Date.parse(cost.observed_at)) ||
    ![
      cost.period_hours,
      cost.total,
      cost.depreciation,
      cost.electricity,
      cost.excluding_depreciation,
    ].every(decimal) ||
    !Array.isArray(cost.items) ||
    cost.items.length !== Object.keys(names).length ||
    new Set(cost.items.map((item) => item?.category)).size !==
      cost.items.length ||
    cost.items.some(
      (item) =>
        !item || !Object.hasOwn(names, item.category) || !decimal(item.amount),
    )
  )
    throw new Error(
      "온프레미스 비용 추정의 범위와 근거를 확인하지 못했습니다.",
    );
  const total = units(cost.total);
  const depreciation = units(cost.depreciation);
  if (
    units(cost.period_hours) <= 0n ||
    total !== cost.items.reduce((sum, row) => sum + units(row.amount), 0n) ||
    total - depreciation !== units(cost.excluding_depreciation) ||
    units(cost.items.find((row) => row.category === "compute")!.amount) !==
      depreciation + units(cost.electricity)
  )
    throw new Error("온프레미스 비용 합계와 항목이 일치하지 않습니다.");
  if (cost.energy_evidence !== undefined) {
    const energy = cost.energy_evidence;
    if (
      !energy ||
      !["application", "shared_host"].includes(energy.scope) ||
      typeof energy.allocated_kwh !== "string" ||
      !/^\d{1,19}(\.\d{1,16})?$/.test(energy.allocated_kwh)
    )
      throw new Error("온프레미스 전력 계량 근거를 확인하지 못했습니다.");
    if (energy.start_at !== undefined || energy.end_at !== undefined) {
      if (
        typeof energy.start_at !== "string" ||
        typeof energy.end_at !== "string" ||
        !(
          Date.parse(energy.start_at) < Date.parse(energy.end_at) &&
          Date.parse(energy.end_at) <= Date.parse(cost.observed_at)
        )
      )
        throw new Error("온프레미스 전력 계량 기간을 확인하지 못했습니다.");
    }
  }
}

export function OnPremCost({
  data,
  tick,
}: {
  data: OnPremCostFrame;
  tick: number;
}) {
  if (data.state === "unavailable")
    return <p>온프레미스 비용을 추정할 수 있는 자료가 없습니다.</p>;
  const label =
    data.state === "fresh" && Date.parse(data.valid_until) > tick
      ? "유효"
      : "과거 기록";
  return (
    <section aria-label="온프레미스 비용 추정">
      <h3>온프레미스 비용 추정 · {label}</h3>
      <p>
        {data.environment_id} · {data.period_hours}시간 · {data.currency}
      </p>
      <dl>
        <dt>총 운영 비용</dt>
        <dd>{data.total}</dd>
        <dt>감가상각</dt>
        <dd>{data.depreciation}</dd>
        <dt>전력</dt>
        <dd>
          {data.electricity}
          {data.energy_evidence && (
            <>
              {" "}
              · {data.energy_evidence.allocated_kwh} kWh ·{" "}
              {data.energy_evidence.scope === "application"
                ? "앱 전용 계량"
                : "공유 호스트 계량 배분"}
              {data.energy_evidence.start_at && data.energy_evidence.end_at && (
                <small>
                  {" "}
                  · 계량 기간 {data.energy_evidence.start_at} ~{" "}
                  {data.energy_evidence.end_at}
                </small>
              )}
            </>
          )}
        </dd>
        <dt>감가상각 제외 운영비</dt>
        <dd>{data.excluding_depreciation}</dd>
      </dl>
      <table>
        <thead>
          <tr>
            <th scope="col">비용 항목</th>
            <th scope="col">추정 금액</th>
          </tr>
        </thead>
        <tbody>
          {data.items.map(({ category, amount }) => (
            <tr key={category}>
              <th scope="row">{names[category]}</th>
              <td>{amount}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p>
        근거 관측 {data.observed_at} · 유효 기한 {data.valid_until}
      </p>
    </section>
  );
}
