import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

test("the stop wait is bounded by silence, not by total drain length", () => {
  const hook = readFileSync(new URL("./useWebSocket.ts", import.meta.url), "utf8");

  // Every message rearms the deadline, so a drain that legitimately runs for
  // minutes survives as long as progress or heartbeats keep arriving (ALP-171).
  assert.match(hook, /armStopDeadline\(\);\s*\n\s*if \(msg\.type === "status"/);
  // The old failure mode: one fixed timer armed at send time and never reset.
  assert.doesNotMatch(hook, /setTimeout\(\(\) => resolveStop\(false\), 180000\)/);
});

test("a silent backend is reported as still processing, not as a lost connection", async () => {
  const hook = readFileSync(new URL("./useWebSocket.ts", import.meta.url), "utf8");

  // Silence and a closed socket are different answers: only the latter means
  // the recording may actually be gone.
  assert.match(hook, /resolveStop\("still_processing"\)/);
  assert.match(hook, /resolveStop\("disconnected"\)/);
  assert.match(hook, /export type StopOutcome =/);
});

test("the end-call caller distinguishes the three stop outcomes", () => {
  const app = readFileSync(new URL("../App.tsx", import.meta.url), "utf8");

  assert.match(app, /stopOutcome === "completed"/);
  // Silence hands off to a poller instead of the unconfirmed/resume path.
  assert.match(app, /stopOutcome === "still_processing"/);
  assert.match(app, /pollSessionCompletion\(activeSessionId\)/);
  assert.match(app, /backgroundPostProcessing/);
});

test("partial captions stay bounded and subscribers see the final clear", async () => {
  const { createInterimTranscript } = await import("../lib/interimTranscript.ts");
  const preview = createInterimTranscript();
  let calls = 0;
  const unsubscribe = preview.subscribe(() => { calls++; });
  for (let i = 0; i < 1000; i++) preview.append("word ");
  preview.append("end");
  const current = preview.getSnapshot();
  assert.equal(current.text.length, 500);
  assert.ok(current.text.endsWith("end"));
  assert.equal(current.interim, true);
  preview.clear();
  assert.equal(preview.getSnapshot(), null);
  assert.equal(calls, 1002);
  unsubscribe();
  preview.append("new session");
  assert.equal(calls, 1002);
});

test("hidden tabs suspend polling and a disabled response ends it", async () => {
  const { startVisiblePolling, stableStatus } = await import("./visiblePolling.ts");
  const timers = new Set();
  const page = new EventTarget();
  page.hidden = true;
  globalThis.document = page;
  globalThis.window = {
    setTimeout(callback) { timers.add(callback); return callback; },
    clearTimeout(callback) { timers.delete(callback); },
  };
  let calls = 0;
  const stop = startVisiblePolling(async () => ++calls === 1 ? 1000 : null);
  const show = async (hidden) => {
    page.hidden = hidden;
    page.dispatchEvent(new Event("visibilitychange"));
    await Promise.resolve();
  };
  try {
    assert.equal(calls, 0);
    await show(false);
    assert.equal(timers.size, 1);
    await show(true);
    assert.equal(timers.size, 0);
    await show(false);
    assert.equal(timers.size, 0);
    await show(true);
    await show(false);
    assert.equal(calls, 2);
    const status = { downloads: [{ state: "ready" }] };
    assert.equal(stableStatus(status, structuredClone(status)), status);
    assert.notEqual(stableStatus(status, { downloads: [] }), status);
  } finally {
    stop();
    delete globalThis.window;
    delete globalThis.document;
  }
});
