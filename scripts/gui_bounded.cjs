#!/usr/bin/env node
// Bounded waits for the GUI harnesses (阶段 A 收口 补, 2026-09-21).
//
// WHY THIS MODULE EXISTS. The visual harness's NAVIGATION got a bounded retry in C6 补三/补四
// (`scripts/gui_nav.cjs`), and the next CI run proved both the repair and its limit. Run
// 35584783085 (head d935ac2) came back with the visual gate GREEN — the navigation retry had done
// its job — and two reds, one of which was the SAME failure shape, still live in the two sibling
// harnesses that the previous unit had registered as NOT MIGRATED:
//
//   job visual → step `Accessibility audit (axe-core)`:
//     ✔ 06c-connectors-email-wizard ran: 2 fields asked, servers detected …   ← light theme, fine
//     [FAIL] dark/06c-connectors-email-wizard: TimeoutError: locator.waitFor: Timeout 8000ms exceeded.
//
// Same build, same step: the light theme passed and the dark one could not get the page to the
// state the step asserts — and the log named neither the locator nor the attempt. So the loop that
// `gui_nav.cjs` used for navigation is now THIS file's loop, and it is applied to the STEP as well:
//
//   * the per-attempt budget is UNCHANGED everywhere — a step's own 8s wait stays 8s, the
//     navigation's 30s stays 30s; this module never raises a timeout;
//   * a navigation/wait that does not settle is retried, bounded twice over — `attempts` tries and
//     a wall-clock `budgetMs`, whichever runs out first;
//   * giving up throws a NAMED failure (`NavFailure` for a navigation, `StepFailure` for a step)
//     that carries every attempt's own reason — including the locator that was waited for — never a
//     bare `TimeoutError` as the headline;
//   * a retry that succeeds says so on stdout (`… settled on attempt N`), so a run that only
//     survived because of a retry never reads as a clean one.
//
// It lives in its own module so the injected-slowness probes drive THIS code rather than a copy of
// it: `scripts/gui_nav_retry_probe.cjs` (a navigation that answers late) and
// `scripts/gui_step_retry_probe.cjs` (a LOCATOR that arrives late). One loop, three harnesses
// (`gui_visual_check.cjs` via `gui_nav.cjs`, `gui_axe_audit.cjs`, `gui_journey_check.cjs`).

"use strict";

const DEFAULTS = {
  attempts: Math.max(1, Number(process.env.GUI_BOUNDED_ATTEMPTS || 3)),
  budgetMs: Math.max(1000, Number(process.env.GUI_BOUNDED_BUDGET_MS || 90000)),
  retryDelayMs: Math.max(0, Number(process.env.GUI_BOUNDED_RETRY_DELAY_MS || 750)),
};

class BoundedFailure extends Error {
  constructor(message, info) {
    super(message);
    this.name = "BoundedFailure";
    Object.assign(this, info);
  }
}

/** A navigation that did not reach its target state inside its bounds. */
class NavFailure extends BoundedFailure {
  constructor(message, info) {
    super(message, info);
    this.name = "NavFailure";
  }
}

/** A harness step — or one of its waits — that did not settle inside its bounds. */
class StepFailure extends BoundedFailure {
  constructor(message, info) {
    super(message, info);
    this.name = "StepFailure";
  }
}

/** A click that did not land inside its bounds (C6 补七). */
class ClickFailure extends BoundedFailure {
  constructor(message, info) {
    super(message, info);
    this.name = "ClickFailure";
  }
}

/** One line that names what actually failed — for a Playwright timeout, WHICH locator waited. */
const ANSI = /\u001b\[[0-9;]*m/g;

function reasonOf(err) {
  // Playwright paints its call log with ANSI escapes even when the log is a file (the `locator(…)`
  // line this function exists to recover arrives as `\u001b[2m  - waiting for …\u001b[22m`), so the
  // colour codes come off before anything is parsed.
  const message = String((err && err.message) || err || "").replace(ANSI, "");
  const lines = message
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
  const name = (err && err.name) || "Error";
  const head = lines[0] || name;
  // Playwright puts the subject in the call log (`- waiting for locator('…') to be visible`) and
  // leaves the first line as a bare `locator.waitFor: Timeout 8000ms exceeded.` — carrying both is
  // what turns "[FAIL] dark/06c-…: TimeoutError" into a line a reader can act on.
  // Playwright writes the call log as `  - waiting for locator('…') to be visible`; the `- ` is
  // stripped so the reason reads as a sentence.
  const waiting = (lines.find((l) => l.replace(/^- /, "").startsWith("waiting for ")) || "").replace(/^- /, "");
  const detail = waiting && !head.includes(waiting) ? ` — ${waiting}` : "";
  return `${name}: ${head}${detail}`.slice(0, 400);
}

/**
 * Run `action` until it settles, retrying within two explicit bounds.
 *
 * @param {string} label               what this run is for — the name in every line and in the failure
 * @param {Function} action            async () => any; the unit that must settle (one navigation, one step)
 * @param {object} [opts]
 * @param {number} [opts.attempts]     how many times `action` may run in total
 * @param {number} [opts.budgetMs]     wall-clock ceiling for the whole run, checked between attempts
 * @param {number} [opts.retryDelayMs] pause between attempts
 * @param {string} [opts.tag]          short tag for the log lines ("nav" / "step")
 * @param {string} [opts.headline]     what the failure says did not settle
 * @param {string} [opts.location]     extra coordinates for the log/failure (e.g. "goto <url>")
 * @param {Function} [opts.errorClass] which named failure to throw (NavFailure / StepFailure)
 * @param {object} [opts.boundLabels]  how the two bounds are named in the failure
 * @param {Function} [opts.log]        sink for the per-attempt lines
 * @param {Function} [opts.sleep]      injectable pause (the probes can drive the clock directly)
 * @returns {Promise<{value:any, attempts:number, elapsedMs:number}>}
 */
async function withRetry(label, action, opts = {}) {
  const attempts = opts.attempts ?? DEFAULTS.attempts;
  const budgetMs = opts.budgetMs ?? DEFAULTS.budgetMs;
  const retryDelayMs = opts.retryDelayMs ?? DEFAULTS.retryDelayMs;
  const tag = opts.tag || "step";
  const headline = opts.headline || `${tag} did not settle`;
  const location = opts.location || "";
  const Failure = opts.errorClass || StepFailure;
  const bounds = opts.boundLabels || {
    attempts: (n) => `the ${n}-attempt bound`,
    budget: (ms) => `the ${ms}ms total budget`,
  };
  const log = opts.log || ((line) => console.log(line));
  const sleep = opts.sleep || ((ms) => new Promise((r) => setTimeout(r, ms)));
  const where = location ? `${label} — ${location}` : label;

  const started = Date.now();
  const tried = [];
  for (let attempt = 1; ; attempt++) {
    const attemptStart = Date.now();
    try {
      const value = await action({ attempt, attempts });
      if (attempt > 1) {
        log(`  (${tag} ok on retry) ${where}: settled on attempt ${attempt}/${attempts}`);
      }
      return { value, attempts: attempt, elapsedMs: Date.now() - started };
    } catch (err) {
      const reason = reasonOf(err);
      const spent = Date.now() - attemptStart;
      tried.push(`#${attempt} after ${spent}ms — ${reason}`);
      log(`  (${tag} attempt ${attempt}/${attempts} failed) ${where}: ${reason}`);
      const overBudget = Date.now() - started >= budgetMs;
      if (attempt >= attempts || overBudget) {
        const why = attempt >= attempts ? bounds.attempts(attempts) : bounds.budget(budgetMs);
        throw new Failure(
          `${headline}: ${where}; gave up on ${why} after ${attempt} bounded attempt(s) / ` +
            `${Date.now() - started}ms. Each attempt's own reason: ${tried.join(" | ")}`,
          {
            label,
            location,
            attempts: attempt,
            budgetMs,
            tried,
            elapsedMs: Date.now() - started,
          },
        );
      }
      if (retryDelayMs) await sleep(retryDelayMs);
    }
  }
}

// ── The bounded, NAMED click (C6 补七, 2026-09-21) ───────────────────────────────────────────────
//
// WHY. Run 35602199724's visual gate came back with ONE red assertion, and it was a click:
//
//   ✖ light [D29-D31]: the 更新中心 row could not be clicked
//
// Same run: `THEME dark new task + notify menu + update centre (D29/D30/D31): OK` — the same code
// path, the other theme, green. 0 harness failures. The next run (3c10732) was green in BOTH themes,
// and the section replays green locally (see `scripts/gui_update_centre_row_probe.cjs`). So the red
// was not a product regression — it was an interaction that did not land inside its ONE 5s attempt,
// reported with no reason and no retry. That is the same shape 补三/补四/补五 already named for
// navigation and step waits; a click is the third kind of wait this harness makes, and it kept the
// old shape. This is that shape closed:
//
//   * the per-attempt budget is UNCHANGED (the visual harness's own 5s click budget);
//   * a click that does not land is retried, bounded twice over — attempts and a wall clock;
//   * giving up throws `ClickFailure` carrying Playwright's OWN complaint (the actionability line,
//     the `… intercepts pointer events` element) plus what the pointer would really have hit;
//   * success on a later attempt is announced, so a run that only survived on a retry says so.
//
// It is about the FIXTURE's aim, never about the judgement: what the sections assert (this row must
// be clickable, and it must open the update centre) is untouched, and a genuinely unclickable row
// still fails — with a name instead of `could not be clicked`.
const CLICK_DEFAULTS = {
  attemptMs: Math.max(1000, Number(process.env.GUI_BOUNDED_CLICK_MS || 5000)),
  attempts: Math.max(1, Number(process.env.GUI_BOUNDED_CLICK_ATTEMPTS || 3)),
  budgetMs: Math.max(1000, Number(process.env.GUI_BOUNDED_CLICK_BUDGET_MS || 20000)),
  retryDelayMs: Math.max(0, Number(process.env.GUI_BOUNDED_CLICK_RETRY_DELAY_MS || 400)),
};

/** One line that names WHY a click did not land — Playwright's own words, including what ate it. */
function clickReasonOf(err) {
  const message = String((err && err.message) || err || "").replace(ANSI, "");
  const lines = message
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
  const name = (err && err.name) || "Error";
  const head = lines[0] || name;
  const bare = (l) => (l || "").replace(/^- /, "");
  const clip = (l) => l.replace(/<[^>]{90,}/g, (m) => `${m.slice(0, 70)}…`);
  const parts = [];
  const waiting = bare(lines.find((l) => bare(l).startsWith("waiting for ")));
  if (waiting && !head.includes(waiting)) parts.push(clip(waiting));
  // "…subtree intercepts pointer events" is the line that answers "something ate the click", and it
  // carries the intercepting element's opening tag. It is the one line that was missing on CI.
  const intercepted = lines.find((l) => /intercepts pointer events|subtree intercepts/.test(l));
  if (intercepted) parts.push(clip(bare(intercepted)));
  const actionability = lines.find((l) =>
    /element is not stable|detached from the DOM|outside of the viewport|does not receive pointer events|element is not visible|element is not enabled|hidden/.test(l),
  );
  if (actionability && actionability !== intercepted) parts.push(clip(bare(actionability)));
  return `${name}: ${head}${parts.length ? ` — ${parts.join(" — ")}` : ""}`.slice(0, 400);
}

/**
 * What the click WOULD have hit, read from the page itself — the second half of "name the reason".
 *
 * @returns {Promise<string|null>} a one-line description, or null when the page could not answer.
 */
async function pointerEvidence(page, selector) {
  return page
    .evaluate((s) => {
      const describe = (n) => {
        if (!n) return "(nothing)";
        const t = n.getAttribute && n.getAttribute("data-testid");
        const cls =
          typeof n.className === "string" && n.className
            ? `.${n.className.split(/\s+/).slice(0, 3).join(".")}`
            : "";
        return `${n.tagName.toLowerCase()}${t ? `[data-testid="${t}"]` : ""}${cls}`;
      };
      const nodes = document.querySelectorAll(s);
      const el = nodes[0];
      const box = el ? el.getBoundingClientRect() : null;
      if (!el || !box || !box.width || !box.height) {
        return `${nodes.length} match(es)${box ? `, box ${Math.round(box.width)}x${Math.round(box.height)}` : ""}`;
      }
      const cx = box.x + box.width / 2;
      const cy = box.y + box.height / 2;
      const hit = document.elementFromPoint(cx, cy);
      const over = [];
      for (const n of document.querySelectorAll("body *")) {
        const cs = getComputedStyle(n);
        if (cs.position !== "fixed" && cs.position !== "absolute") continue;
        const z = Number(cs.zIndex);
        if (!Number.isFinite(z) || z < 20 || cs.visibility === "hidden") continue;
        const b = n.getBoundingClientRect();
        if (b.width < 40 || b.height < 20) continue;
        if (!(cx >= b.left && cx <= b.right && cy >= b.top && cy <= b.bottom)) continue;
        over.push(`${describe(n)}{z:${z},pe:${cs.pointerEvents}}`);
      }
      return (
        `box [${Math.round(box.x)},${Math.round(box.y)},${Math.round(box.width)},${Math.round(box.height)}] · ` +
        `at the point ${describe(hit)}${hit && (hit === el || el.contains(hit)) ? " (the target itself)" : " — NOT the target"}` +
        `${over.length ? ` · high-z boxes over the point: ${over.join(", ")}` : ""}`
      );
    }, selector)
    .catch((e) => `(the page could not answer: ${String(e).slice(0, 80)})`);
}

/**
 * Click `selector` until it lands, retrying within two explicit bounds, and NAME the failure.
 *
 * @param {object} page         a Playwright page
 * @param {string} selector     what to click
 * @param {string} [label]      what the caller calls it (the name in every line and the failure)
 * @param {object} [opts]       { attemptMs, attempts, budgetMs, retryDelayMs, log, sleep }
 * @returns {Promise<{attempts:number, elapsedMs:number}>}
 */
async function clickBounded(page, selector, label = selector, opts = {}) {
  const attemptMs = opts.attemptMs ?? CLICK_DEFAULTS.attemptMs;
  const attempts = opts.attempts ?? CLICK_DEFAULTS.attempts;
  const budgetMs = opts.budgetMs ?? CLICK_DEFAULTS.budgetMs;
  const retryDelayMs = opts.retryDelayMs ?? CLICK_DEFAULTS.retryDelayMs;
  const log = opts.log || ((line) => console.log(line));

  return withRetry(
    label,
    async () => {
      const loc = page.locator(selector).first();
      try {
        await loc.click({ timeout: attemptMs });
      } catch (err) {
        // The DOM-side evidence is read at the moment of the failure (the state may not survive).
        const evidence = await pointerEvidence(page, selector).catch(() => null);
        const reason = `${clickReasonOf(err)}${evidence ? ` | ${evidence}` : ""}`;
        throw new ClickFailure(reason, {
          label,
          selector,
          attempts,
          budgetMs,
          cause: String((err && err.message) || err).replace(ANSI, "").slice(0, 1200),
        });
      }
      return true;
    },
    {
      attempts,
      budgetMs,
      retryDelayMs,
      tag: "click",
      headline: "the click did not land",
      location: selector,
      errorClass: ClickFailure,
      boundLabels: {
        attempts: (n) => `the ${n}-attempt bound`,
        budget: (ms) => `the ${ms}ms click budget`,
      },
      log,
      sleep: opts.sleep,
    },
  ).then(({ attempts: used, elapsedMs }) => ({ attempts: used, elapsedMs }));
}

module.exports = {
  DEFAULTS,
  BoundedFailure,
  NavFailure,
  StepFailure,
  ClickFailure,
  clickReasonOf,
  clickBounded,
  pointerEvidence,
  reasonOf,
  withRetry,
};
