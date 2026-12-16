import { readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

let input = "";
for await (const part of process.stdin) input += part;
const config = JSON.parse(input);
input = "";
const driver = join(config.tools, "node_modules/playwright-core");
if (JSON.parse(await readFile(join(driver, "package.json"))).version !== "1.56.1")
  throw new Error("Pinned Playwright driver required");
const { chromium } = await import(pathToFileURL(join(driver, "index.mjs")));
const browser = await chromium.launch({ executablePath: config.executable, headless: true,
  args: ["--disable-background-networking"] });
let phase = "login", pkce = false, browserErrors = 0;
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, locale: "ko-KR" });
  await context.route("**/*", (route) => [config.origin, config.identityOrigin].includes(new URL(route.request().url()).origin)
    ? route.continue() : route.abort());
  const page = await context.newPage();
  page.on("pageerror", () => browserErrors++);
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.origin === config.identityOrigin && url.pathname.endsWith("/auth"))
      pkce ||= url.searchParams.get("code_challenge_method") === "S256" && !!url.searchParams.get("code_challenge");
  });
  await page.goto(config.origin + "/workspace/");
  await page.getByRole("button", { name: "로그인", exact: true }).click();
  await page.locator("#username").fill(config.user.username);
  await page.locator("#password").fill(config.user.password);
  await page.locator("#kc-login").click();

  phase = "selected-plan";
  await page.getByLabel("앱", { exact: true }).selectOption(config.application);
  const reading = page.waitForResponse((response) => new URL(response.url()).pathname.endsWith(`/plans/${config.plan}`));
  await page.getByLabel("계획", { exact: true }).selectOption(config.plan);
  const response = await reading;
  const plan = await response.json();
  const receipt = plan.recorded_gate_checks?.[0];
  if (!pkce || response.status() !== 200 || plan.plan_id !== config.plan || plan.authorizes_execution !== false ||
      receipt?.receipt_sha256 !== config.receipt || receipt.phase !== "before_activation" ||
      plan.recorded_gate_checks.length !== 1)
    throw new Error("Bound receipt is missing from the authenticated plan");

  phase = "gate-history";
  await page.getByRole("button", { name: "이전 계획", exact: true }).click();
  const disclosure = page.getByText("이전에 사용한 검증 근거", { exact: true });
  await disclosure.click();
  const detail = page.locator("details").filter({ has: disclosure });
  await detail.getByText("목적지 활성화 전", { exact: true }).waitFor();
  await detail.getByText(config.receipt, { exact: true }).waitFor();
  await detail.screenshot({ path: join(config.directory, "recorded-gate.png") });
  phase = "bound-current-evidence";
  const current = page.waitForResponse((candidate) => new URL(candidate.url()).pathname.endsWith("/migration-readiness"));
  await page.getByText("현재 계획의 검증 근거", { exact: true }).click();
  const decision = await current;
  const observation = await decision.json();
  if (decision.status() !== 200 || observation.report?.program_digest !== config.program ||
      observation.report?.run_verification?.run_id !== config.run || observation.report.execution_authorized !== false)
    throw new Error("Current evidence is not bound to the selected plan");
  const program = page.getByRole("region", { name: "여섯 영역 검증 의무" });
  await program.getByLabel("동일 실행 검증").getByText(config.run, { exact: true }).waitFor();

  await page.setViewportSize({ width: 390, height: 820 });
  const wraps = await detail.evaluate((region) => region.scrollWidth <= region.clientWidth + 1);
  if (!wraps) throw new Error("The gate history extends beyond its mobile container");

  phase = "current-evidence-clock-expiry";
  let continueRefresh;
  const holdRefresh = new Promise((resolve) => { continueRefresh = resolve; });
  await page.route("**/migration-readiness", async (route) => {
    await holdRefresh;
    await route.continue();
  });
  try {
    await page.evaluate(() => {
      const wallTime = Date.now();
      const monotonicTime = performance.now.bind(performance);
      Date.now = () => wallTime;
      Object.defineProperty(performance, "now", { configurable: true, value: () => monotonicTime() + 20000 });
    });
    await program.getByText(/현재 근거 미확인/).waitFor({ timeout: 2500 });
    if (await program.getByLabel("동일 실행 검증").count())
      throw new Error("Expired current evidence is still visible");
    if (!(await detail.getByText(config.receipt, { exact: true }).isVisible()))
      throw new Error("Recorded gate receipt should remain available");
  } finally {
    continueRefresh();
  }

  phase = "authenticated-current-operational-samples";
  const operational = page.waitForResponse((candidate) => new URL(candidate.url()).pathname.endsWith("/operational-observations"));
  await page.getByRole("button", { name: "실측·비용", exact: true }).click();
  const metricsResponse = await operational;
  const metrics = await metricsResponse.json();
  const live = metrics.prometheus_samples;
  if (metricsResponse.status() !== 200 || metrics.authorizes_execution !== false ||
      !Number.isFinite(Date.parse(metrics.read_at)) || live?.source !== "prometheus_sampled_http" ||
      live.workloads.length !== 2 ||
      !live.workloads.every((workload) => workload.status === "observed" &&
        workload.counts.some((count) => count.http_status === 200 && count.sampled_count > 0)))
    throw new Error("Registered real Prometheus observations are missing");
  const panel = page.getByRole("region", { name: "워크로드 HTTP 표본 지표" });
  await panel.getByText(/200 · \d+건/).first().waitFor();
  phase = "operational-sample-expiry";
  await page.route("**/operational-observations", (route) => route.abort());
  await page.evaluate(() => {
    const monotonicTime = performance.now.bind(performance);
    Object.defineProperty(performance, "now", { value: () => monotonicTime() + 25000 });
  });
  await panel.getByText("유효 기간 만료", { exact: true }).first().waitFor({ timeout: 2500 });
  if (await panel.getByText(/200 · \d+건/).count())
    throw new Error("Expired operational samples remain visible");
  if (browserErrors) throw new Error("Browser error while rendering gate history");
  console.log(JSON.stringify({ pkce, detail_status: response.status(), phase: receipt.phase,
    evidence_count: receipt.evidence_count, receipt_visible: true, bound_current_plan: true,
    mobile_receipt_wraps: true, current_evidence_expires_with_frozen_wall_clock: true,
    recorded_receipt_retained_after_expiry: true, prom_samples_read_over_authenticated_api: true,
    operational_samples_expire_with_frozen_wall_clock: true, authorizes_execution: false }));
} catch (error) {
  const errorKind = error?.name === "TimeoutError" ? "timeout" : "browser_step_failed";
  await writeFile(join(config.directory, "failure.json"), JSON.stringify({ phase, browser_errors: browserErrors, error_kind: errorKind }), { mode: 0o600 });
  process.exitCode = 1;
} finally {
  await browser.close();
}
