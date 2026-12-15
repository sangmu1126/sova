import { describe, expect, it } from "vitest";
import { checkPlacement, independentPlacement } from "./PlanPlacement";

const observed = "2026-12-15T06:25:00Z";
const now = Date.parse(observed);
const binding = {
  plan: "plan-a",
  digest: "a".repeat(64),
  compiled: "b".repeat(64),
};
const scope = {
  environment_id: "target",
  resource_id: `placement-${binding.compiled}`,
};
const verifier = "independent-placement-v1";
const obligations = ["audit", "backups", "business_data"].map((category) => ({
  id: `residency.${category}`,
  scope,
  verifier,
}));
const expected = { ...binding, obligations: independentPlacement(obligations) };
const frame = () => ({
  plan_id: binding.plan,
  plan_digest: binding.digest,
  compiled_digest: binding.compiled,
  authorizes_execution: false,
  evaluated_at: observed,
  usable_until: "2026-12-15T06:25:15Z",
  requirements: obligations.map(({ id }) => ({
    obligation_id: id,
    category: id.split(".")[1],
    verifier,
    ...scope,
    allowed_zones: ["approved-zone-a"],
    observation_result: "unknown",
    evidence_id: null,
    valid_until: null,
    artifact_sha256: null,
  })),
});

describe("frozen plan data placement", () => {
  it("keeps missing inventories visible and leaves execution authorization false", () => {
    const result = checkPlacement(frame(), expected, now);
    expect(result.requirements.map((row) => row.observation_result)).toEqual([
      "unknown",
      "unknown",
      "unknown",
    ]);
    expect(result.authorizes_execution).toBe(false);
  });

  it("requires a current independent receipt to display a positive observation", () => {
    const data = frame();
    const receipt = {
      ...data.requirements[0],
      observation_result: "pass",
      evidence_id: "ev-audit",
      artifact_sha256: "c".repeat(64),
      valid_until: "2026-12-15T06:25:16Z",
    };
    const payload = {
      ...data,
      requirements: [receipt, ...data.requirements.slice(1)],
    };
    expect(
      checkPlacement(payload, expected, now).requirements[0].observation_result,
    ).toBe("pass");
    expect(() => checkPlacement(payload, expected, now + 15_000)).toThrow();
    expect(() =>
      checkPlacement(
        {
          ...payload,
          requirements: [
            { ...receipt, valid_until: "2026-12-15T06:25:10Z" },
            ...data.requirements.slice(1),
          ],
        },
        expected,
        now,
      ),
    ).toThrow();
  });

  it("refuses other plans, missing rows and duplicated rows", () => {
    const data = frame();
    expect(() =>
      checkPlacement(
        { ...data, compiled_digest: "e".repeat(64) },
        expected,
        now,
      ),
    ).toThrow();
    expect(() =>
      checkPlacement(
        { ...data, requirements: data.requirements.slice(1) },
        expected,
        now,
      ),
    ).toThrow();
    expect(() =>
      checkPlacement(
        {
          ...data,
          requirements: [
            data.requirements[0],
            data.requirements[0],
            data.requirements[1],
          ],
        },
        expected,
        now,
      ),
    ).toThrow();
    expect(
      independentPlacement(
        obligations.map((row) => ({ ...row, verifier: "worker" })),
      ),
    ).toEqual([]);
  });
});
