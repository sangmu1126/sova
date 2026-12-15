import assert from "node:assert/strict";
import { createHash, X509Certificate } from "node:crypto";
import { readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { performance } from "node:perf_hooks";
import { setTimeout } from "node:timers/promises";
import { pathToFileURL } from "node:url";

let input = "";
for await (const chunk of process.stdin) input += chunk;
const config = JSON.parse(input);
const tools = join(config.tools, "node_modules/playwright-core");
assert.equal(JSON.parse(await readFile(join(tools, "package.json"))).version, "1.56.1");
const { chromium } = await import(pathToFileURL(join(tools, "index.mjs")));
const certificate = new X509Certificate(await readFile(config.certificate));
const pin = createHash("sha256").update(certificate.publicKey.export({ type: "spki", format: "der" })).digest("base64");
const browser = await chromium.launch({ executablePath: config.executable, headless: true,
  args: ["--disable-background-networking", "--ignore-certificate-errors-spki-list=" + pin] });

try {
  const context = await browser.newContext();
  await context.route("**/*", (route) =>
    new URL(route.request().url()).origin === config.origin ? route.continue() : route.abort());
  const page = await context.newPage();
  await page.addInitScript(() => {
    const NativeWebSocket = window.WebSocket;
    window.qualificationSocketEndings = [];
    window.WebSocket = class extends NativeWebSocket {
      constructor(...args) {
        super(...args);
        this.addEventListener("close", (event) => window.qualificationSocketEndings.push(event.code));
      }
    };
  });
  page.setDefaultTimeout(12000);
  const sockets = [];
  const pageErrors = [];
  let logins = 0;
  page.on("pageerror", (error) => pageErrors.push(error.name));
  page.on("request", (request) => {
    if (request.method() === "POST" && new URL(request.url()).pathname === "/api/session") logins++;
  });
  page.on("response", (response) => {
    const path = new URL(response.url()).pathname;
    if (["/api/session", "/api/me", "/api/rooms"].includes(path))
      process.stderr.write(JSON.stringify({ path, status: response.status() }) + "\n");
  });
  page.on("websocket", (socket) => {
    const url = new URL(socket.url());
    const recorded = { origin: url.origin, after: url.searchParams.get("after"), frames: [],
      closedAt: null };
    sockets.push(recorded);
    socket.on("framereceived", ({ payload }) => {
      recorded.frames.push({ ...JSON.parse(payload.toString()), time: performance.now() });
    });
    socket.on("close", () => { recorded.closedAt = performance.now(); });
    socket.on("socketerror", () => {
      process.stderr.write(JSON.stringify({ websocket: "connection_error", after: recorded.after }) + "\n");
    });
  });

  async function waitFor(check, label) {
    const deadline = performance.now() + 22000;
    while (performance.now() < deadline) {
      const result = check();
      if (result) return result;
      await setTimeout(40);
    }
    throw new Error("Did not observe " + label);
  }
  async function marker(name) {
    await writeFile(join(config.directory, name), "observed\n", { flag: "wx", mode: 0o600 });
  }
  const delivers = (side, sequence, after) => sockets.find((socket) =>
    socket.after === after && socket.frames.some((frame) =>
      frame.environment === side && frame.messages.some((message) => message.sequence === sequence)));
  const frameTime = (socket, side) => socket.frames.find((frame) => frame.environment === side).time;
  const attachments = config.attachments;
  const verifiedAttachments = {};

  async function verifyAttachment(observation, label) {
    if (!attachments) return;
    const { filename, sha256 } = attachments[label];
    await page.getByRole("button", { name: "저장된 첨부 새로고침", exact: true }).click();
    const downloaded = page.waitForEvent("download", { timeout: 8000 });
    await page.locator("#saved-attachments").getByRole("button", {
      name: filename + " 다운로드", exact: true,
    }).click();
    const file = await downloaded;
    assert.equal(file.suggestedFilename(), filename);
    assert.equal(createHash("sha256").update(await readFile(await file.path())).digest("hex"), sha256);
    verifiedAttachments[observation] = true;
  }

  await page.goto(config.origin);
  await page.locator("#invite").fill(config.invite);
  await page.getByRole("button", { name: "접속", exact: true }).click();
  await page.locator("#messages li").first().waitFor();
  const original = await waitFor(() => delivers("source", "1", "0"), "initial source message");
  await verifyAttachment("source_before", "original");
  await marker("source-stream-ready");

  await waitFor(() => original.closedAt, "original WebSocket closing after fencing");
  await marker("source-stream-closed");
  const destination = await waitFor(() => delivers("target", "2", "1"), "destination replay from sequence 1");
  await page.locator("#messages li").nth(1).waitFor();
  const forwardGap = frameTime(destination, "target") - original.closedAt;
  assert.ok(forwardGap >= 0 && forwardGap < 22000);
  await verifyAttachment("target_with_source_offline", "original");
  await marker("target-stream-ready");

  await waitFor(() => destination.closedAt, "destination WebSocket closing after fencing");
  await marker("target-stream-closed");
  const returned = await waitFor(() => delivers("source", "3", "2"), "source replay from sequence 2");
  await page.locator("#messages li").nth(2).waitFor();
  await verifyAttachment("source_after", "original");
  await verifyAttachment("new_target_file_after_recovery", "target");
  const returnGap = frameTime(returned, "source") - destination.closedAt;
  assert.ok(returnGap >= 0 && returnGap < 22000);

  const sent = page.waitForResponse((response) => response.request().method() === "POST"
    && new URL(response.url()).pathname.endsWith("/messages"));
  await page.locator("#content").fill("합성 상담: 브라우저에서 복귀 이후 확정");
  await page.locator("#send").click();
  const acknowledgement = await sent;
  assert.equal(acknowledgement.status(), 200);
  const saved = await acknowledgement.json();
  assert.equal(saved.sequence, "4");
  assert.equal(saved.environment, "source");
  assert.equal(await waitFor(() => delivers("source", "4", "2"), "post-recovery browser submission"), returned);
  await page.locator("#messages li").nth(3).waitFor();

  assert.deepEqual(sockets.flatMap(({ frames }) =>
    frames.flatMap(({ messages }) => messages.map(({ sequence }) => sequence))), ["1", "2", "3", "4"]);
  assert.equal(await page.locator("#messages li").count(), 4);
  assert.equal(logins, 1);
  assert.equal((await context.cookies()).filter((cookie) => cookie.name === "consultation_session"
    && cookie.secure && cookie.httpOnly && cookie.sameSite === "Strict").length, 1);
  assert.ok(sockets.every((socket) => socket.origin === config.origin.replace(/^https:/, "wss:")));
  assert.deepEqual(pageErrors, []);
  await marker("browser-messages-confirmed");
  await page.locator("#login").waitFor({ state: "visible" });
  const socketCount = sockets.length;
  await setTimeout(2200);
  assert.equal(sockets.length, socketCount);
  assert.equal(await page.locator("#messages li").count(), 0);
  assert.equal(await page.evaluate(() => sessionStorage.getItem("consultation-proof")), null);
  if (attachments) {
    assert.equal(await page.locator("#saved-attachments li").count(), 0);
    const status = await page.evaluate(async (path) =>
      (await fetch(path, { cache: "no-store" })).status, attachments.original.path);
    assert.ok(status === 401 || status === 403);
    verifiedAttachments.download_after_revocation_denied = true;
  }
  const endings = await page.evaluate(() => window.qualificationSocketEndings);
  assert.equal(endings.filter((code) => code === 1013).length, 2);
  assert.equal(endings.at(-1), 1008);
  await writeFile(join(config.directory, "browser.json"), JSON.stringify({
    browser_authenticated_once: true, stable_tls_origin: true, secure_session_cookie: true,
    stream_sources: ["source", "target", "source"], resume_cursors: ["0", "1", "2"],
    displayed_messages: 4, duplicate_frames: 0, browser_errors: 0, post_recovery_submission: 200,
    temporary_backend_closures: 2, confirmed_revocation_cleared_session: true,
    revocation_close_code: 1008, additional_reconnects_after_revocation: 0,
    forward_reconnect_ms: Math.round(forwardGap), reverse_reconnect_ms: Math.round(returnGap),
    ...(attachments ? { attachments: verifiedAttachments } : {}),
  }) + "\n", { flag: "wx", mode: 0o600 });
} finally {
  await browser.close();
}
