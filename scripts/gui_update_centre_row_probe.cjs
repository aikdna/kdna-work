#!/usr/bin/env node
// Probe for the ONE red assertion CI run 35602199724 left in the visual gate (C6 补七, 2026-09-21):
//
//   ✖ light [D29-D31]: the 更新中心 row could not be clicked
//
// Same run, same section, dark theme: OK. Every other light section: OK. 0 harness failures. So the
// question this probe answers is not "does the menu exist" but "what, exactly, happens to the CLICK
// on `[data-testid="notify-menu-updates"]` when it goes red" — because the harness's own `tap()`
// reports `could not be clicked` and throws away the reason Playwright gave it.
//
// It replays the section's own walk, in order, on a real page:
//   one task   = ⌘N from the composer → bell → menu (2 rows) → ⌘N with the menu open (new task AND
//                the menu closes) → bell → click the 更新中心 row → the update centre is on screen.
// Every step asserts, so a run that goes red says WHICH step and WHY.
//
// Knobs (deliberately the same shape as the other probes in this directory):
//   GUI_URL              the app under test (required — start an isolated backend+vite for it)
//   PROBE_RUNS           how many times to walk the section (default 8)
//   PROBE_THEME          light (default) | dark | both
//   PROBE_CPU            CDP CPU throttle rate for the renderer (default 1 = unthrottled).
//                        MEASURED, and worth recording: throttling the whole renderer ×8 and ×60 does
//                        NOT redden this line (the click still lands well inside 5s) — uniform
//                        slowness is not the mechanism, which is why the deterministic fault below
//                        is what this probe uses to reproduce the shape.
//   PROBE_FAULT          "" (the real app) | "cover-row" (an overlay sits on the row) |
//                        "move-row" (the row keeps moving longer than one click budget)
//   PROBE_MOVE_MS        how long "move-row" keeps moving (default 7000, i.e. > one 5000ms budget)
//   PROBE_CLICK_ATTEMPTS bounded attempts for the click: 3 = what the gate does after C6 补七;
//                        1 = what it did before (ONE 5s attempt and no reason — the CI shape)
//   PROBE_TIMEOUT_MS     the PER-ATTEMPT click budget — the harness's own 5000ms, never raised here
//
// Exit: 0 when every run walks the section green; 1 when any run goes red (the failing step, the
// raw Playwright reason and the element the pointer would really have hit are printed). Under
// PROBE_FAULT the exit contract INVERTS: the walk must go red for the control to pass.

"use strict";

const path = require("path");

const GUI = path.join(__dirname, "..", "kdna-work", "surfaces", "gui");
const { chromium } = require(path.join(GUI, "node_modules", "playwright-core"));
// The probe drives the SAME bounded click the gate runs (`gui_visual_check.cjs` → this module), so a
// negative control here is a statement about the code the gate executes, not about a copy of it.
const { clickBounded } = require("./gui_bounded.cjs");

const BASE = (process.env.GUI_URL || "").replace(/\/$/, "");
const RUNS = Math.max(1, Number(process.env.PROBE_RUNS || 8));
const CPU = Math.max(1, Number(process.env.PROBE_CPU || 1));
const THEMES = (process.env.PROBE_THEME || "light").split(",").map((t) => t.trim()).filter(Boolean);
const CLICK_MS = Math.max(1000, Number(process.env.PROBE_TIMEOUT_MS || 5000));
// How many bounded attempts this probe gives the click. 3 is what the gate does (the fix); 1 is the
// harness BEFORE C6 补七 — one 5s attempt and nothing else, which is the shape CI went red with.
const CLICK_ATTEMPTS = Math.max(1, Number(process.env.PROBE_CLICK_ATTEMPTS || 3));
// "" (the real app) | "cover-row" (an injected overlay sits on the row: the negative control) |
// "move-row" (the row keeps moving for longer than the click's own budget: the load shape).
const FAULT = process.env.PROBE_FAULT || "";
// How long the injected movement lasts. Longer than ONE click budget (5000ms) so a single-shot click
// cannot land, and shorter than the bounded click's total window so a retry can.
const MOVE_MS = Math.max(1000, Number(process.env.PROBE_MOVE_MS || 7000));

if (!BASE) {
  console.error("GUI_URL is required (the app under test — start an isolated backend+vite).");
  process.exit(2);
}

/** Everything the harness's `tap()` throws away: what the pointer would have hit, and where. */
async function whyClickFailed(page, sel) {
  const detail = await page
    .evaluate((s) => {
      const nodes = Array.from(document.querySelectorAll(s));
      const el = nodes[0];
      const box = el ? el.getBoundingClientRect() : null;
      const describe = (n) => {
        if (!n) return "(nothing)";
        const t = n.getAttribute && n.getAttribute("data-testid");
        return `${n.tagName.toLowerCase()}${t ? `[data-testid="${t}"]` : ""}${n.className && typeof n.className === "string" ? `.${n.className.split(/\s+/).slice(0, 3).join(".")}` : ""}`;
      };
      const hit = box && box.width > 0 ? document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2) : null;
      const chain = [];
      for (let n = el; n && n !== document.body; n = n.parentElement) {
        const cs = getComputedStyle(n);
        if (cs.overflow !== "visible" || cs.transform !== "none" || cs.zIndex !== "auto") {
          chain.push(
            `${describe(n)}{overflow:${cs.overflow},transform:${cs.transform === "none" ? "none" : "set"},z:${cs.zIndex},pos:${cs.position}}`,
          );
        }
      }
      // Anything full-window or high-z that really contains the click point: the shortlist of what
      // could have eaten the click. (The menu's own scrim is the documented one; a boot/gate/history
      // overlay showing up here would be a different story entirely.)
      const overlays = [];
      if (box) {
        const cx = box.x + box.width / 2;
        const cy = box.y + box.height / 2;
        for (const n of document.querySelectorAll("body *")) {
          const cs = getComputedStyle(n);
          if (cs.position !== "fixed" && cs.position !== "absolute") continue;
          if (cs.zIndex === "auto" || cs.visibility === "hidden" || cs.display === "none") continue;
          const z = Number(cs.zIndex);
          if (!Number.isFinite(z) || z < 20) continue;
          const b = n.getBoundingClientRect();
          if (b.width < 40 || b.height < 20) continue;
          if (!(cx >= b.left && cx <= b.right && cy >= b.top && cy <= b.bottom)) continue;
          overlays.push(`${describe(n)}{z:${z},box:[${Math.round(b.x)},${Math.round(b.y)},${Math.round(b.width)},${Math.round(b.height)}],pe:${cs.pointerEvents}}`);
        }
      }
      return {
        matches: nodes.length,
        attached: !!el,
        box: box ? [Math.round(box.x), Math.round(box.y), Math.round(box.width), Math.round(box.height)] : null,
        hit: describe(hit),
        hitIsSelf: !!(el && hit && (hit === el || el.contains(hit))),
        clippingChain: chain,
        overlaysOverThePoint: overlays,
        appClass: document.querySelector(".app")?.className || null,
        surface: document.querySelector('[data-testid="app-root"]')?.getAttribute("data-surface") || null,
      };
    }, sel)
    .catch((e) => ({ error: String(e).slice(0, 200) }));
  return detail;
}

/**
 * The harness's own tap() (C6 补七): visible → the SHARED bounded click → else the reason, named.
 * The extra `whyClickFailed` read is the probe's own reporting layer — the gate's failure line
 * already carries Playwright's reason and `pointerEvidence`, and this prints the wider picture.
 */
async function tap(page, sel, label, quiet = false) {
  const loc = page.locator(sel).first();
  if (!(await loc.isVisible().catch(() => false))) {
    return { ok: false, label, reason: `${label} is not on screen` };
  }
  try {
    const { attempts } = await clickBounded(page, sel, label, {
      attemptMs: CLICK_MS,
      attempts: CLICK_ATTEMPTS,
      log: quiet ? () => {} : (line) => console.log(line),
    });
    return { ok: true, label, attempts };
  } catch (e) {
    return {
      ok: false,
      label,
      reason: `${label} could not be clicked`,
      named: (e.tried && e.tried.join(" | ")) || e.message,
      attempts: e.attempts,
      at: await whyClickFailed(page, sel),
    };
  }
}

const poll = async (page, fn, timeout = 5000, step = 120) => {
  const deadline = Date.now() + timeout;
  for (;;) {
    if (await fn()) return true;
    if (Date.now() > deadline) return false;
    await page.waitForTimeout(step);
  }
};

const shown = (page, sel) =>
  page.locator(sel).first().waitFor({ state: "visible", timeout: 8000 }).then(() => true).catch(() => false);

/** One walk of the section, in the harness's own order. Returns null, or the failing step. */
async function oneRun(page, theme, run) {
  const mod = process.platform === "darwin" ? "Meta" : "Control";
  const sessionId = () => page.locator('[data-testid="app-root"]').getAttribute("data-session");
  const surfaceOf = () => page.locator('[data-testid="app-root"]').getAttribute("data-surface");
  const seen = (sel) => page.locator(sel).first().isVisible().catch(() => false);
  const marks = [];

  // ① ⌘N from INSIDE the composer — the state the section arrives in after its own ② step.
  const box = page.locator(".composer textarea").first();
  if (!(await box.isVisible().catch(() => false))) return { step: "composer", detail: "no composer textarea" };
  const before = await sessionId();
  await box.click();
  await box.fill(`probe ${theme} ${run}`);
  await page.keyboard.press(`${mod}+n`);
  if (!(await poll(page, async () => (await sessionId()) !== before))) {
    return { step: "⌘N in composer", detail: `data-session stayed ${before}` };
  }

  // ② the bell opens the two-row menu.
  let r = await tap(page, '[data-testid="rail-top-notify"]', "the notification bell");
  if (!r.ok) return { step: "bell", detail: r };
  if (!(await shown(page, '[data-testid="notify-menu"]'))) return { step: "menu opens", detail: "notify-menu never became visible" };
  const items = await page.locator('[data-testid="notify-menu"] [role="menuitem"]').count();
  if (items !== 2) return { step: "menu rows", detail: `${items} menuitems, expected 2` };

  // ③ ⌘N with the menu OPEN: new task AND the menu gets out of the way.
  const withMenu = await sessionId();
  await page.keyboard.press(`${mod}+n`);
  if (!(await poll(page, async () => (await sessionId()) !== withMenu))) {
    return { step: "⌘N in open menu", detail: `data-session stayed ${withMenu}` };
  }
  const closedMs = Date.now();
  if (!(await poll(page, async () => !(await seen('[data-testid="notify-menu"]')), 3000))) {
    return { step: "menu closes on ⌘N", detail: "the menu stayed open over the new task" };
  }
  marks.push(`menu closed in ${Date.now() - closedMs}ms`);

  // ④ the door again, then the row this gate went red on.
  r = await tap(page, '[data-testid="rail-top-notify"]', "the notification bell (update-centre door)");
  if (!r.ok) return { step: "bell (door)", detail: r };
  const t0 = Date.now();
  const menuUp = await shown(page, '[data-testid="notify-menu"]');
  marks.push(`menu up in ${Date.now() - t0}ms`);
  if (!menuUp) return { step: "menu re-opens", detail: "notify-menu never became visible the second time" };
  const row = page.locator('[data-testid="notify-menu-updates"]').first();
  const stable = await row.boundingBox().catch(() => null);
  // The load shape, made exact: the renderer's main thread goes away for longer than the click's
  // own budget, starting a beat after this line. Nothing about the page's markup changes — only the
  // machine's ability to answer — so if "the runner was busy" is the explanation for CI's red, THIS
  // is what it looked like, and the failure's own words say so.
  if (FAULT === "move-row") {
    // The load shape, made exact and deterministic: the row keeps MOVING for longer than one click
    // budget (a re-layout the page is still settling — what a busy machine turns into), then stops.
    // Nothing about the row is covered or disabled: it is on screen, exactly where CI's own failure
    // evidence said it was, and a single 5s attempt simply cannot land on a moving target.
    await page.evaluate((ms) => {
      const row = document.querySelector('[data-testid="notify-menu-updates"]');
      if (!row) return;
      const t0 = Date.now();
      // Frame-locked: Playwright declares an element "stable" when its box is identical on two
      // consecutive animation frames, so a movement that only ticks every few frames is often
      // sampled as stationary. Moving on EVERY frame is what makes this a real moving target
      // (verified against a bare page: the click expires at exactly its 5000ms budget).
      const step = () => {
        if (Date.now() - t0 > ms) {
          row.style.transform = "";
          return;
        }
        row.style.transform = `translateX(${5 * Math.sin(Date.now() / 50)}px)`;
        requestAnimationFrame(step);
      };
      requestAnimationFrame(step);
    }, MOVE_MS);
  }
  r = await tap(page, '[data-testid="notify-menu-updates"]', "the 更新中心 row");
  if (!r.ok) return { step: "更新中心 row click", detail: r, rowBefore: stable };
  if (!(await shown(page, '[data-testid="update-center"]'))) {
    return { step: "update centre opens", detail: `row clicked but no update-center (surface ${await surfaceOf()})` };
  }
  if ((await surfaceOf()) !== "updates") return { step: "update centre surface", detail: `surface=${await surfaceOf()}` };

  // Back to the conversation, the way the harness's ⑧ does — so the next run starts where this one did.
  await page.locator('[data-testid="rail-new-task"]').first().click({ timeout: CLICK_MS }).catch(() => {});
  if (!(await poll(page, async () => await seen('[data-testid="composer-row"]'), 6000))) {
    return { step: "back to the conversation", detail: "composer-row never came back" };
  }
  return { ok: true, marks };
}

async function main() {
  const browser = await chromium.launch({ headless: true });
  let red = 0;
  let total = 0;
  const negative = FAULT === "cover-row";
  try {
    for (const theme of THEMES) {
      const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
      const page = await ctx.newPage();
      if (CPU > 1) {
        const cdp = await ctx.newCDPSession(page);
        await cdp.send("Emulation.setCPUThrottlingRate", { rate: CPU });
      }
      // The negative control: an overlay sits exactly on the 更新中心 row, so a click on it can never
      // reach the row. This is the "把那一行改成真的不可点" half, injected here (the byte-identical
      // product-code injection is the other half, run separately and restored by hash).
      if (negative) {
        await page.addInitScript(() => {
          const cover = () => {
            const row = document.querySelector('[data-testid="notify-menu-updates"]');
            const old = document.getElementById("probe-cover");
            if (!row) {
              if (old) old.remove();
              return;
            }
            const b = row.getBoundingClientRect();
            let d = old;
            if (!d || !d.isConnected) {
              d = document.createElement("div");
              d.id = "probe-cover";
              d.setAttribute("data-testid", "probe-cover");
              d.style.cssText = "position:fixed;z-index:999;pointer-events:auto;background:transparent";
              document.body.appendChild(d);
            }
            // Positioned on every tick (never re-appended — a MutationObserver that re-parents the
            // node re-triggers itself): the menu mounts and measures, so a one-shot box would miss
            // the moment the click arrives.
            d.style.left = `${b.x}px`;
            d.style.top = `${b.y}px`;
            d.style.width = `${b.width}px`;
            d.style.height = `${b.height}px`;
          };
          setInterval(cover, 20);
        });
      }
      await page.addInitScript((t) => {
        try {
          localStorage.clear();
          localStorage.setItem("openwork-theme", t);
          localStorage.setItem("openwork-language", "zh");
        } catch {}
      }, theme);
      await page.goto(BASE, { waitUntil: "domcontentloaded", timeout: 30000 });
      await page.locator('[data-testid="rail-new-task-shortcut"]').first().waitFor({ state: "attached", timeout: 30000 });
      console.log(
        `── ${theme} · cpu ×${CPU} · click budget ${CLICK_MS}ms · ${RUNS} runs · fault ${FAULT || "(none)"} ──`,
      );
      for (let i = 1; i <= RUNS; i++) {
        total++;
        const t0 = Date.now();
        const bad = await oneRun(page, theme, i);
        const ms = Date.now() - t0;
        if (bad.ok) {
          console.log(`  ✓ ${theme} run ${i}/${RUNS} — the section walked green in ${ms}ms (${bad.marks.join("; ")})`);
          continue;
        }
        red++;
        console.log(`  ✖ ${theme} run ${i}/${RUNS} ${bad.step} — ${ms}ms`);
        console.log(`      detail: ${JSON.stringify(bad.detail)}`);
        if (bad.detail && bad.detail.named) console.log(`      NAMED: ${bad.detail.named}`);
        if (bad.rowBefore) console.log(`      the row's box BEFORE the click: ${JSON.stringify(bad.rowBefore)}`);
      }
      await ctx.close();
    }
  } finally {
    await browser.close();
  }
  if (negative) {
    // The negative control PASSES when the walk really goes red on the row — and fails loudly when
    // it does not, because then the gate would be unable to catch a row that cannot be clicked.
    const ok = red === total;
    console.log(
      `\n${ok ? "PROBE OK" : "PROBE FAIL"} — negative control (${FAULT}): ${red}/${total} run(s) red, ` +
        `${ok ? "as required" : "but every run should have been red"}`,
    );
    return ok ? 0 : 1;
  }
  console.log(`\n${red ? "PROBE FAIL" : "PROBE OK"} — ${total} run(s), ${red} red`);
  return red ? 1 : 0;
}

main().then((c) => process.exit(c)).catch((e) => {
  console.error("PROBE FAIL", e);
  process.exit(2);
});
