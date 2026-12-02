// Bounded navigation for the GUI harnesses (C6 补三 / 补四, 2026-09-21).
//
// WHY THIS MODULE EXISTS AT ALL. Two CI runs in a row died on the same line, with the same
// signature and a different section each time:
//
//   run 35572056849 (head fe5ea1e) — `HARNESS FAIL page.goto: Timeout 30000ms exceeded.`,
//     `KDNA visual failure evidence — 0 failing assertion(s)`, stack `at pinnedContext (:1697)`;
//   run 35575658077 (head 98ef129) — same text, stack
//     `at checkIconParityAndNarrowComposer (:3566)`.
//
// In both, the light/dark assertion sections before the death had reported real OKs, and the same
// build had booted the same page many times earlier in the same run. The shape is "the fixture
// could not get the page back to its target state", not "an assertion regressed" — and the
// annotations of those runs carry the cause of the load (`Failed to CreateArtifact: Artifact
// storage quota has been hit`; the runner is a shared Mac). So the repair is the FIXTURE's
// robustness, never a looser visual judgement: nothing here judges a page's looks.
//
// The contract:
//   * the per-attempt budget is UNCHANGED (30s default — no timeout is raised anywhere);
//   * a navigation that does not settle is retried, bounded twice over — `attempts` tries and a
//     `siteBudgetMs` per-site wall clock, whichever runs out first;
//   * giving up throws `NavFailure`, which NAMES the site, the action, the url, the bound that was
//     hit and every attempt's own reason — never a bare `TimeoutError`;
//   * a retry that succeeds is announced on stdout, so a run that only survived because of the
//     retry says so instead of looking like a clean one.
//
// It lives in its own module (not inside `gui_visual_check.cjs`) so that the injected-slowness
// probe in `scripts/gui_nav_retry_probe.cjs` exercises THIS code against a deliberately delayed
// route rather than a copy of it.
//
// 阶段 A 收口 补 (2026-09-21): the retry LOOP moved to `scripts/gui_bounded.cjs` so the two sibling
// harnesses can share it instead of re-implementing it — the axe audit's step and the journey's
// clicks are now bounded by the same code path this file uses for `goto`/`reload`. Everything this
// module promised before is unchanged: the same per-attempt budget (30s), the same two bounds
// (`GUI_VISUAL_NAV_ATTEMPTS` / `GUI_VISUAL_NAV_BUDGET_MS`), the same `NavFailure` (name and
// headline) and the same "a retry that worked says so" line on stdout.

"use strict";

const { NavFailure, withRetry } = require("./gui_bounded.cjs");

const DEFAULTS = {
  attempts: Math.max(1, Number(process.env.GUI_VISUAL_NAV_ATTEMPTS || 3)),
  attemptMs: Math.max(1000, Number(process.env.GUI_VISUAL_NAV_MS || 30000)),
  siteBudgetMs: Math.max(1000, Number(process.env.GUI_VISUAL_NAV_BUDGET_MS || 90000)),
  retryDelayMs: Math.max(0, Number(process.env.GUI_VISUAL_NAV_RETRY_DELAY_MS || 750)),
  readyMs: Math.max(1000, Number(process.env.GUI_VISUAL_NAV_READY_MS || 30000)),
};

/**
 * Navigate (or reload) `page` until it settles, retrying within two explicit bounds.
 *
 * @param {object} page            a Playwright page (anything with goto/reload/waitForTimeout)
 * @param {string} url             the url to report (a reload passes the page's own url)
 * @param {object} [opts]
 * @param {string} [opts.label]    what this navigation is for — the name that shows up in a failure
 * @param {"goto"|"reload"} [opts.action]
 * @param {Function} [opts.ready]  async (page, timeout) => void; the TARGET STATE. Throwing from it
 *                                 counts as a failed attempt, so "loaded but never came up" is
 *                                 retried by exactly the same bounded loop as a dead socket.
 * @returns {Promise<{attempts:number, elapsedMs:number}>}
 */
async function navigate(page, url, opts = {}) {
  const label = opts.label || "navigation";
  const action = opts.action || "goto";
  const attempts = opts.attempts ?? DEFAULTS.attempts;
  const attemptMs = opts.attemptMs ?? DEFAULTS.attemptMs;
  const siteBudgetMs = opts.siteBudgetMs ?? DEFAULTS.siteBudgetMs;
  const retryDelayMs = opts.retryDelayMs ?? DEFAULTS.retryDelayMs;
  const readyMs = opts.readyMs ?? DEFAULTS.readyMs;
  const ready = opts.ready || null;
  const log = opts.log || ((line) => console.log(line));

  return withRetry(
    label,
    async () => {
      if (action === "reload") {
        await page.reload({ waitUntil: "domcontentloaded", timeout: attemptMs });
      } else {
        await page.goto(url, { waitUntil: "domcontentloaded", timeout: attemptMs });
      }
      if (ready) await ready(page, readyMs);
    },
    {
      attempts,
      budgetMs: siteBudgetMs,
      retryDelayMs,
      tag: "nav",
      headline: "navigation did not reach its target state",
      location: `${action} ${url}`,
      errorClass: NavFailure,
      boundLabels: {
        attempts: (n) => `the ${n}-attempt bound`,
        budget: (ms) => `the ${ms}ms per-site budget`,
      },
      log,
      // The navigation's own pause went through `page.waitForTimeout` before this refactor (the
      // page has to exist for that to work at all); keep exactly that.
      sleep: (ms) => Promise.resolve(page.waitForTimeout(ms)).catch(() => {}),
    },
  ).then(({ attempts: used, elapsedMs }) => ({ attempts: used, elapsedMs }));
}

/** Navigate, then wait for the target state — the two halves of "the page is usable again". */
async function openPage(page, url, opts = {}) {
  return navigate(page, url, opts);
}

/** The same bounds for a reload, reporting the page's own url rather than guessing one. */
async function reopen(page, opts = {}) {
  let url = opts.url;
  if (!url) {
    try {
      url = page.url();
    } catch {
      url = "(unknown)";
    }
  }
  return navigate(page, url, { ...opts, action: "reload" });
}

module.exports = { DEFAULTS, NavFailure, navigate, openPage, reopen };
