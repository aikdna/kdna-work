#!/usr/bin/env node
// Injection experiment for the bounded navigation in `scripts/gui_nav.cjs` (C6 补三/补四,
// 2026-09-21).
//
// The claim the CI runs forced on us is "a navigation that stalls must either converge or fail
// with a NAMED reason". This probe makes a navigation stall on purpose — a real Chromium against a
// real local HTTP server whose route answers late — and then checks what came out. It is a
// NEGATIVE CONTROL for the fixture, not a visual assertion: nothing here looks at a product page.
//
//   1. CONVERGE   — the route answers late ONCE (3.5s) under a 1.5s per-attempt budget. The first
//                   attempt must fail, a later attempt must succeed, and the log must say so.
//   2. NAMED      — the route answers late on EVERY request. The result must be a `NavFailure`
//                   whose FIRST line names this site, the action and the url, and carries each
//                   attempt's own reason — never a bare `page.goto: Timeout …` as the headline.
//   3. TARGET     — the route answers at once but serves a page with no app root: the navigation
//                   succeeds and the TARGET STATE never arrives. That must fail through the same
//                   named path (this is the "等目标态" half, not just "did the socket answer").
//   4. BUDGET     — attempts are bounded by wall clock as well as by count: with a per-site budget
//                   under the per-attempt budget × count, the loop must stop on the budget and
//                   say which bound it hit.
//
// Usage: node scripts/gui_nav_retry_probe.cjs
// Exit:  0 when all four behave; 1 otherwise.

"use strict";

const http = require("http");
const path = require("path");

const GUI = path.join(__dirname, "..", "kdna-work", "surfaces", "gui");
const { chromium } = require(path.join(GUI, "node_modules", "playwright-core"));
const { NavFailure, navigate } = require("./gui_nav.cjs");

const ROOT_OK = '<!doctype html><meta charset="utf-8"><div data-testid="app-root">ready</div>';
const ROOT_MISSING = '<!doctype html><meta charset="utf-8"><div id="not-the-app">nope</div>';

let failures = 0;
const check = (label, ok, detail) => {
  console.log(`  ${ok ? "✓" : "✖"} ${label}${detail ? ` — ${detail}` : ""}`);
  if (!ok) failures++;
};

function startServer() {
  const state = { slowOncePending: true };
  const server = http.createServer((req, res) => {
    const send = (body, ms) => {
      setTimeout(() => {
        if (res.writableEnded || res.destroyed) return;
        res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
        res.end(body);
      }, ms);
    };
    res.on("error", () => {});
    req.on("error", () => {});
    if (req.url.startsWith("/slow-once")) {
      if (state.slowOncePending) {
        state.slowOncePending = false;
        return send(ROOT_OK, 3500);
      }
      return send(ROOT_OK, 0);
    }
    if (req.url.startsWith("/always-slow")) return send(ROOT_OK, 8000);
    if (req.url.startsWith("/no-app")) return send(ROOT_MISSING, 0);
    return send(ROOT_OK, 0);
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => resolve({ server, port: server.address().port }));
  });
}

async function main() {
  const { server, port } = await startServer();
  const base = `http://127.0.0.1:${port}`;
  const browser = await chromium.launch();
  try {
    // ── 1. a transient stall converges inside the bounds ────────────────────────────────
    console.log("\n[1] CONVERGE — the route answers late once (3.5s) under a 1.5s per-attempt budget");
    {
      const page = await browser.newPage();
      const log = [];
      const result = await navigate(page, `${base}/slow-once`, {
        label: "probe/converge",
        attemptMs: 1500,
        attempts: 3,
        siteBudgetMs: 60000,
        retryDelayMs: 100,
        log: (line) => { log.push(line); console.log(line); },
      });
      check("the bounded retry converged instead of failing", result.attempts >= 2,
        `settled on attempt ${result.attempts}`);
      check("the run says a retry was needed",
        log.some((l) => l.includes("(nav ok on retry)")), log.join(" | ").slice(0, 200));
      check("the first attempt's reason was printed",
        log.some((l) => l.includes("(nav attempt 1/3 failed)") && l.includes("probe/converge")));
      await page.close();
    }

    // ── 2. a permanent stall fails with a NAMED reason, not a bare TimeoutError ──────────
    console.log("\n[2] NAMED — the route answers late on every request");
    {
      const page = await browser.newPage();
      const log = [];
      let thrown = null;
      try {
        await navigate(page, `${base}/always-slow`, {
          label: "probe/permanent",
          attemptMs: 1500,
          attempts: 2,
          siteBudgetMs: 60000,
          retryDelayMs: 100,
          log: (line) => { log.push(line); console.log(line); },
        });
      } catch (err) {
        thrown = err;
      }
      check("it threw", !!thrown);
      check("the error is a NavFailure, not a Playwright TimeoutError",
        !!thrown && thrown.name === "NavFailure" && thrown.constructor.name === "NavFailure",
        thrown && thrown.name);
      const msg = (thrown && thrown.message) || "";
      check("the headline names the site, the action and the url",
        msg.startsWith("navigation did not reach its target state: probe/permanent — goto ") &&
        msg.includes("/always-slow"),
        msg.split(". ")[0].slice(0, 160));
      check("the headline is NOT a bare page.goto timeout",
        !msg.startsWith("page.goto") && !/^TimeoutError/.test(msg));
      check("it names the bound it hit", msg.includes("the 2-attempt bound"), msg.slice(-120));
      check("every attempt's own reason is carried as evidence",
        !!thrown && thrown.tried.length === 2 && thrown.tried.every((t) => /Timeout|Error/.test(t)),
        thrown && thrown.tried.join(" | ").slice(0, 200));
      await page.close();
    }

    // ── 3. the same path covers "loaded, but the target state never arrived" ─────────────
    console.log("\n[3] TARGET — the route answers at once but the app root never appears");
    {
      const page = await browser.newPage();
      let thrown = null;
      try {
        await navigate(page, `${base}/no-app`, {
          label: "probe/target-state",
          attemptMs: 5000,
          attempts: 2,
          siteBudgetMs: 60000,
          retryDelayMs: 100,
          readyMs: 1200,
          ready: async (p, timeout) => {
            await p.waitForSelector('[data-testid="app-root"]', { state: "attached", timeout });
          },
          log: (line) => console.log(line),
        });
      } catch (err) {
        thrown = err;
      }
      check("a missing target state fails through the same named path",
        !!thrown && thrown.name === "NavFailure" &&
        thrown.message.includes("probe/target-state") &&
        thrown.message.includes("the 2-attempt bound"),
        (thrown && thrown.message || "").split(". ")[0].slice(0, 160));
      check("the recorded reason is the readiness probe, not the socket",
        !!thrown && thrown.tried.every((t) => /waitForSelector|Timeout/i.test(t)),
        thrown && thrown.tried.join(" | ").slice(0, 200));
      await page.close();
    }

    // ── 4. the per-site wall-clock budget binds before the attempt count does ────────────
    console.log("\n[4] BUDGET — a tight per-site budget stops the loop early and says so");
    {
      const page = await browser.newPage();
      let thrown = null;
      try {
        await navigate(page, `${base}/always-slow`, {
          label: "probe/budget",
          attemptMs: 1500,
          attempts: 5,
          siteBudgetMs: 1000,
          retryDelayMs: 100,
          log: (line) => console.log(line),
        });
      } catch (err) {
        thrown = err;
      }
      check("the wall-clock budget ended the loop before the attempt bound",
        !!thrown && thrown.attempts < 5 && thrown.message.includes("per-site budget"),
        thrown && `attempts=${thrown.attempts}`);
      await page.close();
    }
  } finally {
    await browser.close();
    server.close();
  }

  console.log(
    `\n${failures ? "PROBE FAIL" : "PROBE OK"} — bounded navigation ${
      failures ? "did not behave as documented" : "converges or names the reason"
    } (${failures} failing check(s))`,
  );
  return failures ? 1 : 0;
}

main().then((code) => process.exit(code)).catch((err) => {
  console.error("PROBE FAIL", err);
  process.exit(2);
});
