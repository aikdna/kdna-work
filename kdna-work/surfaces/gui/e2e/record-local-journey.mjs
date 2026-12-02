// B1c acceptance evidence — records the REAL first-run "run locally" journey:
// fresh workspace → onboarding → local-run branch → Ollama detection → model
// (already pulled by the B1 sweep, or pulled live) → official pack activation →
// one real demo turn on the local model → "judgment is working".
//
// Outputs (JOURNEY_OUT, default docs/B1c-local-setup-evidence):
//   journey.webm        — screen recording of the whole flow
//   journey-log.json    — step timestamps (≤5-minute acceptance), demo reply,
//                         model + injection metadata
//
// Requires: a REAL backend on $JOURNEY_BACKEND (fresh workspace, empty token) and
// vite on $JOURNEY_BASE. Drives the UI by data-testid only (locale-independent).

import { chromium } from "@playwright/test";
import { mkdirSync, writeFileSync } from "node:fs";
import path from "node:path";

const BASE = process.env.JOURNEY_BASE || "http://localhost:1421";
const OUT = path.resolve(
  process.env.JOURNEY_OUT || "../../../docs/B1c-local-setup-evidence",
);
mkdirSync(OUT, { recursive: true });

const t0 = Date.now();
const log = { started_at: new Date().toISOString(), base: BASE, steps: [] };
const mark = (step, extra = {}) => {
  const at = +((Date.now() - t0) / 1000).toFixed(1);
  log.steps.push({ step, at_s: at, ...extra });
  console.log(`[+${at}s] ${step}`);
};

const browser = await chromium.launch();
const ctx = await browser.newContext({
  viewport: { width: 1280, height: 800 },
  recordVideo: { dir: OUT, size: { width: 1280, height: 800 } },
});
const page = await ctx.newPage();
// Emulate the desktop shell: onboarding auto-shows only under Tauri (App.tsx gates
// on isTauri()). The bridge degrades every invoke to null when __TAURI__ has no
// core, so the REST-driven flow runs unchanged — this IS the fresh-desktop-user path.
await page.addInitScript(() => {
  globalThis.__TAURI__ = {};
});
// Evidence instrumentation: every local-setup response body + console errors.
log.network = [];
page.on("response", async (r) => {
  if (!r.url().includes("/v1/local-setup/")) return;
  let body = "";
  try {
    body = (await r.text()).slice(0, 400);
  } catch {
    body = "(unreadable)";
  }
  log.network.push({ url: r.url().split("/v1/")[1], status: r.status(), at_s: +((Date.now() - t0) / 1000).toFixed(1), body });
});
page.on("console", (m) => {
  if (m.type() === "error") (log.console_errors ||= []).push(m.text().slice(0, 200));
});
page.on("pageerror", (e) => (log.console_errors ||= []).push(String(e).slice(0, 200)));

try {
  await page.goto(BASE);
  await page.getByTestId("onboarding").waitFor({ timeout: 60_000 });
  mark("app-opened-onboarding-visible");

  await page.getByTestId("ob-local-run").click();
  await page.getByTestId("local-setup").waitFor({ timeout: 15_000 });
  mark("local-run-branch-entered");

  // detection → model pane (real Ollama answers on localhost:11434)
  await page.getByTestId("local-model-pane").waitFor({ timeout: 60_000 });
  mark("ollama-detected-model-pane");

  const finishBtn = page.getByTestId("local-finish");
  const pullBtn = page.getByTestId("local-pull");
  if (await pullBtn.isVisible().catch(() => false)) {
    await pullBtn.click();
    await page.getByTestId("local-digest").waitFor({ timeout: 900_000 });
    const digestText = await page.getByTestId("local-digest").textContent();
    mark("model-pulled-digest-verified", { digestText });
    await page.getByTestId("local-finish").click();
  } else {
    mark("model-already-installed");
    await finishBtn.click();
  }
  await page.getByTestId("local-demo-pane").waitFor({ timeout: 60_000 });
  mark("official-pack-activated");

  await page.getByTestId("local-demo-run").click();
  await page.getByTestId("local-demo-reply").waitFor({ timeout: 600_000 });
  const reply = (await page.getByTestId("local-demo-reply").textContent() || "").trim();
  mark("judgment-working", { reply });

  await page.getByTestId("local-done").click();
  await page.waitForTimeout(1500);
  mark("journey-complete");
  log.ok = true;
} catch (err) {
  mark("journey-failed", { error: String(err) });
  try {
    await page.screenshot({ path: path.join(OUT, "failure.png") });
  } catch {
    /* best effort */
  }
  log.ok = false;
} finally {
  log.total_s = +((Date.now() - t0) / 1000).toFixed(1);
  log.acceptance_5min = log.total_s <= 300;
  await ctx.close();
  await browser.close();
  const video = await page.video();
  if (video) {
    const p = await video.path();
    log.video = path.basename(p);
    // playwright names the file with a guid; rename to a stable evidence name
    const { renameSync } = await import("node:fs");
    try {
      renameSync(p, path.join(OUT, "journey.webm"));
      log.video = "journey.webm";
    } catch {
      /* keep the generated name */
    }
  }
  writeFileSync(path.join(OUT, "journey-log.json"), JSON.stringify(log, null, 2));
  console.log(
    `\nTotal: ${log.total_s}s (acceptance ≤300s: ${log.acceptance_5min ? "PASS" : "FAIL"})`,
  );
  process.exit(log.ok && log.acceptance_5min ? 0 : 1);
}
