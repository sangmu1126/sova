import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { webcrypto } from 'node:crypto';

const roomId = "10000000-0000-4000-8000-000000000001";
let nextAttachment = 0;

async function browser(fetch = async () => { throw Error("Unexpected request"); }, storage = new Map(),
  readHistory = async () => ({ok: true, json: async () => ({items: [], next_after: null})})) {
  const source = await readFile(new URL('./app.js', import.meta.url), 'utf8');
  const sockets = [], timers = [], delays = [], elements = new Map();
  class Socket {
    close() { this.closed = true; this.onclose?.(); }
    constructor() { sockets.push(this); }
  }
  const element = () => ({
    children: [],
    replaceChildren(...children) { this.children = children; },
    append(...children) {
      this.children.push(...children);
      for (const child of children) child.remove = () => {
        this.children = this.children.filter(value => value !== child);
      };
    },
  });
  const context = vm.createContext({
    WebSocket: Socket, URL, TextEncoder, AbortSignal,
    fetch: (path, options) => /\/attachments(?:\?|$)/.test(path) ? readHistory(path, options) : fetch(path, options),
    crypto: {subtle: webcrypto.subtle, randomUUID: () =>
      "20000000-0000-4000-8000-" + String(++nextAttachment).padStart(12, "0")},
    location: { href: 'http://127.0.0.1:8794/', protocol: 'http:', hash: '' },
    history: { replaceState() {} },
    sessionStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
      removeItem: key => storage.delete(key),
    },
    document: { createElement: element, getElementById(id) { if (!elements.has(id)) elements.set(id, element()); return elements.get(id); } },
    setTimeout(callback, delay) { timers.push(callback); delays.push(delay); },
  });
  vm.runInContext(source, context);
  vm.runInContext(`room=${JSON.stringify(roomId)};proof="synthetic-proof";`, context);
  return { context, sockets, timers, delays, elements, storage, stream: () => vm.runInContext('stream()', context) };
}

test('late error/close from an old socket cannot close a replacement connection', async () => {
  const b = await browser();
  b.stream();
  const oldError = b.sockets[0].onerror, oldClose = b.sockets[0].onclose;
  b.stream();
  oldError(); oldClose();
  assert.equal(b.sockets.length, 2);
  assert.equal(b.sockets[1].closed, undefined);
  assert.equal(b.timers.length, 0);
});

test('a pending reconnect cannot replace an already restored connection', async () => {
  const b = await browser();
  b.stream(); b.sockets[0].close();
  assert.equal(b.timers.length, 1);
  b.stream(); b.timers[0]();
  assert.equal(b.sockets.length, 2);
  assert.equal(b.sockets[1].closed, undefined);
});


test("a temporary backend failure keeps the cursor and session for reconnection", async () => {
  const storage = new Map([["consultation-proof", "synthetic-proof"]]);
  const b = await browser(undefined, storage);
  vm.runInContext('cursor = "7"', b.context);
  b.stream();
  b.sockets[0].onclose({ code: 1013 });
  assert.equal(storage.get("consultation-proof"), "synthetic-proof");
  assert.equal(vm.runInContext("cursor", b.context), "7");
  assert.equal(b.timers.length, 1);
});

test("an established policy denial clears private content and stops reconnecting", async () => {
  const storage = new Map([["consultation-proof", "synthetic-proof"]]);
  const b = await browser(undefined, storage);
  vm.runInContext('document.getElementById("messages").append({textContent:"private fixture"});', b.context);
  b.stream();
  b.sockets[0].onclose({ code: 1008 });
  assert.equal(storage.has("consultation-proof"), false);
  assert.equal(b.elements.get("messages").children.length, 0);
  assert.equal(b.elements.get("workspace").hidden, true);
  assert.equal(b.elements.get("login").hidden, false);
  assert.equal(b.timers.length, 0);
});

test('adjacent PostgreSQL BIGINT values remain distinct and sort exactly', async () => {
  const b = await browser();
  const rows = ['9007199254740993','9007199254740992'].map(sequence => ({ id: sequence, sequence, content: sequence, environment: 'test', writer_epoch: '1', created_at: '2026-11-02T00:00:00Z' }));
  vm.runInContext('add('+JSON.stringify(rows)+')', b.context);
  const ordered = vm.runInContext("document.getElementById('messages').children.map(li => li.children[0].textContent)",b.context);
  assert.deepEqual(Array.from(ordered),['9007199254740992','9007199254740993']);
});


async function attach(browser, { name = "statement.txt", firstByte = 0 } = {}) {
  browser.elements.get("file").files = [{
    name, size: 9, arrayBuffer: async () => Uint8Array.of(firstByte, 0, 0, 0, 0, 0, 0, 0, 0).buffer,
  }];
  return browser.elements.get("file").onchange();
}

const turn = () => new Promise(resolve => setImmediate(resolve));

async function until(observed) {
  for (let attempts = 0; attempts < 50 && !observed(); attempts++)
    await new Promise(resolve => setTimeout(resolve, 5));
  assert.ok(observed());
}

test("attachment transport retry preserves content and ID", async () => {
  const calls = [];
  const b = await browser(async (path, options) => {
    calls.push({path, options});
    return calls.length === 1
      ? {ok: false, status: 503, json: async () => ({error: "object_store_unavailable"})}
      : {ok: true};
  });
  const pending = attach(b);
  await until(() => b.timers.length === 1);
  assert.equal(b.timers.length, 1);
  b.timers.shift()();
  await pending;
  assert.equal(calls.length, 2);
  assert.equal(calls[0].path, calls[1].path);
  assert.equal(calls[0].options.body, calls[1].options.body);
  assert.equal(b.elements.get("attachment").children[0].textContent, "statement.txt 다운로드");
});

test("the attachment retry waits for the server and keeps the same write identity", async () => {
  const calls = [];
  const b = await browser(async (path, options) => {
    calls.push({ path, options });
    return calls.length === 1
      ? {ok: false, status: 503, headers: {get: () => "6"}, json: async () => ({error: "attachment_capacity"})}
      : {ok: true};
  });
  const pending = attach(b);
  await until(() => b.timers.length === 1);
  assert.deepEqual(b.delays, [6000]);
  assert.equal(calls.length, 1);
  b.timers.shift()();
  await pending;
  assert.equal(calls.length, 2);
  assert.equal(calls[0].path, calls[1].path);
  assert.equal(calls[0].options.body, calls[1].options.body);
});

test("a long server retry interval keeps the attachment pending for manual confirmation", async () => {
  let calls = 0;
  const b = await browser(async () => {
    calls++;
    return {ok: false, status: 503, headers: {get: () => "120"}, json: async () => ({error: "attachment_capacity"})};
  });
  const pending = attach(b);
  await until(() => b.timers.length || b.elements.get("attachment")?.children.length);
  assert.equal(b.timers.length, 0);
  await pending;
  assert.equal(calls, 1);
  assert.equal(b.elements.get("attachment").children[0].textContent, "statement.txt 저장 다시 확인");
});

test("after bounded retries the confirmation button reuses the same request", async () => {
  const paths = [];
  const b = await browser(async path => {
    paths.push(path);
    if (paths.length <= 5) throw TypeError("connection closed");
    return {ok: true};
  });
  const pending = attach(b);
  for (let attempt = 0; attempt < 4; attempt++) {
    await until(() => b.timers.length === 1);
    b.timers.shift()();
  }
  await pending;
  assert.equal(b.elements.get("attachment").children[0].textContent, "statement.txt 저장 다시 확인");
  b.elements.get("attachment").children[0].onclick();
  await turn();
  assert.equal(paths.length, 6);
  assert.equal(new Set(paths).size, 1);
  assert.equal(b.elements.get("attachment").children[0].textContent, "statement.txt 다운로드");
});

test("attachment from an old room never appears in a new room", async () => {
  let complete;
  const b = await browser(() => new Promise(resolve => { complete = resolve; }));
  const pending = attach(b);
  await until(() => complete);
  await vm.runInContext('choose("another-room")', b.context);
  complete({ok: true});
  await pending;
  assert.equal(b.elements.get("attachment").children.length, 0);
});

test("reload resumes an ambiguous attachment with its original ID and rejects a different file", async () => {
  const stored = new Map(), writes = [];
  const first = await browser(async path => {
    writes.push(path);
    return {ok: false, status: 502, json: async () => ({error: "fixture_missing_response"})};
  }, stored);
  await attach(first);
  const key = "consultation-attachment-resume-v1", saved = stored.get(key);
  assert.equal(writes.length, 1);
  assert.ok(saved && !saved.includes("statement.txt") && !saved.includes("synthetic-proof"));
  stored.set("consultation-proof", "synthetic-proof");
  const reloaded = await browser(async path => {
    if (path === "/api/me") return {ok: true, json: async () => ({role: "counselor"})};
    if (path === "/api/rooms") return {ok: true, json: async () => [{id: roomId}]};
    writes.push(path);
    return {ok: true};
  }, stored);
  await vm.runInContext(`choose(${JSON.stringify(roomId)})`, reloaded.context);
  assert.match(reloaded.elements.get("attachment").children[0].textContent, /미확정/);
  await attach(reloaded, { firstByte: 9 });
  await attach(reloaded, { name: "modified.txt" });
  assert.equal(writes.length, 1);
  assert.equal(stored.get(key), saved);
  await attach(reloaded);
  assert.deepEqual(writes, [writes[0], writes[0]]);
  assert.equal(stored.has(key), false);
  assert.match(reloaded.elements.get("attachment").children[0].textContent, /다운로드/);
});

test("attachment history is scoped to the current room and cleared on session revocation", async () => {
  const requests = [];
  const b = await browser(undefined, undefined, (path) => new Promise((resolve) => {
    requests.push({ path, resolve });
  }));
  const response = (filename, next = null) => ({
    ok: true, json: async () => ({items: [{filename, id: "synthetic-attachment"}], next_after: next}),
  });
  const rendered = () => b.elements.get("saved-attachments").children.map((li) => li.children[0].textContent);
  await vm.runInContext('choose("first-room")', b.context);
  await vm.runInContext('choose("second-room")', b.context);
  requests[1].resolve(response("current confidential.txt", "synthetic-cursor"));
  await turn();
  requests[0].resolve(response("wrong room.txt"));
  await turn();
  assert.deepEqual(rendered(), ["current confidential.txt 다운로드"]);
  b.elements.get("attachment-older").onclick();
  assert.equal(requests[2].path, "/api/rooms/second-room/attachments?after=synthetic-cursor");
  b.sockets.at(-1).onclose({code: 1008});
  requests[2].resolve(response("previous page.txt"));
  await turn();
  assert.deepEqual(rendered(), []);
  assert.equal(b.elements.get("attachment-older").hidden, true);
});
