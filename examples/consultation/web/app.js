"use strict";
const $ = (id) => document.getElementById(id);
let proof = sessionStorage.getItem("consultation-proof") || "",
  room = null,
  socket = null,
  cursor = 0,
  generation = 0;
const messages = new Map(),
  outbox = new Map(),
  pendingAttachments = new Map();
const attachmentResumeKey = "consultation-attachment-resume-v1";
const attachmentRetryDelay = 2000;
const maximumAutomaticAttachmentDelay = 8000;
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const attachmentResumes = readAttachmentResumes();

function readAttachmentResumes() {
  if (!proof) return new Map();
  try {
    const raw = sessionStorage.getItem(attachmentResumeKey);
    if (!raw || raw.length > 2048) return new Map();
    const records = JSON.parse(raw);
    if (!Array.isArray(records) || records.length > 8 || records.some((row) =>
      !Array.isArray(row) || row.length !== 3 || !row.every((value) => typeof value === "string") ||
      !uuid.test(row[0]) || !uuid.test(row[1]) || !/^[0-9a-f]{64}$/.test(row[2]))) return new Map();
    return new Map(records.map(([target, id, fingerprint]) => [target, { id, fingerprint }]));
  } catch {
    return new Map();
  }
}

function persistAttachmentResumes() {
  try {
    if (attachmentResumes.size) {
      sessionStorage.setItem(attachmentResumeKey, JSON.stringify(Array.from(
        attachmentResumes, ([target, { id, fingerprint }]) => [target, id, fingerprint],
      )));
    } else {
      sessionStorage.removeItem(attachmentResumeKey);
    }
  } catch {
    // The current tab can still retry with its in-memory request.
  }
}

function resetAttachments() {
  pendingAttachments.clear();
  attachmentResumes.clear();
  persistAttachmentResumes();
}

async function attachmentFingerprint(filename, content, sessionProof) {
  const encoder = new TextEncoder(), name = encoder.encode(filename);
  const payload = new Uint8Array(4 + name.byteLength + content.byteLength);
  new DataView(payload.buffer).setUint32(0, name.byteLength);
  payload.set(name, 4);
  payload.set(new Uint8Array(content), 4 + name.byteLength);
  const key = await crypto.subtle.importKey("raw", encoder.encode(sessionProof),
    { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const signature = await crypto.subtle.sign("HMAC", key, payload);
  return Array.from(new Uint8Array(signature), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function showAttachmentResume(target) {
  if (!attachmentResumes.has(target) || pendingAttachments.has(target)) return;
  const message = document.createElement("p"), dismiss = document.createElement("button");
  message.textContent = "이전 첨부 저장이 미확정입니다. 같은 파일을 선택해 결과를 확인하세요.";
  dismiss.textContent = "이전 첨부 확인 닫기";
  dismiss.onclick = () => {
    if (room !== target || pendingAttachments.has(target)) return;
    attachmentResumes.delete(target);
    persistAttachmentResumes();
    message.remove();
    dismiss.remove();
    status("이전 요청이 저장됐을 수 있습니다. 현재 탭의 확인 기록을 닫았습니다.");
  };
  $("attachment").append(message, dismiss);
}

function status(text) {
  $("status").textContent = text;
}
async function api(path, body, options = {}) {
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    credentials: "same-origin",
    cache: "no-store",
    headers: {
      "X-Consultation-CSRF": proof,
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    signal: AbortSignal.timeout(8000),
    ...options,
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const e = Error(data.error || "요청 결과 미확인");
    e.status = response.status;
    const retryAfter = response.headers?.get("Retry-After");
    if (/^[0-9]{1,9}$/.test(retryAfter ?? "")) e.retryAfterMs = Number(retryAfter) * 1000;
    throw e;
  }
  return response;
}
function add(items) {
  for (const m of items) messages.set(m.id, m);
  $("messages").replaceChildren();
  for (const m of [...messages.values()].sort(
    (a, b) => BigInt(a.sequence) < BigInt(b.sequence) ? -1 : BigInt(a.sequence) > BigInt(b.sequence) ? 1 : 0,
  )) {
    const li = document.createElement("li"),
      text = document.createElement("span"),
      meta = document.createElement("small");
    text.textContent = m.content;
    meta.textContent = `#${m.sequence} · ${m.environment} · epoch ${m.writer_epoch} · ${new Date(m.created_at).toLocaleTimeString()}`;
    li.append(text, meta);
    $("messages").append(li);
  }
  $("messages").scrollTop = $("messages").scrollHeight;
}
function stream() {
  if (socket) {
    const previous=socket;
    socket=null;
    previous.close();
  }
  if (!room || !proof) return;
  const version = generation;
  const url = new URL(
    `/api/rooms/${room}/stream?after=${cursor}`,
    location.href,
  );
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const current = new WebSocket(url, ["consultation", proof]);
  socket = current;
  current.onopen = () => {
    if (socket !== current || version !== generation) return;
    $("connection").textContent = "실시간 연결";
  };
  current.onmessage = (event) => {
    if (version !== generation || socket !== current) return;
    const data = JSON.parse(event.data);
    add(data.messages);
    cursor = data.cursor;
    $("environment").textContent = `현재 응답: ${data.environment}`;
  };
  current.onclose = (event) => {
    if (version !== generation || socket !== current) return;
    socket=null;
    if (event?.code === 1008) {
      clearSession();
      status("상담 접근 권한을 다시 확인하려면 로그인하세요.");
      return;
    }
    $("connection").textContent = "연결 끊김 · 마지막 수신 지점부터 재접속";
    setTimeout(() => {
      if (version === generation && socket === null) stream();
    }, 2000);
  };
  current.onerror = () => current.close();
}
async function choose(id) {
  generation++;
  room = id;
  cursor = 0;
  messages.clear();
  $("messages").replaceChildren();
  $("attachment").replaceChildren();
  clearAttachmentHistory();
  showAttachmentRetry(pendingAttachments.get(room));
  showAttachmentResume(room);
  $("room-title").textContent = "상담 " + id.slice(0, 8);
  $("summary-result").textContent = "";
  stream();
  void loadAttachments();
}
async function load() {
  const user = await (await api("/api/me")).json();
  $("identity").textContent = user.display_name;
  $("new-room").hidden = user.role !== "customer";
  $("summary").hidden = user.role !== "counselor";
  const rooms = await (await api("/api/rooms")).json();
  $("rooms").replaceChildren();
  for (const r of rooms) {
    const b = document.createElement("button");
    b.textContent = "상담 " + r.id.slice(0, 8);
    b.onclick = () => void choose(r.id);
    $("rooms").append(b);
  }
  $("login").hidden = true;
  $("workspace").hidden = false;
  $("logout").hidden = false;
  if (rooms.length && !room) await choose(rooms[0].id);
}
async function login(code) {
  const response = await api("/api/session", { invite: code });
  const result = await response.json();
  resetAttachments();
  proof = result.csrf;
  sessionStorage.setItem("consultation-proof", proof);
  $("invite").value = "";
  await load();
}
$("login-form").onsubmit = (event) => {
  event.preventDefault();
  void login($("invite").value)
    .then(() => status(""))
    .catch((e) => status(e.message));
};
function clearSession() {
  generation++;
  room = null;
  if (socket) {
    const previous = socket;
    socket = null;
    previous.close();
  }
  proof = "";
  cursor = "0";
  sessionStorage.removeItem("consultation-proof");
  resetAttachments();
  messages.clear();
  outbox.clear();
  clearAttachmentHistory();
  for (const id of ["messages", "rooms", "attachment"]) $(id).replaceChildren();
  for (const id of ["identity", "environment", "connection", "room-title", "summary-result"]) $(id).textContent = "";
  $("content").value = "";
  $("file").value = "";
  $("workspace").hidden = true;
  $("login").hidden = false;
  $("logout").hidden = true;
}
$("logout").onclick = async () => {
  try {
    await api("/api/logout", {});
  } catch {}
  clearSession();
};
$("new-room").onclick = () =>
  void api("/api/rooms", {})
    .then((r) => r.json())
    .then(async (r) => {
      await load();
      await choose(r.id);
    })
    .catch((e) => status(e.message));
$("message-form").onsubmit = async (event) => {
  event.preventDefault();
  if (!room) return;
  if (new TextEncoder().encode($("content").value).length > 8192) {
    status("메시지는 UTF-8 기준 8KB 이하로 입력하세요.");
    return;
  }
  const version = generation,
    target = room,
    body = outbox.get(room) || {
      client_request_id: crypto.randomUUID(),
      content: $("content").value,
    };
  if (body.content !== $("content").value) {
    status(
      "이전 메시지의 저장 여부부터 확인하세요. 원래 내용으로 다시 확인할 수 있습니다.",
    );
    return;
  }
  outbox.set(room, body);
  $("send").disabled = true;
  status("DB 저장 확인 중…");
  let confirmed = false;
  try {
    for (let attempt = 0; attempt < 5; attempt++) {
      try {
        const result = await (
          await api(`/api/rooms/${target}/messages`, body)
        ).json();
        if (version === generation) {
          add([result]);
          $("content").value = "";
          status("DB 저장 완료");
        }
        outbox.delete(target);
        confirmed = true;
        break;
      } catch (e) {
        if (e.status && e.status !== 503) throw e;
        if (attempt === 4) throw e;
        if (version === generation)
          status("저장 결과 확인 중 · 같은 요청 ID로 재확인");
        await new Promise((ok) => setTimeout(ok, 2000));
      }
    }
  } catch (e) {
    status("전송 미확정: " + e.message + " · 내용과 요청을 확인하세요.");
  } finally {
    $("send").disabled = false;
    if (!confirmed)
      console.info("Message acknowledgement unverified; no success claim.");
  }
};
function showAttachmentRetry(job) {
  if (!job?.request || job.busy || job.sessionProof !== proof || job.target !== room) return;
  const retry = document.createElement("button");
  retry.textContent = job.file.name + " 저장 다시 확인";
  retry.onclick = () => void uploadAttachment(job);
  job.retry?.remove();
  job.retry = retry;
  $("attachment").append(retry);
}

function downloadButton(filename, path) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = filename + " 다운로드";
  button.onclick = async () => {
    const selected = generation;
    try {
      const response = await api(path);
      const blob = await response.blob();
      if (selected !== generation) return;
      const url = URL.createObjectURL(blob),
        link = document.createElement("a");
      link.href = url;
      link.download = filename;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      if (selected === generation) status(error.message);
    }
  };
  return button;
}

let attachmentHistoryRequest = 0;

function clearAttachmentHistory() {
  attachmentHistoryRequest++;
  $("saved-attachments").replaceChildren();
  $("attachment-older").hidden = true;
  $("attachment-older").onclick = null;
  $("attachment-history-status").textContent = "";
}

async function loadAttachments(after = null) {
  if (!room || !proof) return;
  const selected = room;
  const serial = ++attachmentHistoryRequest;
  const path = `/api/rooms/${selected}/attachments`;
  try {
    const response = await api(after ? path + "?after=" + encodeURIComponent(after) : path);
    const result = await response.json();
    if (serial !== attachmentHistoryRequest) return;
    const found = [];
    for (const item of result.items) {
      const row = document.createElement("li");
      row.append(downloadButton(item.filename, path + "/" + encodeURIComponent(item.id)));
      found.push(row);
    }
    $("saved-attachments").replaceChildren(...found);
    $("attachment-older").hidden = !result.next_after;
    $("attachment-older").onclick = result.next_after ? () => void loadAttachments(result.next_after) : null;
    $("attachment-history-status").textContent = found.length ? "" : "저장된 첨부가 없습니다.";
    return result.items.map(({ id }) => id);
  } catch (error) {
    if (serial !== attachmentHistoryRequest) return;
    if (error.status === 403 || error.status === 401) {
      clearAttachmentHistory();
      $("attachment").replaceChildren();
    }
    $("attachment-history-status").textContent = "저장된 첨부를 불러오지 못했습니다.";
  }
}

$("attachment-refresh").onclick = () => void loadAttachments();

async function uploadAttachment(job) {
  if (job.busy || job.sessionProof !== proof) return;
  job.busy = true;
  job.retry?.remove();
  const current = () => job.target === room && job.sessionProof === proof;
  const ownJob = () => pendingAttachments.get(job.target) === job;
  const finishJob = () => {
    if (!ownJob()) return;
    pendingAttachments.delete(job.target);
    if (attachmentResumes.get(job.target)?.id === job.id) {
      attachmentResumes.delete(job.target);
      persistAttachmentResumes();
    }
  };
  let unconfirmed = false;
  try {
    for (let attempt = 0; attempt < 5; attempt++) {
      if (job.sessionProof !== proof) {
        finishJob();
        return;
      }
      try {
        await api(job.path, undefined, job.request);
        finishJob();
        job.retry?.remove();
        if (current()) {
          const button = downloadButton(job.file.name, job.path);
          $("attachment").append(button);
          status("첨부 저장·메타데이터 확인 완료");
          // Keep the direct confirmation usable until the history can be reloaded.
          void loadAttachments().then((visible) => {
            if (current() && visible?.includes(job.id))
              button.remove();
          });
        }
        return;
      } catch (error) {
        if (error.status && error.status < 500 && error.status !== 408) {
          finishJob();
          throw error;
        }
        if ((error.status && ![408, 503].includes(error.status)) ||
            attempt === 4 || job.sessionProof !== proof) throw error;
        const delay = Math.max(attachmentRetryDelay, error.retryAfterMs ?? 0);
        if (delay > maximumAutomaticAttachmentDelay) throw error;
        if (current()) status("첨부 저장 결과 확인 중 · 같은 첨부 ID로 재확인");
        await new Promise((resolve) => setTimeout(resolve, delay));
      }
    }
  } catch (error) {
    unconfirmed = ownJob();
    if (current())
      status((unconfirmed ? "첨부 저장 미확정: " : "첨부 요청 거부: ") + error.message);
  } finally {
    job.busy = false;
    if (unconfirmed) showAttachmentRetry(job);
  }
}

$("file").onchange = async () => {
  const input = $("file"),
    file = input.files[0],
    target = room,
    sessionProof = proof;
  if (!file || !target) return;
  input.value = "";
  if (!file.size || file.size > 1048576) {
    status("첨부는 1바이트 이상, 1MB 이하로 제한합니다.");
    return;
  }
  for (const [id, job] of pendingAttachments)
    if (job.sessionProof !== sessionProof) pendingAttachments.delete(id);
  const tracked = new Set([...pendingAttachments.keys(), ...attachmentResumes.keys()]);
  if (pendingAttachments.has(target) || (!tracked.has(target) && tracked.size >= 8)) {
    status("저장이 미확정인 첨부를 먼저 확인하세요.");
    return;
  }
  const job = { file, target, sessionProof };
  pendingAttachments.set(target, job);
  try {
    const body = await file.arrayBuffer();
    const fingerprint = await attachmentFingerprint(file.name, body, sessionProof);
    if (proof !== sessionProof || pendingAttachments.get(target) !== job) return;
    const previous = attachmentResumes.get(target);
    if (previous && previous.fingerprint !== fingerprint) {
      pendingAttachments.delete(target);
      if (room === target) status("이전 첨부와 파일명 또는 내용이 다릅니다. 같은 파일을 선택하세요.");
      return;
    }
    job.id = previous?.id || crypto.randomUUID();
    job.path = `/api/rooms/${target}/attachments/${job.id}`;
    job.request = {
      method: "PUT",
      headers: {
        "X-Consultation-CSRF": sessionProof,
        "Content-Type": "application/octet-stream",
        "X-Filename-Encoded": encodeURIComponent(file.name),
      },
      body,
    };
    attachmentResumes.set(target, { id: job.id, fingerprint });
    persistAttachmentResumes();
    if (previous && room === target) $("attachment").replaceChildren();
  } catch (error) {
    if (pendingAttachments.get(target) === job) pendingAttachments.delete(target);
    if (room === target && proof === sessionProof) status("첨부 파일을 읽을 수 없습니다.");
    return;
  }
  await uploadAttachment(job);
};
$("summary").onclick = async () => {
  if (!room) return;
  try {
    const result = await (await api(`/api/rooms/${room}/summary`, {})).json();
    $("summary-result").textContent = result.summary;
  } catch (e) {
    $("summary-result").textContent =
      e.message === "ai_gateway_unconfigured"
        ? "AI Gateway가 연결되지 않았습니다. 요약 결과를 임의로 생성하지 않습니다."
        : e.message;
  }
};
const initial = location.hash.slice(1);
history.replaceState(null, "", "/");
if (initial) void login(initial).catch((e) => status(e.message));
else if (proof) {
  const startingProof = proof;
  void load().catch((error) => {
    if (proof !== startingProof) return;
    if ([401, 403].includes(error.status)) {
      sessionStorage.removeItem("consultation-proof");
      proof = "";
      resetAttachments();
      status("세션이 만료되었습니다. 새 초대코드가 필요합니다.");
    } else {
      status("세션을 확인하는 중 연결이 끊겼습니다. 연결이 돌아오면 새로고침하세요.");
    }
  });
}
