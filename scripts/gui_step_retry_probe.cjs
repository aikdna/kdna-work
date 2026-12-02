#!/usr/bin/env node
// Injection experiment for the shared bounded step wait in `scripts/gui_bounded.cjs`
// (阶段 A 收口 补, 2026-09-21).
//
// The claim CI run 35584783085 forced on us is "a LOCATOR that arrives late must either be waited
// out and announced, or fail with a NAMED reason that says which locator never came". The axe
// audit's dark run died with `[FAIL] dark/06c-connectors-email-wizard: TimeoutError:
// locator.waitFor: Timeout 8000ms exceeded.` — the bare error, no locator, no attempt — so this
// probe makes a locator genuinely late in front of a real Chromium and checks what comes out
// through the SAME `withRetry` the three harnesses call:
//
//   1. LATE      — the element is inserted 1.8s after the document, under a 1s per-attempt locator
//                  budget. The first attempt must fail, a later one must settle, and the log must
//                  say `settled on attempt N`. The per-attempt budget is NOT raised by the retry.
//   2. NAMED     — the element never arrives. The failure must be a `StepFailure` whose reason
//                  names the LOCATOR (`waiting for locator('#never')`) and each attempt — never a
//                  bare `TimeoutError` as the headline.
//   3. BUDGET    — the wall-clock bound ends the loop before the attempt count does, and says so.
//   4. ONE COPY  — the three real harnesses all go through this one module (a static parity check,
//                  so the two runtime cases above are about the code the gates actually run).
//
// Usage: node scripts/gui_step_retry_probe.cjs
// Exit:  0 when all four behave; 1 otherwise.

"use strict";

const fs = require("fs");
const http = require("http");
const path = require("path");

const GUI = path.join(__dirname, "..", "kdna-work", "surfaces", "gui");
const { chromium } = require(path.join(GUI, "node_modules", "playwright-core"));
const { StepFailure, withRetry } = require("./gui_bounded.cjs");

let failures = 0;
const check = (label, ok, detail) => {
  console.log(`  ${ok ? "✓" : "✖"} ${label}${detail ? ` — ${detail}` : ""}`);
  if (!ok) failures++;
};

// The page inserts the element the harness waits for AFTER `?ms=`, which is the slow-backend shape
// that turned into a bare TimeoutError on CI — a real DOM that is late, not a stub.
function pageFor(ms) {
  const late = ms
    ? `<script>setTimeout(() => { const d = document.createElement("div"); d.id = "late";
        d.textContent = "here"; document.body.appendChild(d); }, ${ms});</script>`
    : "";
  return `<!doctype html><meta charset="utf-8"><div id="app">ready</div>${late}`;
}

function startServer() {
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, "http://127.0.0.1");
    const ms = Number(url.searchParams.get("ms") || 0);
    res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
    res.end(pageFor(ms));
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => resolve({ server, port: server.address().port }));
  });
}

/** Exactly what a harness step does: wait for ITS element under its own budget, then act. */
const waitForLate = (page, selector, perAttemptMs) => async () => {
  await page.locator(selector).waitFor({ state: "visible", timeout: perAttemptMs });
  return page.locator(selector).isVisible();
};

async function main() {
  const { server, port } = await startServer();
  const base = `http://127.0.0.1:${port}`;
  const browser = await chromium.launch();
  try {
    // ── 1. a locator that arrives late is waited out and announced ──────────────────────
    console.log("\n[1] LATE — the element is inserted 1.8s in, under a 1s per-attempt budget");
    {
      const page = await browser.newPage();
      await page.goto(`${base}/late?ms=1800`, { waitUntil: "domcontentloaded" });
      const log = [];
      const result = await withRetry("probe/late-locator", waitForLate(page, "#late", 1000), {
        attempts: 3,
        budgetMs: 60000,
        retryDelayMs: 100,
        tag: "step",
        log: (line) => { log.push(line); console.log(line); },
      });
      check("the bounded wait converged instead of failing", result.attempts >= 2,
        `settled on attempt ${result.attempts}`);
      check("the run says a retry was needed (settled on attempt N)",
        log.some((l) => l.includes("settled on attempt")),
        log.filter((l) => l.includes("settled on attempt")).join(" | "));
      check("the first attempt's reason names the locator, not just 'TimeoutError'",
        log.some((l) => l.includes("(step attempt 1/3 failed)") && l.includes("waiting for locator('#late')")),
        log[0]);
      check("the per-attempt budget was NOT raised by the retry",
        log.some((l) => l.includes("Timeout 1000ms exceeded")), log[0]);
      await page.close();
    }

    // ── 2. a locator that never arrives fails with a NAMED reason ────────────────────────
    console.log("\n[2] NAMED — the element never arrives");
    {
      const page = await browser.newPage();
      await page.goto(`${base}/late?ms=0`, { waitUntil: "domcontentloaded" });
      const log = [];
      let thrown = null;
      try {
        await withRetry("probe/never", waitForLate(page, "#never", 800), {
          attempts: 2,
          budgetMs: 60000,
          retryDelayMs: 50,
          tag: "step",
          log: (line) => { log.push(line); console.log(line); },
        });
      } catch (err) {
        thrown = err;
      }
      check("it threw", !!thrown);
      check("the error is a StepFailure, not a Playwright TimeoutError",
        !!thrown && thrown.name === "StepFailure" && thrown.constructor.name === "StepFailure",
        thrown && thrown.name);
      const msg = (thrown && thrown.message) || "";
      check("the headline names the step and the bound it hit",
        msg.startsWith("step did not settle: probe/never; gave up on the 2-attempt bound"),
        msg.split(". ")[0].slice(0, 150));
      check("the headline is NOT a bare locator.waitFor timeout",
        !/^locator\.waitFor/.test(msg) && !/^TimeoutError/.test(msg));
      check("each attempt's reason names the LOCATOR that never came",
        !!thrown && thrown.tried.length === 2 &&
          thrown.tried.every((t) => t.includes("waiting for locator('#never')")),
        thrown && thrown.tried.join(" | ").slice(0, 200));
      await page.close();
    }

    // ── 3. the wall-clock bound ends the loop before the attempt count does ──────────────
    console.log("\n[3] BUDGET — a tight total budget stops the loop early and says so");
    {
      const page = await browser.newPage();
      await page.goto(`${base}/late?ms=0`, { waitUntil: "domcontentloaded" });
      let thrown = null;
      try {
        await withRetry("probe/budget", waitForLate(page, "#never", 900), {
          attempts: 5,
          budgetMs: 1000,
          retryDelayMs: 50,
          tag: "step",
          log: (line) => console.log(line),
        });
      } catch (err) {
        thrown = err;
      }
      check("the wall-clock budget ended the loop before the attempt bound",
        !!thrown && thrown.attempts < 5 && thrown.message.includes("total budget"),
        thrown && `attempts=${thrown.attempts}`);
      await page.close();
    }

    // ── 4. one shared loop, not three copies ────────────────────────────────────────────
    console.log("\n[4] ONE COPY — the three harnesses run this module's loop");
    {
      const read = (rel) => fs.readFileSync(path.join(__dirname, rel), "utf8");
      const axe = read("gui_axe_audit.cjs");
      const journey = read("gui_journey_check.cjs");
      const nav = read("gui_nav.cjs");
      check("the axe audit uses the shared bounded step wait",
        /require\("\.\/gui_bounded\.cjs"\)/.test(axe) && /withRetry\(/.test(axe));
      check("the journey uses the shared bounded step wait",
        /require\("\.\/gui_bounded\.cjs"\)/.test(journey) && /withRetry\(/.test(journey));
      check("the visual harness navigates through the same module (via gui_nav.cjs)",
        /require\("\.\/gui_bounded\.cjs"\)/.test(nav) && /withRetry\(/.test(nav));
      check("no harness re-implements the loop",
        [axe, journey, nav].every((text) => !/for \(let attempt = 1;/.test(text)));
    }
  } finally {
    await browser.close();
    server.close();
  }

  console.log(
    `\n${failures ? "PROBE FAIL" : "PROBE OK"} — bounded step waits ${
      failures ? "did not behave as documented" : "converge or name the locator that never came"
    } (${failures} failing check(s))`,
  );
  return failures ? 1 : 0;
}

main().then((code) => process.exit(code)).catch((err) => {
  console.error("PROBE FAIL", err);
  process.exit(2);
});
