import { describe, expect, it } from "vitest";
import { checkHarborEvidence } from "./HarborEvidence";

const candidate = "c".repeat(64);
const registered = {
  application_id: "orders",
  candidate_id: candidate,
  registration_sha256: "a".repeat(64),
  environment_id: "onprem",
  resource_id: "orders-api",
  image_digest: "b".repeat(64),
  execution_authorized: false,
};
const results = ["input-binding", "egress-denial", "independent-verifier"].map(
  (kind) => ({
    id: `sandbox-artifact:job:${kind}`,
    result: "pass",
  }),
);
const passing = {
  ...registered,
  state: "evidence_satisfied",
  valid_until: "2026-12-15T06:00:00Z",
  results,
};

describe("current Harbor evidence", () => {
  it("shows all three checks without giving execution authority", () => {
    expect(
      checkHarborEvidence(passing, "orders", candidate).results,
    ).toHaveLength(3);
    expect(
      checkHarborEvidence({ ...registered, state: "held" }, "orders", candidate)
        .state,
    ).toBe("held");
  });
  it("keeps the selected platform manifest distinct from the OCI index", () => {
    const indexed = {
      ...passing,
      image_architecture: "arm64",
      image_index_digest: "d".repeat(64),
    };
    expect(
      checkHarborEvidence(indexed, "orders", candidate).image_architecture,
    ).toBe("arm64");
    expect(() =>
      checkHarborEvidence(
        {
          ...indexed,
          image_index_digest: indexed.image_digest,
        },
        "orders",
        candidate,
      ),
    ).toThrow();
  });

  it.each([
    { application_id: "another-app" },
    { candidate_id: "d".repeat(64) },
    { execution_authorized: true },
    { results: [results[0], results[0], results[2]] },
    { results: [results[0], results[1], { ...results[2], result: "unknown" }] },
    { state: "withdrawn" },
    { image_architecture: "arm64" },
    { image_architecture: "386", image_index_digest: "d".repeat(64) },
  ])("refuses contradictory evidence %j", (change) => {
    expect(() =>
      checkHarborEvidence({ ...passing, ...change }, "orders", candidate),
    ).toThrow();
  });
});
