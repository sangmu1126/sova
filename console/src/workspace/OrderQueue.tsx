const counts = [
  "accepted_orders",
  "review_orders",
  "confirmed_orders",
] as const;

type ObservationScope = {
  source: "prometheus_order_intake";
  authorizes_execution: false;
  environment_id: string;
};

export type OrderQueueFrame = ObservationScope &
  (
    | { state: "unavailable" | "expired" }
    | {
        state: "observed";
        query_route?: "fallback";
        observed_at: string;
        valid_until: string;
        accepted_orders: number;
        review_orders: number;
        confirmed_orders: number;
        oldest_accepted_seconds: number;
      }
  );

export function orderQueueRefreshDelay(data: OrderQueueFrame, current: number) {
  if (data.state === "observed")
    return Math.max(2000, Date.parse(data.valid_until) - current);
  return data.state === "unavailable" ? 5000 : 15000;
}

export function checkOrderQueue(raw: unknown): OrderQueueFrame {
  const frame = raw as OrderQueueFrame;
  if (
    frame?.source !== "prometheus_order_intake" ||
    frame.authorizes_execution !== false ||
    typeof frame.environment_id !== "string" ||
    !/^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/.test(frame.environment_id)
  )
    throw new Error("주문 지표의 환경을 확인하지 못했습니다.");
  if (frame.state === "unavailable" || frame.state === "expired") {
    if (Object.keys(frame).length !== 4)
      throw new Error("유효하지 않은 주문 지표가 포함됐습니다.");
    return frame;
  }
  if (
    frame.state !== "observed" ||
    (frame.query_route !== undefined && frame.query_route !== "fallback") ||
    Object.keys(frame).length !== (frame.query_route === "fallback" ? 11 : 10)
  )
    throw new Error("주문 지표 상태를 확인하지 못했습니다.");
  const observed = Date.parse(frame.observed_at);
  const expiry = Date.parse(frame.valid_until);
  if (
    !Number.isFinite(observed) ||
    !Number.isFinite(expiry) ||
    expiry <= observed ||
    expiry - observed > 120000 ||
    counts.some((name) => !Number.isInteger(frame[name]) || frame[name] < 0) ||
    counts.reduce((total, name) => total + frame[name], 0) > 4096 ||
    !Number.isFinite(frame.oldest_accepted_seconds) ||
    frame.oldest_accepted_seconds < 0 ||
    frame.oldest_accepted_seconds > 3600 ||
    (frame.accepted_orders === 0 && frame.oldest_accepted_seconds !== 0)
  )
    throw new Error("등록된 주문 지표를 확인하지 못했습니다.");
  return frame;
}

export function OrderQueue({
  data,
  tick,
}: {
  data: OrderQueueFrame;
  tick: number;
}) {
  const current =
    data.state === "observed" && tick < Date.parse(data.valid_until);
  return (
    <section aria-label="주문 접수 상태">
      <h3>주문 접수 상태</h3>
      <p>환경 {data.environment_id}</p>
      {current ? (
        <>
          {data.query_route === "fallback" && <p>대체 저장소 조회</p>}
          <table className="workspace-observations-table">
            <thead>
              <tr>
                <th>처리 대기</th>
                <th>검토 필요</th>
                <th>확정</th>
                <th>가장 오래된 대기</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td>{data.accepted_orders}건</td>
                <td>{data.review_orders}건</td>
                <td>{data.confirmed_orders}건</td>
                <td>
                  {data.accepted_orders > 0
                    ? `${data.oldest_accepted_seconds.toFixed(1)}초`
                    : "대기 없음"}
                </td>
              </tr>
            </tbody>
          </table>
          <p>
            관측 시각{" "}
            <time dateTime={data.observed_at}>{data.observed_at}</time>
          </p>
        </>
      ) : (
        <p>
          {data.state === "unavailable"
            ? "현재 주문 지표 미확인"
            : "주문 지표 유효 기간 만료"}
        </p>
      )}
    </section>
  );
}
