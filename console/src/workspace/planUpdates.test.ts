import { expect, it } from "vitest";
import { readPlanUpdates, waitForUpdatesRetry } from "./planUpdates";

function stream(chunks: string[], mime = "text/event-stream; charset=utf-8") {
  return new Response(
    new ReadableStream({
      start(controller) {
        for (const chunk of chunks)
          controller.enqueue(new TextEncoder().encode(chunk));
        controller.close();
      },
    }),
    { headers: { "Content-Type": mime } },
  );
}

it("reads split frames in order and treats heartbeats as transport updates", async () => {
  const id = "a".repeat(64);
  const seen: (string | null)[] = [];
  await readPlanUpdates(
    stream([
      `: current\n\nid: ${id.slice(0, 24)}`,
      `${id.slice(24)}\nevent: plan-up`,
      "date\ndata: {}\n",
      "\n",
    ]),
    (value) => seen.push(value),
  );
  expect(seen).toEqual([null, id]);
});

it("refuses state payloads, unsupported content and incomplete or unbounded frames", async () => {
  const id = "b".repeat(64);
  for (const response of [
    stream([": current\n"]),
    stream(["x".repeat(513)]),
    stream([`id: ${id}\nevent: plan-update\ndata: {"state":"PASS"}\n\n`]),
    stream([": current\n\n"], "text/html"),
  ]) {
    const seen: unknown[] = [];
    await expect(
      readPlanUpdates(response, (value) => seen.push(value)),
    ).rejects.toThrow();
    expect(seen).toEqual([]);
  }
});

it("cancels a pending retry as soon as the operator leaves the plan", async () => {
  const controller = new AbortController();
  const delayed = waitForUpdatesRetry(controller.signal, 4000);
  controller.abort();
  await delayed;
});
