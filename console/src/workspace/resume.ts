import type { Identity } from "./auth";

export type ResumePlan = {
  application: string;
  planId: string;
  subject: string;
  tenantId: string;
};

const identifier = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/;

export function matchingResume(
  value: unknown,
  identity: Identity,
  now: number,
): ResumePlan | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const { application, planId, subject, tenantId, beganAt } = value as Record<
    string,
    unknown
  >;
  if (
    Object.keys(value).length !== 5 ||
    typeof subject !== "string" ||
    typeof tenantId !== "string" ||
    subject !== identity.subject ||
    tenantId !== identity.tenant_id ||
    typeof application !== "string" ||
    !identifier.test(application) ||
    typeof planId !== "string" ||
    !identifier.test(planId) ||
    typeof beganAt !== "number" ||
    !Number.isSafeInteger(beganAt) ||
    !Number.isSafeInteger(now) ||
    beganAt > now ||
    now - beganAt > 300_000
  )
    return null;
  return { application, planId, subject, tenantId };
}
