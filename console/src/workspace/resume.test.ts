import { describe, expect, it } from "vitest";
import { matchingResume } from "./resume";

const identity = {
  tenant_id: "account",
  subject: "operator",
  roles: ["viewer"],
};
const plan = {
  application: "orders",
  planId: "return-1",
  tenantId: "account",
  subject: "operator",
};
const now = 900_000;

describe("read-only plan context after new sign-in", () => {
  it("uses only the same recent account and actor", () => {
    expect(matchingResume({ ...plan, beganAt: now }, identity, now)).toEqual(
      plan,
    );
    expect(
      matchingResume(
        { ...plan, beganAt: now },
        { ...identity, subject: "other" },
        now,
      ),
    ).toBeNull();
    expect(
      matchingResume(
        { ...plan, beganAt: now },
        { ...identity, tenant_id: "other" },
        now,
      ),
    ).toBeNull();
  });

  it("drops stale or invalid context and operation fields", () => {
    for (const state of [
      null,
      { ...plan, beganAt: now - 300_001 },
      { ...plan, beganAt: now + 1 },
      { ...plan, beganAt: now, planId: "../approvals" },
      { ...plan, beganAt: now, approvalId: "an-old-approval" },
      { ...plan, beganAt: now, application: "a".repeat(129) },
    ])
      expect(matchingResume(state, identity, now)).toBeNull();
  });
});
