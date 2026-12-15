import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { after, test } from "node:test";
import { build } from "esbuild";

const sourcePath = fileURLToPath(new URL("./api.ts", import.meta.url));
const outputDir = await mkdtemp(join(tmpdir(), "api-test-"));
const outputPath = join(outputDir, "bundle.cjs");

await build({
  entryPoints: [sourcePath],
  bundle: true,
  format: "cjs",
  platform: "node",
  outfile: outputPath,
});

const {
  searchMeetings,
  getSession,
  cancelTranscriptionJob,
  getSynthesis,
  waitForTranscriptionJob,
  waitForEnhancement,
} = createRequire(import.meta.url)(outputPath);

after(async () => {
  await rm(outputDir, { recursive: true, force: true });
});

test("meeting search keeps terms out of URLs and passes cancellation through", async () => {
  const { signal } = new AbortController();
  const originalFetch = globalThis.fetch;
  try {
    globalThis.fetch = async (url, init) => {
      assert.equal(url, "/api/sessions/search");
      assert.equal(init.method, "POST");
      assert.equal(init.cache, "no-store");
      assert.equal(init.signal, signal);
      assert.deepEqual(JSON.parse(init.body), { query: "50% off", mode: "recurring", offset: 20 });
      return { ok: true, json: async () => ({ matches: [], has_more: false }) };
    };
    assert.equal((await searchMeetings("50% off", "recurring", 20, signal)).has_more, false);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

// The client passes the opt-in through verbatim. The live call view gets its
// signals as insight rows instead (ALP-308); the post-call history panel is
// what asks for the raw rows.
test("the synthesis request carries the history opt-in it was given", async () => {
  const urls = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    urls.push(url);
    return { ok: true, status: 200, json: async () => null };
  };

  try {
    await getSynthesis("session-1", "live");
    await getSynthesis("session-1", "live", true);
  } finally {
    globalThis.fetch = originalFetch;
  }

  assert.deepEqual(urls, [
    "/api/sessions/session-1/synthesis?mode=live&include_history=false",
    "/api/sessions/session-1/synthesis?mode=live&include_history=true",
  ]);
});

test("transcription jobs poll by kind until the terminal result", async () => {
  const urls = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    urls.push(url);
    return {
      ok: true,
      status: 200,
      json: async () => ({
        job_id: "job-1",
        kind: "retranscription",
        status: urls.length === 1 ? "running" : "completed",
        model_id: "model-1",
        segments_done: urls.length,
        total_segments: 2,
        entries: 12,
        progress: urls.length * 50,
        filename: null,
        error: "",
      }),
    };
  };

  try {
    const result = await waitForTranscriptionJob(
      "session-1",
      {
        job_id: "job-1",
        kind: "retranscription",
        status: "queued",
        model_id: "model-1",
        segments_done: 0,
        total_segments: 2,
        entries: 0,
        progress: 0,
        filename: null,
        error: "",
      },
      () => {},
      0,
    );
    assert.equal(result.status, "completed");
  } finally {
    globalThis.fetch = originalFetch;
  }

  assert.deepEqual(urls, [
    "/api/sessions/session-1/retranscribe",
    "/api/sessions/session-1/retranscribe",
  ]);
});

test("audio import cancellation uses the import job endpoint", async () => {
  const calls = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    calls.push([url, options?.method]);
    return {
      ok: true,
      status: 200,
      json: async () => ({ status: "canceling" }),
    };
  };

  try {
    await cancelTranscriptionJob("session-1", "audio_import");
  } finally {
    globalThis.fetch = originalFetch;
  }

  assert.deepEqual(calls, [["/api/sessions/session-1/import/audio", "DELETE"]]);
});

test("API identifiers stay in their path segment and proxy HTML stays out of errors", async () => {
  const originalFetch = globalThis.fetch;
  let path;
  globalThis.fetch = async (url) => {
    path = url;
    return new Response("<html>private proxy diagnostics</html>", { status: 502 });
  };
  try {
    await assert.rejects(getSession("a/b?c#d"), (err) => {
      assert.match(err.message, /502/);
      assert.doesNotMatch(err.message, /html|private/);
      return true;
    });
    assert.equal(path, "/api/sessions/a%2Fb%3Fc%23d");
    globalThis.fetch = async () => Response.json({ detail: "Select a model" }, { status: 400 });
    await assert.rejects(getSession("a"), /Select a model/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("abandoning a poll cancels its timer without canceling the background job", async () => {
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (url) => { requests.push(url); throw new Error("unexpected request"); };
  try {
    const controller = new AbortController();
    const progress = [];
    const polling = [
      waitForEnhancement("s", { status: "running", run_id: "r" }, (row) => progress.push(row), controller.signal),
      waitForTranscriptionJob("s", { status: "queued" }, (row) => progress.push(row), 1000, controller.signal),
    ];
    controller.abort();
    for (const result of await Promise.allSettled(polling)) {
      assert.equal(result.status, "rejected");
      assert.equal(result.reason.name, "AbortError");
    }
    assert.equal(progress.length, 2);
    assert.deepEqual(requests, []);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("an aborted in-flight job status read never publishes its late result", async () => {
  const originalFetch = globalThis.fetch;
  const controller = new AbortController();
  const progress = [];
  globalThis.fetch = async (_url, init) => {
    assert.equal(init.signal, controller.signal);
    controller.abort();
    return { ok: true, json: async () => ({ status: "completed" }) };
  };
  try {
    const job = { kind: "audio_import", status: "running" };
    await assert.rejects(waitForTranscriptionJob("s", job, (row) => progress.push(row), 0, controller.signal),
      { name: "AbortError" });
    assert.deepEqual(progress, [job]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});
