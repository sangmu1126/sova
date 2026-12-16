import { expect, it } from "vitest";
import { currentReadinessReport, readiness } from "./readiness";

const now = Date.now();
const ids = [
  "migration",
  "governance",
  "destination",
  "ai_residency",
  "sandbox",
  "cost_observability",
];
function fixture() {
  const catalog = ids.map((id) => ({
    id,
    title: id,
    requirements: [
      { id: id + ":test", objective: "test contract", due_gate: 7 },
    ],
  }));
  return {
    status: "connected",
    catalog,
    observed_at: new Date(now).toISOString(),
    expires_at: new Date(now + 8000).toISOString(),
    report: {
      status: "assessment-only",
      program_digest: "a".repeat(64),
      execution_authorized: false,
      all_areas_verified: false,
      gate_accepted: false,
      gate: 7,
      carry_forward: [],
      areas: catalog.map((a) => ({
        ...a,
        fully_verified: false,
        requirements: a.requirements.map((r) => ({
          ...r,
          result: "unknown",
          evidence_id: null as string | null,
        })),
      })),
    },
  };
}
it("shows unavailable definitions without creating a verified report", () => {
  expect(
    readiness(
      { status: "unavailable", catalog: fixture().catalog, report: null },
      now,
    ).report,
  ).toBeNull();
});
it("accepts bound unknown obligations but never grants execution", () => {
  expect(readiness(fixture(), now).report?.execution_authorized).toBe(false);
});
it("accepts a bounded first upload failure only on a failed client verification", () => {
  const f = {
    ...fixture(),
    evidence_boundary: "registered_program_signed_observations",
  };
  const verifier = "resource-client-completion-budget-v1";
  const req = f.report.areas[0].requirements[0];
  Object.assign(f.catalog[0].requirements[0], { verifier });
  const proof = {
    artifact_digest: "b".repeat(64),
    verifier,
    observed_at: new Date(now - 1000).toISOString(),
    valid_until: new Date(now + 9000).toISOString(),
    first_upload_overage: {
      completed_requests: 3600,
      maximum_delay_ms: 286,
      budget_ms: 125,
    },
  };
  Object.assign(req, {
    result: "fail",
    evidence_id: "late-first-upload",
    proof,
  });
  const outcome = readiness(f, now).report;
  expect(outcome?.areas[0].requirements[0].proof?.first_upload_overage).toEqual(
    proof.first_upload_overage,
  );
  expect(outcome?.gate_accepted).toBe(false);
  const counted = { ...proof.first_upload_overage, late_requests: 9 };
  Object.assign(req, { proof: { ...proof, first_upload_overage: counted } });
  expect(
    readiness(f, now).report?.areas[0].requirements[0].proof
      ?.first_upload_overage,
  ).toEqual(counted);
  const fractional = { ...counted, maximum_delay_ms: 62.501, budget_ms: 62.5 };
  Object.assign(req, { proof: { ...proof, first_upload_overage: fractional } });
  expect(
    readiness(f, now).report?.areas[0].requirements[0].proof
      ?.first_upload_overage,
  ).toEqual(fractional);
  for (const invalid of [
    { ...proof.first_upload_overage, maximum_delay_ms: 125 },
    { ...proof.first_upload_overage, completed_requests: -1 },
    { ...proof.first_upload_overage, client_record: "private-data" },
    { ...counted, late_requests: 0 },
    { ...counted, late_requests: 3601 },
    { ...fractional, maximum_delay_ms: 62.500001 },
  ]) {
    Object.assign(req, { proof: { ...proof, first_upload_overage: invalid } });
    expect(() => readiness(f, now)).toThrow();
  }
  Object.assign(req, { result: "unknown", proof });
  expect(() => readiness(f, now)).toThrow();
});
it("uses current evidence only for the selected plan program and run", () => {
  const original = fixture();
  const f = {
    ...original,
    evidence_boundary: "registered_program_signed_observations",
    report: {
      ...original.report,
      gate: 8,
      run_verification: {
        run_id: "selected-run",
        status: "incomplete",
        reason: "evidence_missing",
        phase_receipts: null,
      },
    },
  };
  const bound = {
    programSha256: f.report.program_digest,
    runId: "selected-run",
  };
  expect(readiness(f, now, bound).report?.run_verification?.status).toBe(
    "incomplete",
  );
  const accepted = readiness(f, now, bound);
  const receipt = { wallTime: now, monotonicTime: 100 };
  expect(currentReadinessReport(accepted, receipt, receipt, bound)).toBe(
    accepted.report,
  );
  expect(
    currentReadinessReport(accepted, receipt, receipt, {
      ...bound,
      runId: "another-run",
    }),
  ).toBeNull();
  expect(() => readiness(f, now, { ...bound, runId: "another-run" })).toThrow();
  expect(() =>
    readiness(f, now, { ...bound, programSha256: "b".repeat(64) }),
  ).toThrow();
  expect(() =>
    readiness(
      { ...f, report: { ...f.report, run_verification: undefined } },
      now,
      bound,
    ),
  ).toThrow();
});
it("expires the display when the underlying short-lived evidence expires", () => {
  expect(() => readiness(fixture(), now + 9000)).toThrow();
});
it("a clock rollback or suspended monotonic clock cannot extend displayed evidence", () => {
  const accepted = readiness(fixture(), now);
  const received = { wallTime: now, monotonicTime: 100 };
  expect(
    currentReadinessReport(accepted, received, {
      wallTime: now + 7999,
      monotonicTime: 8099,
    }),
  ).toBe(accepted.report);
  expect(
    currentReadinessReport(accepted, received, {
      wallTime: now + 3000,
      monotonicTime: 8100,
    }),
  ).toBeNull();
  expect(
    currentReadinessReport(accepted, received, {
      wallTime: now + 8000,
      monotonicTime: 101,
    }),
  ).toBeNull();
  expect(
    currentReadinessReport(accepted, received, {
      wallTime: now - 1,
      monotonicTime: 101,
    }),
  ).toBeNull();
});
it("rejects missing areas and omitted report obligations", () => {
  const f = fixture();
  f.catalog.pop();
  expect(() => readiness(f, now)).toThrow();
  const omitted = fixture();
  omitted.report.areas[0].requirements = [];
  expect(() => readiness(omitted, now)).toThrow();
});
it("does not accept a pass without an evidence reference", () => {
  const f = fixture();
  f.report.areas[0].requirements[0].result = "pass";
  expect(() => readiness(f, now)).toThrow();
});
it("requires a current artifact digest from the registered verifier for native passes", () => {
  const f = {
    ...fixture(),
    evidence_boundary: "registered_program_signed_observations",
  };
  const req = f.report.areas[0].requirements[0];
  f.report.areas[0].fully_verified = true;
  Object.assign(f.catalog[0].requirements[0], { verifier: "http-readback-v1" });
  Object.assign(req, { result: "pass", evidence_id: "observation" });
  expect(() => readiness(f, now)).toThrow();
  const proof = {
    artifact_digest: "b".repeat(64),
    verifier: "http-readback-v1",
    observed_at: new Date(now - 1000).toISOString(),
    valid_until: new Date(now + 9000).toISOString(),
  };
  Object.assign(req, { proof });
  expect(() => readiness(f, now)).not.toThrow();
  Object.assign(req, { proof: { ...proof, verifier: "unknown-verifier" } });
  expect(() => readiness(f, now)).toThrow();
  Object.assign(req, {
    proof: { ...proof, valid_until: new Date(now + 5000).toISOString() },
  });
  expect(() => readiness(f, now)).toThrow();
});
it("admits Harbor running image evidence only for the current sandbox obligation", () => {
  const f = {
    ...fixture(),
    evidence_boundary: "registered_program_signed_observations",
  };
  const bound = {
    id: "sandbox:same-artifact",
    verifier: "sandbox-artifact-readback-v1",
  };
  const runtime = {
    registration_sha256: "c".repeat(64),
    image_sha256: "d".repeat(64),
  };
  const proof = {
    artifact_digest: "b".repeat(64),
    verifier: bound.verifier,
    observed_at: new Date(now - 1000).toISOString(),
    valid_until: new Date(now + 9000).toISOString(),
    harbor_runtime_evidence: runtime,
  };
  const req = f.report.areas[4].requirements[0];
  f.report.areas[4].fully_verified = true;
  Object.assign(f.catalog[4].requirements[0], bound);
  Object.assign(req, bound, {
    result: "pass",
    evidence_id: "runtime-observation",
    proof,
  });
  expect(
    readiness(f, now).report?.areas[4].requirements[0].proof
      ?.harbor_runtime_evidence,
  ).toEqual(runtime);
  Object.assign(req, {
    proof: {
      ...proof,
      harbor_runtime_evidence: { ...runtime, image_sha256: "bad" },
    },
  });
  expect(() => readiness(f, now)).toThrow();
  Object.assign(f.catalog[4].requirements[0], { id: "sandbox:another" });
  Object.assign(req, { id: "sandbox:another", proof });
  expect(() => readiness(f, now)).toThrow();
});
it("admits a dated estimate summary only on the priced comparison requirement", () => {
  const f = {
    ...fixture(),
    evidence_boundary: "registered_program_signed_observations",
  };
  const priceRequirement = {
    id: "cost_observability:priced-comparison",
    verifier: "priced-comparison-v1",
  };
  const estimate = {
    record_sha256: "b".repeat(64),
    currency: "KRW",
    period_hours: "10",
    horizon_hours: "24",
  };
  const proof = {
    artifact_digest: "c".repeat(64),
    verifier: priceRequirement.verifier,
    observed_at: new Date(now - 1000).toISOString(),
    valid_until: new Date(now + 9000).toISOString(),
    priced_comparison: estimate,
  };
  const req = f.report.areas[5].requirements[0];
  f.report.areas[5].fully_verified = true;
  Object.assign(f.catalog[5].requirements[0], priceRequirement);
  Object.assign(req, priceRequirement, {
    result: "pass",
    evidence_id: "cost-quotation",
    proof,
  });
  expect(
    readiness(f, now).report?.areas[5].requirements[0].proof?.priced_comparison,
  ).toEqual(estimate);
  Object.assign(req, {
    proof: { ...proof, priced_comparison: { ...estimate, horizon_hours: "0" } },
  });
  expect(() => readiness(f, now)).toThrow();
  Object.assign(f.catalog[5].requirements[0], {
    id: "cost_observability:other",
  });
  Object.assign(req, { id: "cost_observability:other", proof });
  expect(() => readiness(f, now)).toThrow();
});
it("keeps destination audit continuity distinct from provider log coverage", () => {
  const f = {
    ...fixture(),
    evidence_boundary: "registered_program_signed_observations",
  };
  const bound = {
    id: "destination:audit-continuity",
    verifier: "destination-audit-continuity-v1",
  };
  const continuity = {
    matched_records: 2,
    new_records: 1,
    provider_coverage: "UNKNOWN",
  };
  const proof = {
    artifact_digest: "b".repeat(64),
    verifier: bound.verifier,
    observed_at: new Date(now - 1000).toISOString(),
    valid_until: new Date(now + 9000).toISOString(),
    audit_continuity: continuity,
  };
  const req = f.report.areas[2].requirements[0];
  f.report.areas[2].fully_verified = true;
  Object.assign(f.catalog[2].requirements[0], bound);
  Object.assign(req, bound, {
    result: "pass",
    evidence_id: "audit-snapshot",
    proof,
  });
  expect(
    readiness(f, now).report?.areas[2].requirements[0].proof?.audit_continuity,
  ).toEqual(continuity);
  Object.assign(req, {
    proof: {
      ...proof,
      audit_continuity: { ...continuity, provider_coverage: "PASS" },
    },
  });
  expect(() => readiness(f, now)).toThrow();
  Object.assign(req, {
    proof: {
      ...proof,
      audit_continuity: { ...continuity, matched_records: 0 },
    },
  });
  expect(() => readiness(f, now)).toThrow();
});
it("rejects a changed gate or execution authority claim", () => {
  const f = fixture();
  f.report.areas[0].requirements[0].due_gate = 8;
  expect(() => readiness(f, now)).toThrow();
  expect(() =>
    readiness(
      {
        ...fixture(),
        report: { ...fixture().report, execution_authorized: true },
      },
      now,
    ),
  ).toThrow();
});
it("rejects an all-verified claim with missing evidence in an area", () => {
  const f = fixture();
  f.report.all_areas_verified = true;
  expect(() => readiness(f, now)).toThrow();
  f.report.all_areas_verified = false;
  f.report.areas[0].fully_verified = true;
  expect(() => readiness(f, now)).toThrow();
});

it("checks the due decision and keeps every later obligation for re-evaluation", () => {
  const f = fixture();
  f.report.gate_accepted = true;
  expect(() => readiness(f, now)).toThrow();
  f.report.gate = 6;
  expect(() => readiness(f, now)).toThrow();
  Object.assign(f.report, { carry_forward: ids.map((id) => id + ":test") });
  expect(readiness(f, now).report?.gate_accepted).toBe(true);
});

it("does not accept a native claim that an exemption already passed", () => {
  const f = {
    ...fixture(),
    evidence_boundary: "registered_program_signed_observations",
  };
  const row = f.report.areas[0];
  row.fully_verified = true;
  Object.assign(row.requirements[0], {
    result: "not_applicable",
    evidence_id: "named",
  });
  expect(() => readiness(f, now)).toThrow();
});

it("accepts a concentrated registered catalog and enforces the total bound", () => {
  const f = fixture();
  const checks = Array.from({ length: 251 }, (_, index) => ({
    id: "migration:test" + index,
    objective: "test contract",
    due_gate: 7,
  }));
  f.catalog[0].requirements = checks;
  f.report.areas[0].requirements = checks.map((req) => ({
    ...req,
    result: "unknown",
    evidence_id: null,
  }));
  expect(readiness(f, now).catalog[0].requirements).toHaveLength(251);
  f.catalog[0].requirements.push({
    id: "migration:overflow",
    objective: "over capacity",
    due_gate: 7,
  });
  expect(() => readiness(f, now)).toThrow();
});

it("shows only current measured client completions within the registered budgets", () => {
  const f = {
    ...fixture(),
    evidence_boundary: "registered_program_signed_observations",
  };
  const verifier = "resource-client-completion-budget-v1";
  const req = f.report.areas[0].requirements[0];
  f.report.areas[0].fully_verified = true;
  Object.assign(f.catalog[0].requirements[0], { verifier });
  const proof = {
    artifact_digest: "b".repeat(64),
    verifier,
    observed_at: new Date(now - 1000).toISOString(),
    valid_until: new Date(now + 9000).toISOString(),
  };
  Object.assign(req, { result: "pass", evidence_id: "client-receipts", proof });
  expect(() => readiness(f, now)).toThrow();
  const client_completion = {
    requests: 120,
    maximum_completion_ms: 8900,
    completion_budget_ms: 15000,
    write_admission_pause_ms: 3100,
    write_pause_budget_ms: 5000,
  };
  Object.assign(req, { proof: { ...proof, client_completion } });
  expect(() => readiness(f, now)).not.toThrow();
  const fenced_intake = {
    confirmed: 8,
    fenced_at: new Date(now - 3000).toISOString(),
    observed_at: new Date(now - 2000).toISOString(),
  };
  Object.assign(req, {
    proof: {
      ...proof,
      client_completion: { ...client_completion, fenced_intake },
    },
  });
  expect(() => readiness(f, now)).not.toThrow();
  Object.assign(req, {
    proof: {
      ...proof,
      client_completion: {
        ...client_completion,
        fenced_intake,
        workload_profile_sha256: "a".repeat(64),
        first_upload: { maximum_delay_ms: 250, budget_ms: 250 },
      },
    },
  });
  expect(() => readiness(f, now)).not.toThrow();
  Object.assign(req, {
    proof: {
      ...proof,
      client_completion: {
        ...client_completion,
        workload_profile_sha256: "a".repeat(64),
        first_upload: { maximum_delay_ms: 62.5, budget_ms: 62.5 },
      },
    },
  });
  expect(() => readiness(f, now)).not.toThrow();
  Object.assign(req, {
    proof: {
      ...proof,
      client_completion: {
        ...client_completion,
        workload_profile_sha256: "a".repeat(64),
        first_upload: { maximum_delay_ms: 62.501, budget_ms: 62.5 },
      },
    },
  });
  expect(() => readiness(f, now)).toThrow();
  Object.assign(req, {
    proof: {
      ...proof,
      client_completion: {
        ...client_completion,
        workload_profile_sha256: "unregistered-profile",
      },
    },
  });
  expect(() => readiness(f, now)).toThrow();
  Object.assign(req, {
    proof: {
      ...proof,
      client_completion: {
        ...client_completion,
        fenced_intake: { ...fenced_intake, confirmed: 121 },
      },
    },
  });
  expect(() => readiness(f, now)).toThrow();
  Object.assign(req, {
    proof: {
      ...proof,
      client_completion: {
        ...client_completion,
        write_admission_pause_ms: 5001,
      },
    },
  });
  expect(() => readiness(f, now)).toThrow();
});

it("accepts a same-run result only with all evidence and both phase receipts", () => {
  const f = {
    ...fixture(),
    evidence_boundary: "registered_program_signed_observations",
  };
  const run = {
    run_id: "run-one",
    status: "verified",
    reason: null,
    phase_receipts: { cutover: "c".repeat(64), postcheck: "d".repeat(64) },
  };
  f.report.gate = 8;
  Object.assign(f.report, { run_verification: run });
  expect(() => readiness(f, now)).toThrow();
  Object.assign(f.report, {
    run_verification: {
      ...run,
      status: "incomplete",
      reason: "evidence_missing",
      phase_receipts: null,
    },
  });
  expect(readiness(f, now).report?.run_verification?.status).toBe("incomplete");
  for (const reason of [
    "active_security_hold",
    "evidence_predates_hold_release",
  ]) {
    Object.assign(f.report, {
      run_verification: {
        ...run,
        status: "incomplete",
        reason,
        phase_receipts: null,
      },
    });
    expect(readiness(f, now).report?.run_verification?.reason).toBe(reason);
  }

  for (const [index, area] of f.report.areas.entries()) {
    const req = area.requirements[0];
    const verifier =
      index === 0 ? "resource-client-completion-budget-v1" : "control-verifier";
    area.fully_verified = true;
    Object.assign(f.catalog[index].requirements[0], { verifier });
    Object.assign(req, {
      result: "pass",
      evidence_id: "record-" + index,
      proof: {
        artifact_digest: "b".repeat(64),
        verifier,
        observed_at: new Date(now - 1000).toISOString(),
        valid_until: new Date(now + 9000).toISOString(),
        ...(index === 0
          ? {
              client_completion: {
                requests: 120,
                maximum_completion_ms: 200,
                completion_budget_ms: 300,
                write_admission_pause_ms: 20,
                write_pause_budget_ms: 30,
              },
            }
          : {}),
      },
    });
  }
  Object.assign(f.report, {
    all_areas_verified: true,
    gate_accepted: true,
    run_verification: run,
  });
  expect(() => readiness(f, now)).toThrow();
  f.catalog[0].requirements[0].due_gate =
    f.report.areas[0].requirements[0].due_gate = 8;
  expect(readiness(f, now).report?.run_verification).toEqual(run);
  const changedEnvironment = {
    ...run,
    status: "incomplete",
    reason: "environment_profiles_changed",
    phase_receipts: null,
  };
  Object.assign(f.report, { run_verification: changedEnvironment });
  expect(readiness(f, now).report?.run_verification).toEqual(
    changedEnvironment,
  );
  Object.assign(f.report, { run_verification: run });
  const fixtureBoundary = { ...f, evidence_boundary: "preview" };
  expect(() => readiness(fixtureBoundary, now)).toThrow();
  run.phase_receipts.postcheck = "not-a-receipt";
  expect(() => readiness(f, now)).toThrow();
});

it("shows comparable service level windows only on the matching obligation", () => {
  const f = {
    ...fixture(),
    evidence_boundary: "registered_program_signed_observations",
  };
  const area = f.report.areas[5];
  const requirement = f.catalog[5].requirements[0];
  const expected = {
    ...requirement,
    id: "cost_observability:post-change-slo",
    verifier: "post-change-slo-v1",
  };
  f.catalog[5].requirements[0] = expected;
  const before = {
    environment_id: "cloud",
    started_at: new Date(now - 65_000).toISOString(),
    ended_at: new Date(now - 35_000).toISOString(),
    requests: 100,
    errors: 2,
    within_latency: 95,
    report_sha256: "a".repeat(64),
  };
  const level = {
    method: "request_slo_windows_v2",
    probe_sha256: "b".repeat(64),
    latency_ms: 250,
    before,
    after: {
      ...before,
      environment_id: "onprem",
      started_at: new Date(now - 31_000).toISOString(),
      ended_at: new Date(now - 1000).toISOString(),
      report_sha256: "c".repeat(64),
    },
  };
  const proof = {
    artifact_digest: "c".repeat(64),
    verifier: "post-change-slo-v1",
    observed_at: new Date(now).toISOString(),
    valid_until: new Date(now + 9000).toISOString(),
    service_level: level,
  };
  area.fully_verified = true;
  const actual = {
    ...expected,
    result: "pass",
    evidence_id: "slo-proof",
    proof,
  };
  area.requirements[0] = actual;
  expect(
    readiness(f, now).report?.areas[5].requirements[0].proof?.service_level
      ?.after.requests,
  ).toBe(100);
  const parallel = {
    ...level,
    maximum_concurrency: 3,
    before: { ...level.before, peak_in_flight: 2 },
    after: { ...level.after, peak_in_flight: 3 },
  };
  actual.proof = { ...proof, service_level: parallel };
  expect(
    readiness(f, now).report?.areas[5].requirements[0].proof?.service_level
      ?.after.peak_in_flight,
  ).toBe(3);
  const oversubscribed = { ...parallel, maximum_concurrency: 2 };
  actual.proof = { ...proof, service_level: oversubscribed };
  expect(() => readiness(f, now)).toThrow();
  actual.proof = {
    ...proof,
    service_level: { ...level, after: { ...level.after, errors: 6 } },
  };
  expect(() => readiness(f, now)).toThrow();
  actual.proof = {
    ...proof,
    service_level: {
      ...level,
      after: { ...level.after, report_sha256: before.report_sha256 },
    },
  };
  expect(() => readiness(f, now)).toThrow();
});

it("shows retained restore proof only within the registered recovery limits", () => {
  const f = {
    ...fixture(),
    evidence_boundary: "registered_program_signed_observations",
  };
  const expected = {
    ...f.catalog[2].requirements[0],
    id: "destination:restore",
    verifier: "destination-restore-v1",
  };
  f.catalog[2].requirements[0] = expected;
  const area = f.report.areas[2];
  area.fully_verified = true;
  const observed = {
    recovered_rows: 7,
    excluded_later_rows: 1,
    recovery_ms: 3000,
    maximum_recovery_ms: 4000,
    recovery_point_gap_ms: 900,
    maximum_recovery_point_gap_ms: 1000,
    retain_until: new Date(now + 60_000).toISOString(),
  };
  const proof = {
    artifact_digest: "c".repeat(64),
    verifier: expected.verifier,
    observed_at: new Date(now).toISOString(),
    valid_until: new Date(now + 9000).toISOString(),
    retained_restore: observed,
  };
  const result = {
    ...expected,
    result: "pass",
    evidence_id: "retained-proof",
    proof,
  };
  area.requirements[0] = result;
  expect(
    readiness(f, now).report?.areas[2].requirements[0].proof?.retained_restore
      ?.recovered_rows,
  ).toBe(7);
  for (const invalid of [
    { recovery_ms: 4001 },
    { recovery_point_gap_ms: 1001 },
    { retain_until: new Date(now + 8000).toISOString() },
  ]) {
    result.proof = { ...proof, retained_restore: { ...observed, ...invalid } };
    expect(() => readiness(f, now)).toThrow();
  }
});

it("shows Azure Blob parity only for a bounded destination proof", () => {
  const f = {
    ...fixture(),
    evidence_boundary: "registered_program_signed_observations",
  };
  const expected = {
    ...f.catalog[2].requirements[0],
    id: "destination:azure-blob-parity",
    verifier: "destination-azure-blob-parity-v1",
  };
  f.catalog[2].requirements[0] = expected;
  const area = f.report.areas[2];
  area.fully_verified = true;
  const proof = {
    artifact_digest: "c".repeat(64),
    verifier: expected.verifier,
    observed_at: new Date(now).toISOString(),
    valid_until: new Date(now + 9000).toISOString(),
    azure_blob_parity: { objects_verified: 1, bytes_verified: 34 },
  };
  const result = {
    ...expected,
    result: "pass",
    evidence_id: "azure-proof",
    proof,
  };
  area.requirements[0] = result;
  expect(
    readiness(f, now).report?.areas[2].requirements[0].proof?.azure_blob_parity,
  ).toEqual(proof.azure_blob_parity);
  result.proof = {
    ...proof,
    azure_blob_parity: { objects_verified: 0, bytes_verified: 34 },
  };
  expect(() => readiness(f, now)).toThrow();
});

it("only accepts the expected version count as verified Key Vault evidence", () => {
  const f = {
    ...fixture(),
    evidence_boundary: "registered_program_signed_observations",
  };
  const requirement = {
    ...f.catalog[2].requirements[0],
    id: "destination:azure-vault-parity",
    verifier: "destination-azure-vault-parity-v1",
  };
  f.catalog[2].requirements[0] = requirement;
  const proof = {
    artifact_digest: "c".repeat(64),
    verifier: requirement.verifier,
    observed_at: new Date(now).toISOString(),
    valid_until: new Date(now + 9000).toISOString(),
    azure_vault_parity: { verified_secret_versions: 1 },
  };
  const actual = {
    ...requirement,
    result: "pass",
    evidence_id: "vault-proof",
    proof,
  };
  f.report.areas[2].fully_verified = true;
  f.report.areas[2].requirements[0] = actual;
  expect(
    readiness(f, now).report?.areas[2].requirements[0].proof?.azure_vault_parity
      ?.verified_secret_versions,
  ).toBe(1);
  for (const invalid of [
    { verified_secret_versions: 0 },
    { verified_secret_versions: 1, secret: "unexpected" },
  ]) {
    actual.proof = { ...proof, azure_vault_parity: invalid };
    expect(() => readiness(f, now)).toThrow();
  }
});

it("keeps model quality counts in the registered evaluation channel", () => {
  const f = {
    ...fixture(),
    evidence_boundary: "registered_program_signed_observations",
  };
  const expected = {
    ...f.catalog[3].requirements[0],
    id: "ai_residency:approved-model-quality",
    verifier: "ai-model-quality-v1",
  };
  f.catalog[3].requirements[0] = expected;
  const proof = {
    artifact_digest: "c".repeat(64),
    verifier: expected.verifier,
    observed_at: new Date(now).toISOString(),
    valid_until: new Date(now + 9000).toISOString(),
    ai_quality_evidence: { cases: 6, correct: 5, longest_case_ms: 420 },
  };
  const actual = { ...expected, evidence_id: "quality", result: "pass", proof };
  f.report.areas[3].fully_verified = true;
  f.report.areas[3].requirements[0] = actual;
  expect(
    readiness(f, now).report?.areas[3].requirements[0].proof
      ?.ai_quality_evidence,
  ).toEqual(proof.ai_quality_evidence);
  const multilingual = { cases: 54, correct: 47, longest_case_ms: 941 };
  actual.proof = { ...proof, ai_quality_evidence: multilingual };
  expect(
    readiness(f, now).report?.areas[3].requirements[0].proof
      ?.ai_quality_evidence,
  ).toEqual(multilingual);
  for (const bad of [
    { ...proof.ai_quality_evidence, correct: 7 },
    { ...proof.ai_quality_evidence, correct: 0 },
    { ...proof.ai_quality_evidence, longest_case_ms: 0 },
    { ...multilingual, cases: 65 },
    { ...proof.ai_quality_evidence, output: "private" },
  ]) {
    actual.proof = { ...proof, ai_quality_evidence: bad };
    expect(() => readiness(f, now)).toThrow();
  }
  const failedQuality = { ...proof.ai_quality_evidence, correct: 0 };
  f.report.areas[3].fully_verified = false;
  actual.result = "fail";
  actual.proof = { ...proof, ai_quality_evidence: failedQuality };
  expect(
    readiness(f, now).report?.areas[3].requirements[0].proof
      ?.ai_quality_evidence,
  ).toEqual(failedQuality);
  actual.result = "unknown";
  expect(() => readiness(f, now)).toThrow();
});

it("requires two distinct environments in a passing telemetry window", () => {
  const f = {
    ...fixture(),
    evidence_boundary: "registered_program_signed_observations",
  };
  const expected = {
    ...f.catalog[5].requirements[0],
    id: "cost_observability:current-window",
    verifier: "telemetry-window-freshness-v1",
  };
  f.catalog[5].requirements[0] = expected;
  const area = f.report.areas[5];
  area.fully_verified = true;
  const window = {
    started_at: new Date(now - 4000).toISOString(),
    ended_at: new Date(now - 1000).toISOString(),
    minimum_successes: 2,
    environments: [
      { environment_id: "원본 AWS", sampled_successes: 4 },
      { environment_id: "목적지 VM", sampled_successes: 3 },
    ],
  };
  const proof = {
    artifact_digest: "c".repeat(64),
    verifier: expected.verifier,
    observed_at: new Date(now).toISOString(),
    valid_until: new Date(now + 9000).toISOString(),
    telemetry_window: window as typeof window | undefined,
  };
  const result = {
    ...expected,
    result: "pass",
    evidence_id: "window-proof",
    proof,
  };
  area.requirements[0] = result;
  expect(
    readiness(f, now).report?.areas[5].requirements[0].proof?.telemetry_window
      ?.environments,
  ).toEqual(window.environments);
  const withGaps = {
    ...window,
    maximum_sample_gap_ms: 1100,
    environments: window.environments.map((row) => ({
      ...row,
      counter_gap_ms: 1000,
      alert_gap_ms: 1050,
    })),
  };
  result.proof = { ...proof, telemetry_window: withGaps };
  expect(
    readiness(f, now).report?.areas[5].requirements[0].proof?.telemetry_window,
  ).toEqual(withGaps);
  const successOnly = { ...withGaps, require_success_only: true };
  result.proof = { ...proof, telemetry_window: successOnly };
  expect(
    readiness(f, now).report?.areas[5].requirements[0].proof?.telemetry_window,
  ).toEqual(successOnly);
  for (const invalid of [
    undefined,
    {
      ...window,
      environments: [window.environments[0], window.environments[0]],
    },
    { ...window, minimum_successes: 5 },
    { ...window, ended_at: new Date(now + 1000).toISOString() },
    { ...window, maximum_sample_gap_ms: 1100 },
    { ...withGaps, maximum_sample_gap_ms: undefined },
    { ...withGaps, maximum_sample_gap_ms: 1025 },
    { ...withGaps, maximum_sample_gap_ms: 3001 },
    { ...withGaps, require_success_only: "true" },
  ]) {
    result.proof = { ...proof, telemetry_window: invalid };
    expect(() => readiness(f, now)).toThrow();
  }
});
