// After npm run build, run node scripts/test-review-paging.mjs [path to playwright].
// All inputs and responses are synthetic. The page cannot reach a running API.
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const { chromium } = createRequire(import.meta.url)(process.argv[2] || "playwright");
const assets = new URL("../dist/assets/", import.meta.url);
const css = readFileSync(new URL(readdirSync(assets).find(file => file.endsWith(".css")), assets), "utf8");
const bundle = await build({
  stdin: {
    contents: `
      import React, { useState } from "react";
      import { createRoot } from "react-dom/client";
      import { ConfirmProvider } from "./ConfirmProvider";
      import PostCallView from "./PostCall/PostCallView";
      import AdminPanel from "./AdminPanel";
      import KnowledgeManager from "./KnowledgeManager";
      import OfferingsManager from "./OfferingsManager";
      import { useSession } from "../hooks/useSession";
      import { useQuestionEdits } from "../hooks/useQuestionEdits";
      import "../i18n";

      const make = (count, create) => Array.from({ length: count }, (_, i) => create(i));
      const time = "2026-09-10T00:00:00Z";
      const session = { id: "a", name: "Library", state: "completed", started_at: time, ended_at: time };
      const speakers = [{ id: "s", name: "Reader", color: "#125645" }];
      const transcripts = make(3000, i => ({ id: "t"+i, speaker_id: "s", text: "Speech "+i, timestamp: time }));
      const questions = make(1300, i => ({
        id: "q"+i, question: "Question "+i, item_type: i < 100 ? "observation" : "question",
        speaker_id: "s", created_at: time, starred: false, vote: 0, dismissed: i >= 1200,
      }));
      const fixtures = {
        "/models": [{ id: "local", name: "Local", provider: "Local", supports_text: true }],
        "/models/pricing": { models: {} },
        "/chat": { reply: "**Answer** ![blocked](https://example.invalid/image)" },
        "/privacy": { local_only: false, impact: { disabled: [], enabled: [] } },
        "/pii-shield": { settings: { enabled: false } },
        "/knowledge": [{ id: "k", name: "Catalog", source_type: "collection", active: true, record_count: 121 }],
        "/knowledge/k/records": make(121, i => ({ id: String(i), title: "Record "+i, body: "Body" })),
        "/offerings": make(121, i => ({ id: String(i), product_name: "Item "+i, vendor: "V", description: "", use_cases: "" })),
        "/sessions/a": session, "/sessions/b": { ...session, id: "b", name: "Other" },
        "/sessions/a/questions": [questions[0]], "/sessions/b/questions": [questions[1]],
      };
      window.reads = [];
      window.writes = [];
      window.stale = [];
      window.failures = 0;
      window.fetch = async (url, options) => {
        const path = url.split("?")[0].slice(4);
        const respond = value => new Response(JSON.stringify(value));
        if (options.method === "PATCH") return new Promise((resolve, reject) => {
          window.writes.push(ok => ok ? resolve(respond(JSON.parse(options.body))) : reject(new Error("offline")));
        });
        window.reads.push(path);
        if (window.hold === path) return new Promise(resolve => {
          // Simulate a transport completing successfully after cancellation.
          window.stale.push({ signal: options.signal, release: () => resolve(respond([questions[2]])) });
        });
        return respond(fixtures[path] ?? []);
      };
      function HookProbe({ id }) {
        const state = useSession(id);
        const [live, setLive] = useState([]);
        const actions = useQuestionEdits(id, state.scope, state.questions, state.patchQuestion,
          setLive, () => window.failures++);
        window.actions = actions;
        window.reloadRows = state.refreshQuestions;
        const row = actions.allQuestions[0];
        return <output>{state.session?.id + "/" + row?.id + "/" + row?.starred + "/" + row?.vote}</output>;
      }
      const root = createRoot(document.getElementById("root"));
      window.show = (screen, id) => root.render(<ConfirmProvider>
        {screen === "review" && <PostCallView session={session} searchSource={{ kind: id[0] === "t" ? "transcript" : "question", id }}
          transcripts={transcripts} questions={questions} speakers={speakers} documents={[]} directives={[]} segments={[]} />}
        {screen === "admin" && <AdminPanel activeTab={id} desktopUpdate={{status:{enabled:false}}} />}
        {screen === "knowledge" && <KnowledgeManager />}
        {screen === "offerings" && <OfferingsManager />}
        {screen === "hooks" && <HookProbe id={id} />}
      </ConfirmProvider>);
    `,
    resolveDir: fileURLToPath(new URL("../src/components/", import.meta.url)),
    loader: "tsx",
  },
  bundle: true, write: false, format: "iife", platform: "browser", jsx: "automatic",
  define: { "process.env.NODE_ENV": '"production"' },
});

const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROME_PATH || undefined });
try {
  const page = await browser.newPage({ viewport: { width: 1024, height: 760 } });
  page.setDefaultTimeout(4500);
  const errors = [];
  page.on("pageerror", error => { errors.push(error.message); console.error(error.message); });
  await page.route("**/*", route => route.abort());
  await page.setContent(`<html><head><style>${css}</style></head><body><div id="root"></div></body></html>`);
  await page.addScriptTag({ content: bundle.outputFiles[0].text });
  const show = (screen, id) => page.evaluate(args => window.show(...args), [screen, id]);
  const rows = page.locator('[id^="meeting-result-"]:not(#meeting-result-a)');
  const button = name => page.getByRole("button", { name, exact: true });
  const reads = path => page.evaluate(p => window.reads.filter(s => s === p).length, path);
  for (const id of ["t2999", "q1060", "q1299", "t2050"]) {
    await show("review", id);
    await page.waitForSelector("#meeting-result-" + id + ":focus");
    assert.equal(await rows.count(), id === "q1299" ? 60 : 40);
  }
  await button("First").click();
  await page.waitForSelector("#meeting-result-t0");
  await button("Next").click();
  await page.waitForSelector("#meeting-result-t40");
  assert.equal(await reads("/models"), 0, "no audio model lookup without recordings");
  await page.locator("#post-call-tab-chat").click();
  const input = page.locator("#post-call-panel-chat input").last();
  await input.fill("What happened?");
  await input.press("Enter");
  await page.waitForSelector(".chat-markdown strong");
  await input.pressSequentially("New question");
  assert.equal(await page.locator(".chat-markdown img").count(), 0);
  await page.locator("#post-call-tab-transcript").click();
  await page.locator("#post-call-tab-chat").click();
  await page.waitForSelector(".chat-markdown strong");
  for (const path of ["/models", "/sessions", "/agents"]) assert.equal(await reads(path), 1);
  console.log("PASS: deep links, grouped and dismissed insights, transcript paging and chat reuse");

  for (const screen of ["knowledge", "offerings"]) {
    await show(screen);
    const prefix = screen === "knowledge" ? "Record " : "Item ";
    await page.getByText(prefix + "0", { exact: true }).first().waitFor();
    assert.equal(await page.locator("tbody tr").count(), 40);
    await button("Last").click();
    await page.getByText(prefix + "120", { exact: true }).first().waitFor();
    assert.equal(await page.locator("tbody tr").count(), 1);
  }
  await page.evaluate(() => { window.reads = []; });
  await show("admin", "agents");
  await page.waitForFunction(() => window.reads.includes("/knowledge"));
  assert.deepEqual(await page.evaluate(() => window.reads.slice().sort()),
    ["/agents", "/knowledge", "/meta", "/models", "/pii-shield", "/privacy"]);
  await show("admin", "about");
  await page.waitForFunction(() => window.reads.includes("/meta/release-notes"));
  assert.equal(await reads("/models"), 1);
  assert.equal(await reads("/pii-shield"), 1);
  console.log("PASS: management tables and six initial Admin requests without duplicate models or shield reads");

  const output = text => page.waitForFunction(text => document.querySelector("output")?.textContent === text, text);
  await show("hooks", "a");
  await output("a/q0/false/0");
  await page.evaluate(() => {
    window.hold = "/sessions/a/questions";
    window.old = window.reloadRows;
    void window.old();
  });
  await show("hooks", "b");
  await output("b/q1/false/0");
  await page.evaluate(() => { window.hold = ""; });
  await show("hooks", "a");
  await output("a/q0/false/0");
  const count = await reads("/sessions/a/questions");
  assert.equal(await page.evaluate(async () => {
    await window.old();
    window.stale[0].release();
    return window.stale[0].signal.aborted;
  }), true);
  await page.evaluate(() => {
    void window.actions.handleStarQuestion("q0", true);
    void window.actions.handleVoteQuestion("q0", 1);
  });
  await output("a/q0/true/1");
  assert.equal(await page.evaluate(() => window.writes.length), 1);
  await page.evaluate(() => window.writes.shift()(true));
  await page.waitForFunction(() => window.writes.length === 1);
  await page.evaluate(() => window.writes.shift()(false));
  await output("a/q0/true/0");
  assert.equal(await page.evaluate(() => window.failures), 1);
  assert.equal(await reads("/sessions/a/questions"), count);
  assert.deepEqual(errors, []);
  console.log("PASS: A to B to A navigation, late reads, serialized edits, rollback and no full-list refetch");
} finally {
  await browser.close();
}
