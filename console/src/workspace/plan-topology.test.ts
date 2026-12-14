import { expect, it } from "vitest";
import {
  anchoredTopologyTime,
  checkedPlanTopology,
  drawPlanTopology,
  nextTopologyFrame,
} from "./PlanTopology";

const at = Date.parse("2026-12-08T00:00:00Z");
const date = (ms: number) => new Date(at + ms).toISOString();
const id = "plan-a";
const digest = "c".repeat(64);
const plan = {
  plan_id: id,
  plan_digest: digest,
  authorizes_execution: false,
  state: "current",
  snapshot_origin: "kubernetes_api",
  snapshot_sha256: "a".repeat(64),
  source_environment_id: "aws",
  target_environment_id: "onprem",
  observed_at: date(0),
  valid_until: date(10000),
  nodes: [
    {
      id: "service",
      name: "Service",
      kind: "service",
      backend: "http",
      environment_id: "aws",
      resource_id: "service",
      selected: true,
      security_hold: false,
      health: null,
    },
    {
      id: "storage",
      name: "Storage",
      kind: "storage",
      backend: "s3",
      environment_id: "aws",
      resource_id: "storage",
      selected: false,
      security_hold: true,
      health: null,
    },
  ],
  relations: [
    { source: "service", target: "storage", kind: "uses", required: true },
  ],
};

it("displays a scoped hold and potential dependency impact without asserting traffic or isolation", () => {
  const view = drawPlanTopology(checkedPlanTopology(plan, id, digest)!, at);
  expect(view.nodes[0]).toMatchObject({ health: "unknown", potential: true });
  expect(view.nodes[1]).toMatchObject({
    health: "impacted",
    statusLabel: "보안 보류",
  });
  expect(view.edges[0]).toMatchObject({ state: "idle", label: "사용 · 필수" });
  const expired = drawPlanTopology(
    checkedPlanTopology(plan, id, digest)!,
    at + 10000,
  );
  expect(expired.nodes.map((node) => node.health)).toEqual([
    "unknown",
    "unknown",
  ]);
  expect(
    expired.nodes.every((node) => !node.potential && !node.statusLabel),
  ).toBe(true);
});

it("rejects authority claims, plan mismatch and unregistered endpoints", () => {
  expect(() =>
    checkedPlanTopology({ ...plan, authorizes_execution: true }, id, digest),
  ).toThrow();
  expect(() => checkedPlanTopology(plan, "other-plan", digest)).toThrow();
  expect(() =>
    checkedPlanTopology(
      { ...plan, relations: [{ ...plan.relations[0], target: "unknown" }] },
      id,
      digest,
    ),
  ).toThrow();
});

it("expires a response from the server clock and monotonic request duration", () => {
  const graph = checkedPlanTopology(plan, id, digest)!;
  const receivedLate = anchoredTopologyTime(graph.observed_at, 700, 10_700);
  expect(receivedLate).toBe(at + 10_000);
  expect(drawPlanTopology(graph, receivedLate).nodes[1].health).toBe("unknown");
  const receivedOnTime = anchoredTopologyTime(graph.observed_at, 700, 701);
  expect(drawPlanTopology(graph, receivedOnTime).nodes[1].health).toBe(
    "impacted",
  );
  expect(drawPlanTopology(graph, at - 1).nodes[1].health).toBe("unknown");
  expect(() =>
    checkedPlanTopology({ ...plan, valid_until: date(-1) }, id, digest),
  ).toThrow();
});

it("keeps the original anchor for repeated observations and rejects older polls", () => {
  const graph = checkedPlanTopology(plan, id, digest)!;
  const newer = { ...graph, observed_at: date(1) };
  const frame = nextTopologyFrame(null, newer, 400)!;
  expect(nextTopologyFrame(frame, graph, 6_900)).toBeNull();
  const repeated = nextTopologyFrame(frame, newer, 6_900)!;
  expect(repeated.started).toBe(400);
  const expired = anchoredTopologyTime(
    newer.observed_at,
    repeated.started,
    10_400,
  );
  expect(drawPlanTopology(repeated.map, expired).nodes[1].health).toBe(
    "unknown",
  );
  expect(
    nextTopologyFrame(frame, { ...newer, observed_at: date(2) }, 12_000)
      ?.started,
  ).toBe(12_000);
});
