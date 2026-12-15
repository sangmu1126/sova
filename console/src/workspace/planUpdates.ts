const breakpoint = "\n\n";
const update = /^id: ([a-f0-9]{64})\nevent: plan-update\ndata: \{\}$/;
const maximumFrame = 512;

export async function readPlanUpdates(
  response: Response,
  onFrame: (id: string | null) => void,
) {
  if (
    !response.ok ||
    response.headers.get("content-type")?.split(";", 1)[0] !==
      "text/event-stream" ||
    !response.body
  )
    throw new Error("계획 변경 알림을 확인하지 못했습니다.");

  const reader = response.body.getReader();
  const decode = new TextDecoder("utf-8", { fatal: true });
  let buffer = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      if (value.byteLength > 16384)
        throw new Error("계획 변경 알림이 등록된 크기를 넘었습니다.");
      buffer += decode.decode(value, { stream: true });
      let index: number;
      while ((index = buffer.indexOf(breakpoint)) >= 0) {
        if (index > maximumFrame)
          throw new Error("계획 변경 알림 형식을 확인하지 못했습니다.");
        const frame = buffer.slice(0, index);
        buffer = buffer.slice(index + breakpoint.length);
        const id = update.exec(frame)?.[1];
        if (id) onFrame(id);
        else if (frame === ": current") onFrame(null);
        else throw new Error("계획 변경 알림 형식을 확인하지 못했습니다.");
      }
      if (buffer.length > maximumFrame)
        throw new Error("계획 변경 알림 형식을 확인하지 못했습니다.");
    }
    if (buffer || decode.decode())
      throw new Error("계획 변경 알림이 중간에 끊겼습니다.");
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

export function waitForUpdatesRetry(signal: AbortSignal, delay: number) {
  return new Promise<void>((resolve) => {
    const postpone = setTimeout(finish, delay);
    function finish() {
      clearTimeout(postpone);
      signal.removeEventListener("abort", finish);
      resolve();
    }
    if (signal.aborted) finish();
    else signal.addEventListener("abort", finish, { once: true });
  });
}
