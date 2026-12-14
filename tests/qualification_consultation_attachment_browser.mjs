import assert from "node:assert/strict";
import { X509Certificate, createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

let input = "";
for await (const part of process.stdin) input += part;
const config = JSON.parse(input);
const driver = join(config.tools, "node_modules/playwright-core");
const metadata = JSON.parse(await readFile(join(driver, "package.json")));
assert.equal(metadata.version, "1.56.1");
const { chromium } = await import(pathToFileURL(join(driver, "index.mjs")));
const certificate = new X509Certificate(await readFile(config.certificate));
const pin = createHash("sha256")
  .update(certificate.publicKey.export({ type: "spki", format: "der" }))
  .digest("base64");
const browser = await chromium.launch({
  executablePath: config.executable,
  headless: true,
  args: ["--disable-background-networking", "--ignore-certificate-errors-spki-list=" + pin],
});
try {
  async function openPage() {
    const context = await browser.newContext();
    await context.route("**/*", (route) =>
      new URL(route.request().url()).origin === config.origin ? route.continue() : route.abort(),
    );
    const page = await context.newPage();
    page.setDefaultTimeout(10_000);
    return page;
  }
  async function login(page, invite) {
    await page.goto(config.origin);
    await page.locator("#invite").fill(invite);
    await page.getByRole("button", { name: "접속", exact: true }).click();
    await activeRoom(page);
  }
  async function activeRoom(page) {
    await page.locator("#file").waitFor({ state: "visible" });
    await page.getByRole("heading", { name: "상담방을 선택하세요" }).waitFor({ state: "hidden" });
  }
  const page = await openPage();
  const writes = [];
  const pageErrors = [];
  const upload = (event) =>
    event.request().method() === "PUT" && new URL(event.url()).pathname.includes("/attachments/");
  page.on("response", (event) => {
    if (upload(event)) writes.push(new URL(event.url()).pathname);
  });
  page.on("pageerror", (error) => pageErrors.push(error.name));

  await login(page, config.invite);
  const filename = "합성 상담 서류.txt";
  const original = Buffer.from(config.content, "base64");
  const select = (buffer) =>
    page.locator("#file").setInputFiles({ name: filename, mimeType: "text/plain", buffer });

  const initialResponse = page.waitForResponse((response) => upload(response) && response.status() === 503);
  await select(original);
  const initialUrl = new URL((await initialResponse).url()).pathname;
  await page.reload();
  await activeRoom(page);
  await select(Buffer.from("different synthetic bytes"));
  await page.getByText("이전 첨부와 파일명 또는 내용이 다릅니다. 같은 파일을 선택하세요.").waitFor();
  assert.deepEqual(writes, [initialUrl]);

  const retryResponse = page.waitForResponse((response) => upload(response) && response.status() === 200);
  await select(original);
  assert.equal(new URL((await retryResponse).url()).pathname, initialUrl);
  const downloaded = page.waitForEvent("download");
  await page.getByRole("button", { name: filename + " 다운로드", exact: true }).click();
  const file = await downloaded;
  assert.equal(file.suggestedFilename(), filename);
  assert.deepEqual(await readFile(await file.path()), original);
  const neighbor = await openPage();
  await login(neighbor, config.neighborInvite);
  assert.equal(await neighbor.evaluate(async (path) => (await fetch(path)).status, initialUrl), 403);
  assert.deepEqual(writes, [initialUrl, initialUrl]);
  const throttledResponse = page.waitForResponse((response) => upload(response) && response.status() === 503);
  await select(Buffer.from("second synthetic attachment"));
  const throttled = await throttledResponse;
  const throttledPath = new URL(throttled.url()).pathname;
  assert.notEqual(throttledPath, initialUrl);
  assert.equal(await throttled.headerValue("retry-after"), "3");
  const retried = await page.waitForResponse((response) =>
    upload(response) && response.status() === 200 && new URL(response.url()).pathname === throttledPath,
  );
  const retryWait = retried.request().timing().startTime - throttled.request().timing().startTime;
  assert.ok(retryWait >= 3000, "the browser retried before the registered backpressure interval");
  assert.deepEqual(writes, [initialUrl, initialUrl, throttledPath, throttledPath]);
  assert.deepEqual(pageErrors, []);
  process.stdout.write(JSON.stringify({
    initial_status: 503,
    replay_status: 200,
    attachment_id: initialUrl.split("/").at(-1),
    throttled_attachment_id: throttledPath.split("/").at(-1),
    retry_after_observed: true,
    different_file_denied_without_request: true,
    downloaded_bytes_match: true,
    other_room_download_denied: true,
    browser_page_errors: 0,
  }));
} finally {
  await browser.close();
}
