import { describe, expect, it } from "vitest";
import { checkedWorkerEvidence } from "./PlanWorkerEvidence";

const now = Date.parse("2026-12-15T08:00:00Z");
const digest = "a".repeat(64);
const id = "runtime.linux_vm.pre_activation";
const pass = {
  obligation_id: id,
  state: "pass",
  observed_at: "2026-12-15T07:59:50Z",
  valid_until: "2026-12-15T08:00:03Z",
  evidence_id: "ev-0123456789abcdef",
  artifact_digest: "b".repeat(64),
};
const report = {
  plan_id: "plan",
  plan_digest: digest,
  evaluated_at: "2026-12-15T08:00:00Z",
  authorizes_execution: false,
  checks: [pass],
};
const read = (raw: unknown) =>
  checkedWorkerEvidence(
    raw,
    "plan",
    digest,
    new Set([id, "another-check"]),
    now,
  );

describe("worker measurements for this plan", () => {
  it("expires tracked evidence at the server deadline", () => {
    expect(read(report).expires).toBe(now + 3000);
    expect(
      read({
        ...report,
        checks: [
          {
            obligation_id: id,
            state: "unknown",
            reason: "no_plan_measurement",
          },
        ],
      }).report.checks[0].state,
    ).toBe("unknown");
  });

  it.each([
    { plan_digest: "c".repeat(64) },
    { plan_id: "another-plan" },
    { authorizes_execution: true },
    { evaluated_at: "2026-12-15T07:58:00Z" },
    { checks: [{ ...pass, valid_until: "2026-12-15T08:00:00Z" }] },
    { checks: [{ ...pass, evidence_id: "unregistered" }] },
    { checks: [{ ...pass, state: "unknown", reason: "no_plan_measurement" }] },
    { checks: [{ ...pass, obligation_id: "unregistered" }] },
    { checks: [pass, pass] },
  ])("rejects mismatched, expired or ambiguous measurements %o", (invalid) => {
    expect(() => read({ ...report, ...invalid })).toThrow();
  });
});
