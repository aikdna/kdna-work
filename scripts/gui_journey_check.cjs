#!/usr/bin/env node
// Full user-journey visual check for the KDNA activation flow.
//
// Handles both first-run (welcome screen) and returning-user (asset list) paths:
//   Path A (welcome): 载入示例资产 → gate → 确认并激活
//   Path B (assets):   click asset card → 激活… → gate → 确认并激活
//
// Then captures: active view, lineage, MCP panel.
// Runs layout assertions at every step, both themes.
//
// Since D1 (owner direction 2026-09-16) the Cowork first screen carries no folder gate, so
// the sidebar nav is reachable from the first paint. This harness now DEPENDS on that: the
// panel entry, the activation gate and the activation itself are hard requirements — the
// earlier version pointed at the panel's own title (visible only once the panel was open) and
// therefore "passed" without ever leaving the empty session.
//
// Since D6 rev (2026-09-16) the side panel is a CLOSED-BY-DEFAULT tab workspace and the
// judgment moved to a session-header chip. The journey therefore also asserts, after a real
// activation: the chip states the judgment in the conversation, the panel is closed, and
// clicking the chip lands on the panel's 判断 tab.
//
// Prerequisites: backend on :18765 + vite on :1420 (same as gui_visual_check.cjs)
// Usage: node scripts/gui_journey_check.cjs [out-dir]
//
// Bounded (阶段 A 收口 补, 2026-09-21). Same family as the axe audit's red in run 35584783085: a
// fixed one-shot wait that could only ever answer "TimeoutError". The journey's boot, its two
// pinned-conversation reloads, every `clickWait` door and the three landing waits now go through
// the shared loop in `scripts/gui_bounded.cjs`. No wait budget is raised, every attempt's own
// reason is printed, and a wait that only worked because of a retry says `settled on attempt N`.
// The journey's judgements are untouched.

const path = require("path");
const fs = require("fs");

const GUI = path.join(__dirname, "..", "kdna-work", "surfaces", "gui");
const { chromium } = require(path.join(GUI, "node_modules", "playwright-core"));
const { openPage, reopen } = require("./gui_nav.cjs");
const { BoundedFailure, withRetry } = require("./gui_bounded.cjs");

const BASE = process.env.GUI_URL || "http://localhost:1420";
// Same target guard as gui_visual_check.cjs: this gate was once run while the job's own vite had
// failed to bind its port and a look-alike server answered instead. Grade only a page that can
// prove it came from CI's own checkout.
const EXPECTED_SHA = process.env.CI_EXPECTED_SHA || "";
const TARGET_WITNESS = '[data-testid="rail-new-task-shortcut"]'; // step 16 (ed7588a)

async function assertTarget(page) {
  const served = new URL(page.url());
  const want = new URL(BASE);
  const problems = [];
  if (served.origin !== want.origin) {
    problems.push(`the page is served from ${served.origin}, not the harness target ${want.origin}`);
  }
  let sha = null;
  try {
    const response = await page.request.get(`${BASE}/ci-build.json`);
    if (response.ok()) sha = (await response.json()).sha || null;
  } catch {
    /* no marker: only a failure when CI asked for one */
  }
  if (EXPECTED_SHA && sha !== EXPECTED_SHA) {
    problems.push(`the served build marker is ${sha ? sha.slice(0, 12) : "absent"}, expected ${EXPECTED_SHA.slice(0, 12)}`);
  }
  // Same rule as the axe audit: the rail witness is only meaningful once the shell is up. The
  // journey normally reaches the composer first, so this stays a real check there; a pre-shell
  // surface falls back to the build marker + origin, which is what identifies the checkout.
  const shellUp = await page.locator('[data-testid="app-root"]').count();
  const witness = await page.locator(TARGET_WITNESS).count();
  if (shellUp && !witness) {
    problems.push(`${TARGET_WITNESS} is missing on a booted shell — the page under test predates step 16`);
  }
  console.log(
    `[journey] target ${page.url()} · build ${sha ? sha.slice(0, 12) : "(no marker)"} · ` +
      `shell ${shellUp ? "up" : "pre-shell"} · witness ${witness ? "present" : "n/a"}`,
  );
  if (problems.length) throw new Error(`journey measured the wrong page: ${problems.join("; ")}`);
}
const OUT = process.argv[2] || path.join(__dirname, "..", ".journey-check");
// Backend endpoint + token for the per-theme activation reset. Env-driven so CI
// can point at whatever port/token it boots. Falls back to the local dev layout.
const BACKEND_URL = process.env.BACKEND_URL || "http://127.0.0.1:18765";
const TOKEN = (() => {
  if (process.env.BACKEND_TOKEN) return process.env.BACKEND_TOKEN.trim();
  try {
    const port = BACKEND_URL.split(":").pop().replace(/\/.*/, "");
    return fs.readFileSync(
      path.join(process.env.HOME || "", ".config", "coworker", `sidecar-${port}.token`),
      "utf8",
    ).trim();
  } catch {
    return "";
  }
})();

const KEY_RE = /\b(welcome|panel|mcp|lineage|create|common|settings)\.[a-zA-Z]+/;
let failures = 0;
let step = 0;

// The journey's own bounds (阶段 A 收口 补). Per-ATTEMPT budgets are the ones the call sites already
// used — 6s for a `clickWait` door, whatever it passes, 30s for a boot; nothing here raises one.
// `attempts` and the wall-clock ceiling are what bound a retry.
const DOOR_ATTEMPTS = Math.max(1, Number(process.env.GUI_JOURNEY_ATTEMPTS || 3));
const DOOR_BUDGET_MS = Math.max(1000, Number(process.env.GUI_JOURNEY_BUDGET_MS || 45000));

// Fault injection for this harness's own NEGATIVE CONTROL (阶段 A 收口 补, 2026-09-21), inert unless
// the env var is set:
//   GUI_JOURNEY_FAULT=late-anchor → the $GUI_JOURNEY_FAULT_LABEL door is present but not visible for
//     $GUI_JOURNEY_FAULT_MS (default 7000ms) in front of its FIRST attempt, which is the shape CI run
//     35584783085 hit (a surface that arrives late). A door's per-attempt budget is 6s and this loop
//     retries in place, so the delay has to outlast one attempt and expire on its own; the run must
//     print `settled on attempt N` and keep the door's own verdict unchanged.
const JOURNEY_FAULT = process.env.GUI_JOURNEY_FAULT || "";
const JOURNEY_FAULT_LABEL = process.env.GUI_JOURNEY_FAULT_LABEL || "notification bell";
const JOURNEY_FAULT_SELECTOR =
  process.env.GUI_JOURNEY_FAULT_SELECTOR || '[data-testid="rail-top-notify"]';
const JOURNEY_FAULT_MS = Math.max(1000, Number(process.env.GUI_JOURNEY_FAULT_MS || 7000));

async function armJourneyLateAnchor(page) {
  await page.evaluate(
    ([sel, ms]) => {
      const nodes = Array.from(document.querySelectorAll(sel));
      const before = nodes.map((n) => n.style.display);
      nodes.forEach((n) => { n.style.display = "none"; });
      setTimeout(() => nodes.forEach((n, i) => { n.style.display = before[i]; }), ms);
    },
    [JOURNEY_FAULT_SELECTOR, JOURNEY_FAULT_MS],
  );
  console.log(
    `  (fault) late-anchor: ${JOURNEY_FAULT_SELECTOR} is not visible for ${JOURNEY_FAULT_MS}ms ` +
      `(negative control for the "${JOURNEY_FAULT_LABEL}" door)`,
  );
}

/** The journey's "the app is up" landmark — the two waits its boot used to make, at 30s each. */
const journeyAppReady = async (page, timeout = 30000) => {
  await page.waitForSelector('[data-testid="app-root"]', { timeout });
  await page.waitForSelector('[data-testid="composer-row"]', { timeout });
};

const boundedLog = (line) => console.log(`  ${line.trim()}`);

async function shot(page, theme, label) {
  step++;
  const name = `${theme}-${String(step).padStart(2, "0")}-${label}.png`;
  await page.screenshot({ path: path.join(OUT, name) });
  console.log(`  📸 ${name}`);
}

// A door: wait for it to be visible under its own budget, click it, let the screen settle. Bounded —
// run 35584783085's sibling failure was exactly a one-shot wait on a surface that arrived late — and
// a miss is reported by NAME (which door, which attempt, what each attempt saw) instead of only
// "not found within 6000ms". A retry can only repeat the wait+click: if the click ran, nothing here
// throws afterwards, so a retry never double-clicks a door that already opened.
async function clickWait(page, selector, label, timeout = 6000) {
  const loc = page.locator(selector).first();
  try {
    await withRetry(
      label,
      async ({ attempt }) => {
        if (JOURNEY_FAULT === "late-anchor" && attempt === 1 && label === JOURNEY_FAULT_LABEL) {
          await armJourneyLateAnchor(page);
        }
        await loc.waitFor({ state: "visible", timeout });
        await loc.click();
        await page.waitForTimeout(1500);
      },
      {
        attempts: DOOR_ATTEMPTS,
        budgetMs: DOOR_BUDGET_MS,
        tag: "click",
        headline: "the door was never open",
        location: selector,
        log: boundedLog,
      },
    );
    return true;
  } catch (e) {
    console.log(`  ⚠️  ${label}: ${String(e && e.message ? e.message : e).slice(0, 600)}`);
    return false;
  }
}

// A landing: the surface a beat just opened must actually be on screen. Returns the same boolean the
// call sites already tested, but with the per-attempt reasons attached — the beat's `❌` line then
// says whether the surface never came, or the harness stopped looking too early.
async function waitVisible(page, selector, label, timeout = 8000) {
  try {
    await withRetry(
      label,
      async () => {
        await page.locator(selector).first().waitFor({ state: "visible", timeout });
      },
      {
        attempts: DOOR_ATTEMPTS,
        budgetMs: DOOR_BUDGET_MS,
        tag: "wait",
        headline: "the surface never appeared",
        location: selector,
        log: boundedLog,
      },
    );
    return true;
  } catch (e) {
    console.log(`  ⚠️  ${label}: ${String(e && e.message ? e.message : e).slice(0, 600)}`);
    return false;
  }
}

// A SOFT landing: bounded and named like the two above, but a miss does not abort the harness — the
// beat that follows measures the screen and reports what it found. Used where the previous code
// swallowed the wait with `.catch(() => {})`; the bounded retry is what changes, not the verdict.
async function waitOrWarn(page, selector, label, timeout = 20000) {
  try {
    await withRetry(
      label,
      async () => {
        await page.locator(selector).first().waitFor({ state: "visible", timeout });
      },
      {
        attempts: DOOR_ATTEMPTS,
        budgetMs: DOOR_BUDGET_MS,
        tag: "wait",
        headline: "the surface never appeared",
        location: selector,
        log: boundedLog,
      },
    );
    return true;
  } catch (e) {
    console.log(`  (soft) ${label}: ${String(e && e.message ? e.message : e).slice(0, 600)}`);
    return false;
  }
}

// Step 12 (D22, 2026-09-17): the panel's toggle left the top strip for the conversation header,
// and an empty conversation has no header — so the door that works in EVERY state is ⌘⇧B
// (Ctrl+Shift+B off macOS). The journey uses the same door a user would.
async function toggleRailByKeyboard(page) {
  const mod = process.platform === "darwin" ? "Meta" : "Control";
  await page.keyboard.press(`${mod}+Shift+B`);
  await page.waitForTimeout(500);
}

// The generic task welcome no longer carries the sample-activation guide.
// Keep the real retained protocol flow reachable through existing user controls:
// judgment viewer -> creation dialog -> manual form -> Back -> asset browser.
async function protocolBrowseFromEmptyJudgment(page) {
  if (!(await clickWait(page, '[data-testid="rail-mode-work"]', "WORK for judgment tools", 3000)) ||
      !(await clickWait(page, '[data-testid="rail-new-task"]', "new task for judgment tools", 5000))) return false;
  if (!(await page.locator(".right-rail").isVisible().catch(() => false))) await toggleRailByKeyboard(page);
  if (!(await clickWait(page, '[data-testid="rail-add-view"]', "judgment view picker", 3000)) ||
      !(await clickWait(page, '[data-testid="rail-add-kdna"]', "judgment view", 3000)) ||
      !(await waitVisible(page, '[data-testid="rail-kdna-empty"]', "empty judgment view")) ||
      !(await clickWait(page, '[data-testid="rail-kdna-create"]', "create judgment", 3000)) ||
      !(await waitVisible(page, '[data-testid="create-kdna-modal"]', "judgment creation dialog")) ||
      !(await clickWait(page, '[data-testid="create-kdna-manual"]', "manual judgment form", 3000)) ||
      !(await clickWait(page, '.kdna-workspace-host .page-back[aria-label="返回"]', "manual form return to asset browser", 3000))) return false;
  if (!(await waitVisible(page, '.kdna-workspace-host [data-testid="kdna-add-files"]', "retained protocol asset browser"))) return false;
  return waitVisible(page, '.kdna-workspace-host [data-testid="kdna-asset-row"], .kdna-workspace-host button:has-text("载入示例")', "sample or installed asset entry");
}

async function activationLedger() {
  return fetch(`${BACKEND_URL}/v1/kdna/activation`, { headers: { "X-Kdna-Work-Token": TOKEN } })
    .then(response => response.ok ? response.json() : null).catch(() => null);
}

async function layoutCheck(page, label) {
  const checks = await page.evaluate(({ keyReSrc, darwin }) => {
    const keyRe = new RegExp(keyReSrc);
    const vw = window.innerWidth;
    const out = {
      horizontalOverflow: document.documentElement.scrollWidth > vw,
      buttonsClipped: 0,
      buttonsTiny: 0,
      rawI18nKeys: [],
      mojibake: /[\ufffd]|\u00c3|\u00e2\u20ac/.test(document.body.innerText),
      hasChinese: /[\u4e00-\u9fff]/.test(document.body.innerText),
    };
    document.querySelectorAll("button").forEach((b) => {
      const r = b.getBoundingClientRect();
      if (r.width === 0 && r.height === 0) return;
      if (r.right > vw + 1) out.buttonsClipped++;
      const text = (b.textContent || "").trim();
      const fs = parseFloat(getComputedStyle(b).fontSize) || 0;
      // Same platform-aware tiny-button floor as gui_visual_check.cjs: macOS
      // fonts are tighter than the ubuntu base image, so judge a text button
      // tiny only when its height is below its font size (glyphs squeezed),
      // and an icon-only button below 10px. Non-darwin keeps the 20px floor.
      if (r.height > 0) {
        const tiny = darwin
          ? (text.length > 0 ? r.height < fs : r.height < 10)
          : r.height < 20;
        if (tiny) out.buttonsTiny++;
      }
    });
    document.body.innerText.split("\n").forEach((l) => {
      if (keyRe.test(l)) out.rawI18nKeys.push(l.trim().slice(0, 80));
    });
    return out;
  }, { keyReSrc: KEY_RE.source, darwin: process.platform === "darwin" });

  const bad =
    checks.horizontalOverflow || checks.buttonsClipped || checks.buttonsTiny ||
    checks.rawI18nKeys.length || checks.mojibake || !checks.hasChinese;
  if (bad) {
    failures++;
    console.log(`  ❌ ${label}: ${JSON.stringify(checks)}`);
  } else {
    console.log(`  ✅ ${label}`);
  }
}

// 首屏降噪 (owner direction 2026-09-16, step 4 / spec §3 D13): the first screen is THREE layers —
// the title, ONE row of three plain-text starter chips, and the composer. This runs on the
// pristine first paint (before the rail steps move anything), because half of it is about that
// screen and the other half is about what must NOT be there any more: the lede sentence, the five
// task cards with their sub-lines, the "Configure ›" detour into session settings, and the footer
// hint line (the @ / hints live inside the placeholder now).
async function firstScreenCheck(page, theme) {
  const visible = async (sel) => page.locator(sel).first().isVisible().catch(() => false);
  const count = async (sel) => page.locator(sel).count();
  const box = page.locator("textarea").first();
  const text = async (sel) => (await page.locator(sel).first().innerText().catch(() => "")) || "";

  // 1. No lede sentence, as a node or as copy.
  if (await count(".intro-lede")) {
    failures++;
    console.log("  ❌ the lede sentence is still rendered under the title (D13)");
  }
  const body = (await page.locator("body").innerText().catch(() => "")) || "";
  if (body.includes("选一个任务开始")) {
    failures++;
    console.log("  ❌ the lede copy is still on the first screen (D13)");
  }

  // 2. ONE row, three plain-text chips; the cards, their sub-lines and the connector recipes gone.
  const chips = page.locator('[data-testid="intro-chips"] button.intro-chip');
  const chipCount = await chips.count();
  if (chipCount === 3) console.log("  ✅ one starter row of three text chips");
  else {
    failures++;
    console.log(`  ❌ the starter row has ${chipCount} chips, expected 3 (D13)`);
  }
  for (const sel of [".task-card", ".task-card-sub"]) {
    if (await count(sel)) {
      failures++;
      console.log(`  ❌ ${sel} still renders (D13)`);
    }
  }
  if (await count('[data-testid="intro-task-github-slack"]')) {
    failures++;
    console.log("  ❌ the retired GitHub+Slack starter card still renders (D13)");
  }
  if (body.includes("去配置")) {
    failures++;
    console.log("  ❌ a starter row still offers the 去配置 detour (D13)");
  }

  // 3. A chip fills the input box — and does NOT route into session settings or open a form.
  const railWasOpen = await visible(".right-rail");
  const prefill = async (sel, expected, label) => {
    await dismissDialogs(page);
    await box.fill("").catch(() => {});
    if (!(await page.locator(sel).first().isVisible().catch(() => false))) {
      failures++;
      console.log(`  ❌ the ${label} starter chip is missing (D13)`);
      return;
    }
    await page.locator(sel).first().click({ timeout: 5000 }).catch(() => {});
    await page.waitForTimeout(500);
    const value = await box.inputValue().catch(() => "");
    if (value === expected) console.log(`  ✅ the ${label} chip fills the input box`);
    else {
      failures++;
      console.log(`  ❌ the ${label} chip put ${JSON.stringify(value)} in the box, expected its prompt`);
    }
    if (!railWasOpen && (await visible(".right-rail"))) {
      failures++;
      console.log(`  ❌ the ${label} chip opened the side panel instead of filling the box (D13)`);
    }
    if (await count('input[placeholder="选择或粘贴文件夹路径…"]')) {
      failures++;
      console.log(`  ❌ the ${label} chip opened an add-folder form (D13)`);
    }
  };
  await prefill('[data-testid="intro-task-folder"]', "请帮我整理这些资料，提取重点，并按清晰的结构汇总。", "folder");
  await prefill('[data-testid="intro-task-draft"]', "请帮我起草一篇文稿。先和我确认主题、读者和用途，再整理结构与初稿。", "draft");
  await prefill('[data-testid="intro-task-plan"]', "请帮我制定一份可执行的计划。先明确目标、时间安排和现有条件，再拆分步骤。", "plan");
  await dismissDialogs(page);
  await box.fill("").catch(() => {});

  // 4. The placeholder carries the @ / hints, and the two pickers live in the light strip UNDER
  //    the box (step 8 / D18 moved them out of the box's own row, WorkBuddy's first-screen shape).
  //    The old footer — and the orphan 空间 line — stays on the stop-list.
  const placeholder = await box.getAttribute("placeholder").catch(() => null);
  if (placeholder && placeholder.includes("@ 引用材料") && placeholder.includes("/ 调用工具")) {
    console.log("  ✅ the @ / hints ride inside the placeholder");
  } else {
    failures++;
    console.log(`  ❌ the placeholder is ${JSON.stringify(placeholder)}, expected the @ / hints inside it`);
  }
  if (await count('[data-testid="first-screen-hints"]')) {
    failures++;
    console.log("  ❌ the footer hint line still renders (D13)");
  }
  for (const retired of ['[data-testid="first-screen-footer"]', '[data-testid="space-footer"]']) {
    if (await count(retired)) {
      failures++;
      console.log(`  ❌ ${retired} still renders under the box (D16)`);
    }
  }
  const rowText = await text('[data-testid="composer-row"]');
  const stripText = await text('[data-testid="composer-strip"]');
  const spaceInStrip = await page.locator('[data-testid="composer-strip"] [data-testid="space-menu"]').count();
  const permInStrip = await page.locator('[data-testid="composer-strip"] [data-testid="permission-menu"]').count();
  const spaceInRow = await page.locator('[data-testid="composer-row"] [data-testid="space-menu"]').count();
  const permInRow = await page.locator('[data-testid="composer-row"] [data-testid="permission-menu"]').count();
  const spaceAnywhere = await count('[data-testid="space-menu"]');
  const permAnywhere = await count('[data-testid="permission-menu"]');
  if (spaceInStrip === 1 && permInStrip === 1 && spaceAnywhere === 1 && permAnywhere === 1
      && stripText.includes("空间") && stripText.includes("权限")
      && spaceInRow === 0 && permInRow === 0
      && !rowText.includes("空间") && !rowText.includes("权限")) {
    console.log("  ✅ 空间 + 权限 ride the strip under the box — one of each, nowhere else (D18)");
  } else {
    failures++;
    console.log(
      `  ❌ 空间/权限 are in the wrong place: strip ${spaceInStrip}/${permInStrip}, box row ${spaceInRow}/${permInRow} (screen total ${spaceAnywhere}/${permAnywhere})`,
    );
  }
  if (await count('[data-testid="usage-chip"]')) {
    failures++;
    console.log("  ❌ the token counter is standing in the composer row again (D16)");
  }
  if (await count('[aria-label="开始语音输入"], [aria-label="在设置中配置语音输入"]')) {
    failures++;
    console.log("  ❌ the mic is standing in the composer row again (D16)");
  }
  if (await count('[data-testid="composer-ai-notice"]')) {
    failures++;
    console.log("  ❌ the retired AI notice is standing under the shared input again");
  }
  if (!(await page.locator('.composer > [data-testid="composer-strip"]').isVisible().catch(() => false))) {
    failures++;
    console.log("  ❌ first-screen context settings are detached from the shared input card");
  }
  // …and 更多 is the one door to what moved behind it.
  const moreButton = page.locator('[data-testid="composer-more"]').first();
  if (await moreButton.isVisible().catch(() => false)
      && (await moreButton.getAttribute("aria-label"))
      && (await moreButton.getAttribute("title"))) {
    console.log("  ✅ 更多 carries what used to stand in the row, and it is named (D16)");
  } else {
    failures++;
    console.log("  ❌ the composer's 更多 button is missing or unnamed (D16)");
  }

  // 5. The topbar carries the panel toggle only: the 产出 (N) chip moved into the panel's 成果 tab.
  if (await count(".topbar-artifacts-btn")) {
    failures++;
    console.log("  ❌ the topbar still carries the 产出 (N) chip (D13)");
  }
  const actions = await text(".main-topbar-actions");
  if (actions.includes("产出")) {
    failures++;
    console.log("  ❌ the topbar still reads 产出 (D13)");
  }

  // The current welcome is one centered group: introduction -> complete input
  // card -> generic task suggestions, which share the input card's reading edge.
  const heroGeom = await page.evaluate(() => {
    const q = (s) => document.querySelector(s);
    const b = (s) => {
      const el = q(s);
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { y: Math.round(r.y), bottom: Math.round(r.bottom), x: Math.round(r.x) };
    };
    const chat = q(".main-chat");
    const cr = chat && chat.getBoundingClientRect();
    return {
      column: cr && { top: Math.round(cr.top), h: Math.round(cr.height) },
      intro: b('[data-testid="session-intro"]'),
      title: b(".intro-lead"),
      chips: b('[data-testid="intro-chips"]'),
      card: b(".composer"),
      strip: b('[data-testid="composer-strip"]'),
      wrap: b(".composer-wrap"),
    };
  });
  if (!heroGeom.column || !heroGeom.intro || !heroGeom.title || !heroGeom.chips || !heroGeom.card) {
    failures++;
    console.log("  ❌ could not measure the first-screen hero");
  } else {
    const at = (v) => (v - heroGeom.column.top) / heroGeom.column.h;
    const centre = at((heroGeom.intro.y + heroGeom.chips.bottom) / 2);
    // Step 10 (D20): the capsule moved to the rail, so the hero's order is title → box → chips.
    const order = [heroGeom.title, heroGeom.card, heroGeom.chips];
    const ordered = order.every((_, i) => i === 0 || order[i].y >= order[i - 1].bottom - 1);
    const aligned = Math.abs(heroGeom.chips.x - heroGeom.card.x) <= 1;
    if (Math.abs(centre - 0.5) <= 0.12 && ordered && aligned) {
      console.log(
        `  ✅ the hero is one centred group in the current task welcome order (centre ${(centre * 100).toFixed(1)}% of the column; chips and box share the edge at ${heroGeom.card.x}px, D18)`,
      );
    } else {
      failures++;
      console.log(
        `  ❌ the first-screen hero is off: centred=${(centre * 100).toFixed(1)}% ordered=${ordered} chips/box edge=${heroGeom.chips.x}/${heroGeom.card.x} (D18)`,
      );
    }
  }

  // Leave no dialog/menu behind for the steps that follow.
  await dismissDialogs(page);

  await shot(page, theme, "first-screen-d13");
  await layoutCheck(page, "first-screen-d13");
}

// 会话头部 + 面板打开即有内容（第五步 D14/D15，2026-09-16）。
// D15: the title owns the content column's top-left, at the SAME left edge as the input box, and
// the retired centred top-strip title is gone.
// D14: an opened panel renders the 概览/成果 section stack (never "no views open"), every strip
// button is named, the width switch really resizes the panel, and the stack's doors land on the
// real tabs.
// Step 8 (D18): an EMPTY conversation renders no session head any more — the title would just
// repeat the hero and its search would be the rail's second search. So the head assertions below
// need a conversation that HAS history, and this harness has no model to produce one. It pins the
// same two fixtures the visual gate uses (a session list of one + its messages), reloads, runs the
// check, and then puts the pristine first paint back — the rail steps that follow need an empty
// install, which is also the state CI boots.
const PINNED_SESSION = {
  session_id: "journey-pinned",
  title: "整理培训筹备说明",
  workspace: "/tmp/kdna-ci-ws",
  agent: "cowork",
  model: "deepseek:deepseek-v4-flash",
  mode: "interactive",
  updated_at: "2026-09-17T00:00:00Z",
  messages: 2,
};

// Only the synthetic history SID is intercepted. Its authoritative ready snapshot and HTTP
// history must agree; ordinary-session startup already selects the latest real list entry.
async function withPinnedConversation(page, theme, fn) {
  const messages = [
    { role: "user", content: "把这三份材料整理成一份可继续编辑的培训筹备说明。" },
    { role: "assistant", content: "已经整理好了。" },
  ];
  const sockets = new Set();
  const connected = new Set();
  const issues = [];
  let active = true;
  let runError = null;
  let result;
  try {
    await page.route("**/v1/sessions*", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ sessions: [PINNED_SESSION] }) }),
    );
    await page.route("**/v1/sessions/*/messages", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ messages }) }),
    );
    await page.routeWebSocket((url) => {
      const match = url.pathname.match(/^\/ws\/session\/([^/]+)$/);
      return Boolean(active && match && decodeURIComponent(match[1]) === PINNED_SESSION.session_id);
    }, (socket) => {
      sockets.add(socket);
      connected.add(PINNED_SESSION.session_id);
      socket.onClose(() => sockets.delete(socket));
      // Never forward an outbound message or connect this synthetic SID to a provider.
      socket.onMessage(() => issues.push("outbound message refused"));
      socket.send(JSON.stringify({ type: "ready", event_seq: 1, data: {
        session_id: PINNED_SESSION.session_id, agent: PINNED_SESSION.agent, model: PINNED_SESSION.model,
        mode: PINNED_SESSION.mode, workspace: PINNED_SESSION.workspace,
        accepted_client_message_ids: [], snapshot: { messages, running: false },
      } }));
    });
    // Keep the navigation's existing retry/deadline. The always-mounted header band is not
    // proof of restored history: require the exact SID, both rendered messages and ready WS.
    await reopen(page, {
      label: `${theme} pinned conversation reload`,
      ready: async (p, ms) => {
        await p.waitForFunction(({ sid, fragments }) => {
          const root = document.querySelector('[data-testid="app-root"]');
          const transcript = document.querySelector(".main-chat .main-scroll");
          return root?.getAttribute("data-session") === sid && Boolean(transcript)
            && fragments.every((text) => transcript.innerText.includes(text));
        }, { sid: PINNED_SESSION.session_id, fragments: messages.map(message => message.content) }, { timeout: ms || 20000 });
        if (!connected.has(PINNED_SESSION.session_id)) throw new Error("pinned journey history has no ordered ready connection");
        if (issues.length) throw new Error("pinned journey history refused outbound traffic");
      },
    });
    await page.waitForTimeout(600);
    result = await fn();
  } catch (error) {
    runError = error;
  } finally {
    // Playwright has no unrouteWebSocket API. Disable this exact-SID predicate before closing
    // its sockets; every later connection follows the real backend path again.
    active = false;
    await Promise.all([...sockets].map(socket => socket.close().catch(() => issues.push("fixture socket close failed"))));
    try {
      await page.unroute("**/v1/sessions*");
      await page.unroute("**/v1/sessions/*/messages");
      await reopen(page, {
        label: `${theme} pinned conversation restore`,
        ready: (p, ms) => waitOrWarn(p, '[data-testid="app-root"]', `${theme} pristine first paint`, ms || 20000),
      });
      await page.waitForTimeout(800);
    } catch (error) {
      if (!runError) runError = error;
    }
    console.log(`[journey] ${theme} pinned history witness: ${JSON.stringify({ ordered_ready_connected: connected.has(PINNED_SESSION.session_id), messages: messages.length, fixture_issues: issues.length, fixture_active: active })}`);
  }
  if (runError) throw runError;
  if (issues.length) throw new Error("read-only pinned journey fixture failed");
  return result;
}

// Retained workspace/browse trees can both contain an overview. Grade only the single visible
// selected asset, open its real disclosure, and keep every existing exact-path comparison.
async function visibleSelectedAssetPath(page, label) {
  const all = page.locator('.kdna-workspace-host [data-testid="kdna-asset-overview"]');
  const visible = all.filter({ visible: true });
  const total = await all.count();
  const count = await visible.count();
  console.log(`[journey] ${label} overview witness: ${JSON.stringify({ total, visible: count })}`);
  if (count !== 1) {
    failures++;
    console.log(`  ❌ ${label}: expected exactly one visible selected asset overview`);
    return "";
  }
  const information = visible.locator(":scope > details.kdna-file-information");
  const summary = information.locator(":scope > summary");
  if (await information.count() !== 1 || await summary.count() !== 1 || !(await summary.isVisible().catch(() => false))) {
    failures++;
    console.log(`  ❌ ${label}: the selected asset has no unique visible file-information disclosure`);
    return "";
  }
  if (await information.getAttribute("open") === null &&
      !(await clickWait(page, '.kdna-workspace-host [data-testid="kdna-asset-overview"]:visible > .kdna-file-information > summary', `${label} file information`, 3000))) return "";
  const value = visible.locator(".kdna-file-path dd");
  if (await value.count() !== 1 || !(await value.isVisible().catch(() => false))) {
    failures++;
    console.log(`  ❌ ${label}: the selected asset has no unique visible path`);
    return "";
  }
  return (await value.innerText().catch(() => "")).trim();
}

async function sessionHeadAndPanelCheck(page, theme) {
  if (await page.locator(".main-title").count()) {
    failures++;
    console.log("  ❌ the title is still a centred top-strip element (D15)");
  }
  // Step 13 (D24, owner direction 2026-09-17): the header spans the WHOLE content column at the
  // WorkBuddy reference's proportions, so the old "title left == composer left" rule (D15) is
  // retired here too — keeping it would pin the title ~171px into a 1375px window, which is the
  // "更靠右、更小、更缩" the owner saw in the side-by-side. Measured as a proportion of the column:
  // the reference's session-name ink is 25/935 = 0.0267 from the column's left edge.
  const geom = await page.evaluate(() => {
    const title = document.querySelector('[data-testid="session-title"]');
    const chat = document.querySelector(".main-chat");
    if (!title || !chat) return null;
    const t = title.getBoundingClientRect();
    const col = chat.getBoundingClientRect();
    return {
      insetRatio: (t.left - col.left) / col.width,
      titleLeft: Math.round(t.left),
      colWidth: Math.round(col.width),
      text: (title.textContent || "").trim(),
    };
  });
  if (!geom || !geom.text) {
    failures++;
    console.log("  ❌ the conversation header is missing or untitled (D15)");
  } else if (Math.abs(geom.insetRatio - 0.0267) > 0.01) {
    failures++;
    console.log(
      `  ❌ the title's left inset is ${(geom.insetRatio * 100).toFixed(2)}% of the content column ` +
        `(${geom.titleLeft}px in ${geom.colWidth}px), reference 2.67% ±1% (D24)`,
    );
  } else {
    console.log(
      `  ✅ the title owns the content column's top-left at the reference's inset ` +
        `(${geom.text} @ ${(geom.insetRatio * 100).toFixed(2)}% of ${geom.colWidth}px, D24)`,
    );
  }
  const search = page.locator('[data-testid="session-action-search"]').first();
  // A missing control is a FINDING, not a crash: this harness also has to RUN against the
  // pre-step-5 frontend (the red side of the red→green control), where nothing here exists yet.
  const searchAria = await search.getAttribute("aria-label").catch(() => null);
  const searchTitle = await search.getAttribute("title").catch(() => null);
  if (searchAria && searchTitle) {
    console.log("  ✅ the head's action group is named, not a bare icon (D15)");
  } else {
    failures++;
    console.log("  ❌ the head's search button is missing an aria-label/title (D15)");
  }

  // D14 — the panel. Step 12 (D22): opened with ⌘⇧B, because the topbar toggle it used to click
  // now lives in the conversation header and is absent on an empty conversation.
  await toggleRailByKeyboard(page);
  if (!(await page.locator('[data-testid="rail-tabbar"]').isVisible().catch(() => false))) {
    failures++;
    console.log("  ❌ the panel could not be opened from the session screen (⌘⇧B, D22)");
    return;
  }
  await page.waitForTimeout(700);
  const noTabs = await page.locator('[data-testid="rail-no-tabs"]').count();
  // 阶段 17n (Owner 2026-09-21): the panel is the WORK SURFACE. It opens on a FACE (产物 here) and
  // states nothing of its own — 待审 / 运行中 / 产物 left for the HUD, and the docked head that
  // carried them is gone (the element count below is the keep-alive, however a status row is named).
  const face = await page.locator('[data-testid="rail-view-artifacts"]').isVisible().catch(() => false);
  const retiredDock = await page.locator('[data-testid^="rail-dock"], .rail-dock').count();
  if (face && !noTabs && !retiredDock) {
    console.log("  ✅ the panel opens on a face (成果) and states no status of its own (D14/17n)");
  } else {
    failures++;
    console.log(`  ❌ the panel opened wrong (face=${face}, retired-dock=${retiredDock}, empty-state=${noTabs}) (D14/17n)`);
  }
  let unnamed = 0;
  for (const sel of ['[data-testid="rail-view-list"]', '[data-testid="rail-add-view"]',
    '[data-testid="rail-maximize-toggle"]', '[data-testid="rail-close-panel"]']) {
    const button = page.locator(sel).first();
    if (!(await button.isVisible().catch(() => false))
        || !(await button.getAttribute("aria-label"))
        || !(await button.getAttribute("title"))) unnamed++;
  }
  if (unnamed === 0) {
    console.log("  ✅ every panel-strip control carries an aria-label and a Chinese title (D14)");
  } else {
    failures++;
    console.log(`  ❌ ${unnamed} panel-strip control(s) are unnamed or missing (D14)`);
  }
  // Step 12 (D23): the two-stop width switch is retired — the width is the user's to drag, and
  // the strip's button is now the maximize. Both halves are checked here.
  const railWidth = () => page.locator(".right-rail").first().evaluate((el) => Math.round(el.getBoundingClientRect().width));
  const before = await railWidth();
  const handle = page.locator('[data-testid="rail-resize-handle"]').first();
  const handleBox = await handle.boundingBox().catch(() => null);
  if (!handleBox) {
    failures++;
    console.log("  ❌ the panel has no drag handle at its left edge (D23)");
  } else {
    const gripX = handleBox.x + handleBox.width / 2;
    const gripY = handleBox.y + Math.min(200, handleBox.height / 2);
    await page.mouse.move(gripX, gripY);
    await page.mouse.down();
    await page.mouse.move(gripX - 120, gripY, { steps: 8 });
    await page.mouse.up();
    await page.waitForTimeout(300);
    const after = await railWidth();
    if (Math.abs(after - before - 120) <= 12) {
      console.log(`  ✅ the panel's left edge drags to any width (${before}px → ${after}px, D23)`);
    } else {
      failures++;
      console.log(`  ❌ the drag moved the panel by ${after - before}px, expected ~120 (${before}px → ${after}px)`);
    }
  }
  const maxToggle = page.locator('[data-testid="rail-maximize-toggle"]').first();
  await maxToggle.click();
  await page.waitForTimeout(400);
  const maximized = await page.locator(".main-chat").first().isVisible().catch(() => false);
  const sidebarKept = await page.locator(".sidebar").first().isVisible().catch(() => false);
  if (!maximized && sidebarKept) {
    console.log("  ✅ maximize hands the panel the area right of the sidebar and keeps the left rail (D23)");
  } else {
    failures++;
    console.log(`  ❌ maximize left the column visible (${maximized}) or dropped the left rail (${!sidebarKept}) (D23)`);
  }
  await shot(page, theme, "panel-maximized");
  await maxToggle.click();
  await page.waitForTimeout(400);
  if (!(await page.locator(".main-chat").first().isVisible().catch(() => false))) {
    failures++;
    console.log("  ❌ restore did not bring the conversation column back (D23)");
  }

  // 17n: the panel's DOORS are the way to a face from an empty panel. Reaching them is itself the
  // assertion — close the face the panel opened on, and the doors must be there to take you back.
  await clickWait(page, '[data-testid="rail-tab-close-artifacts"]', "the 成果 face's close button", 4000);
  await page.waitForTimeout(500);
  const doors = await page.locator('[data-testid="rail-doors"]').isVisible().catch(() => false);
  if (doors) {
    console.log("  ✅ closing the last face lands on the panel's doors, not on a blank room (17n)");
  } else {
    failures++;
    console.log("  ❌ closing the last face left no doors (17n)");
  }
  // The 文件 door lands on the real files tab (space scope + tree).
  await clickWait(page, '[data-testid="rail-door-files"]', "the panel's 文件 door", 4000);
  await page.waitForTimeout(700);
  const filesVisible = await page.locator('[data-testid="rail-view-files"]').isVisible().catch(() => false);
  const treeVisible = await page.locator('[data-testid="file-tree"]').isVisible().catch(() => false);
  if (filesVisible && treeVisible) {
    console.log("  ✅ the panel's 文件 door lands on the real 文件 face (space scope + tree, D14/17n)");
  } else {
    failures++;
    console.log(`  ❌ the 文件 door did not reach 文件 (view=${filesVisible}, tree=${treeVisible})`);
  }
  await shot(page, theme, "panel-home");
  await layoutCheck(page, "panel-home");
  await toggleRailByKeyboard(page);
  await page.waitForTimeout(400);
}

// Rail top (owner direction 2026-09-16, step 3): the identity row carries the brand mark and the
// two global tools; 新任务 is a NAV ROW (the solid accent button is gone); the KDNA row names its
// assets; the 连接器 row opens the EXISTING connectors/MCP panel; the empty state is actionable.
// Close whatever the last click opened (a dialog overlay, a popover backdrop). On the pre-D13
// frontend the KDNA starter card opens the create modal; a finding must not cascade into the
// steps that follow, and every step has to fail on its own reason.
async function dismissDialogs(page) {
  await page.keyboard.press("Escape").catch(() => {});
  for (const sel of ['[data-testid="create-kdna-modal"]', ".fixed.inset-0.z-30"]) {
    const overlay = page.locator(sel).first();
    if (await overlay.isVisible().catch(() => false)) {
      await overlay.click({ position: { x: 4, y: 4 }, timeout: 3000 }).catch(() => {});
      await page.waitForTimeout(300);
    }
  }
}

async function railTopCheck(page, theme) {
  const visible = async (sel) => page.locator(sel).first().isVisible().catch(() => false);
  const need = async (sel, label) => {
    if (!(await visible(sel))) {
      failures++;
      console.log(`  ❌ ${label} missing (${sel})`);
      return false;
    }
    return true;
  };
  const textOf = async (sel) => (await page.locator(sel).first().innerText().catch(() => "")) || "";

  await need('[data-testid="rail-top-tools"]', "rail global tools");
  await need('[data-testid="rail-top-phone"]', "phone/channels utility");
  await need('[data-testid="rail-top-notify"]', "rail notifications tool");
  await need('[data-testid="account-row"]', "account menu trigger");
  for (const id of ["rail-brand", "rail-top-search", "nav-tasks"]) {
    if (await page.locator(`[data-testid="${id}"]`).count()) {
      failures++;
      console.log(`  ❌ retired rail control ${id} is still rendered`);
    }
  }

  // Search is reachable through the ordinary account menu. No signed-in fixture is needed.
  if (await visible('[data-testid="account-row"]')) {
    const root = page.locator('[data-testid="app-root"]');
    const before = { surface: await root.getAttribute("data-surface"), session: await root.getAttribute("data-session") };
    await page.locator('[data-testid="account-row"]').first().click();
    const menu = page.locator('[data-testid="account-menu"]').first();
    if (!(await menu.isVisible().catch(() => false))) {
      failures++;
      console.log("  ❌ account trigger did not open its menu");
    } else {
      await menu.getByRole("button", { name: "搜索", exact: true }).click();
    }
    const input = page.locator('input[placeholder="搜索会话"]').first();
    if (await input.isVisible().catch(() => false)) {
      const focused = await input.evaluate((el) => el === document.activeElement).catch(() => false);
      if (focused) console.log("  ✅ account search opens the one search overlay, focused");
      else {
        failures++;
        console.log("  ❌ account search opened without focusing the search input");
      }
    } else {
      failures++;
      console.log("  ❌ account search did not open the search overlay");
    }
    await page.keyboard.press("Escape");
    await page.waitForTimeout(300);
    if (await input.count() ||
        (await root.getAttribute("data-surface")) !== before.surface ||
        (await root.getAttribute("data-session")) !== before.session) {
      failures++;
      console.log("  ❌ closing account search did not restore the same surface and conversation");
    }
  }
  if (await page.locator('[data-testid="recent-search"]').count()) {
    failures++;
    console.log("  ❌ search is still buried in the 最近 header");
  }

  // 新任务 is a row, not the solid accent block it replaced.
  if (await need('[data-testid="rail-new-task"]', "new-task row")) {
    const label = await textOf('[data-testid="rail-new-task"]');
    if (label.includes("新任务")) console.log("  ✅ 新任务 is a rail row");
    else {
      failures++;
      console.log(`  ❌ the primary row reads ${JSON.stringify(label)}`);
    }
    const style = await page
      .locator('[data-testid="rail-new-task"]')
      .first()
      .evaluate((el) => {
        const probe = document.createElement("div");
        probe.style.backgroundColor = "var(--accent)";
        probe.style.display = "none";
        document.body.appendChild(probe);
        const accent = getComputedStyle(probe).backgroundColor;
        const own = getComputedStyle(el).backgroundColor;
        probe.remove();
        return { accent, own };
      })
      .catch(() => null);
    if (style && style.accent === style.own) {
      failures++;
      console.log(`  ❌ the new-task row is still a solid accent block (${style.own})`);
    }
  }
  if (await page.locator(".newsplit-primary").count()) {
    failures++;
    console.log("  ❌ the retired solid accent button is still rendered");
  }

  // Step 10 (D20): the KDNA | WORK mode switch is the rail's one door into the panel now, and the
  // old 「KDNA 资产」 row must be gone with it (two entries for one surface is the duplication the
  // spec forbids). The switch sits BETWEEN the global tools and the navigation rows.
  if (await need('[data-testid="rail-mode-switch"]', "rail mode switch")) {
    const kdnaSeg = await textOf('[data-testid="rail-mode-kdna"]');
    const workSeg = await textOf('[data-testid="rail-mode-work"]');
    if (kdnaSeg.trim() === "KDNA" && workSeg.trim() === "WORK") {
      console.log("  ✅ the rail carries the KDNA | WORK mode switch");
    } else {
      failures++;
      console.log(`  ❌ the mode switch reads ${JSON.stringify(kdnaSeg)} / ${JSON.stringify(workSeg)}`);
    }
    const order = await page.evaluate(() => {
      const y = (s) => document.querySelector(s)?.getBoundingClientRect().y ?? null;
      return { tools: y('[data-testid="rail-top-tools"]'), sw: y('[data-testid="rail-mode-switch"]'), row: y('[data-testid="rail-new-task"]') };
    });
    if (order.tools !== null && order.sw !== null && order.row !== null && order.tools < order.sw && order.sw < order.row) {
      console.log(`  ✅ switch sits under the global tools and above 新任务 (${order.tools} < ${order.sw} < ${order.row})`);
    } else {
      failures++;
      console.log(`  ❌ the mode switch is not between the global tools and the row list: ${JSON.stringify(order)}`);
    }
  }
  if (await page.locator('[data-testid="nav-kdna"]').count()) {
    failures++;
    console.log("  ❌ the retired 「KDNA 资产」 nav row is still rendered (D12 rev)");
  }
  await need('[data-testid="nav-connectors"]', "connectors row");
  if (await visible('[data-testid="recent-header"]')) {
    const title = await textOf('[data-testid="recent-header"]');
    if (!title.includes("会话") || title.includes("最近")) {
      failures++;
      console.log(`  ❌ the conversation group has stale copy: ${JSON.stringify(title)}`);
    }
  }

  // The empty state tells the user what to do (only assertable on a backend with no conversations).
  if (await visible('[data-testid="rail-empty-hint"]')) {
    const hint = await textOf('[data-testid="rail-empty-hint"]');
    // Step 9: the sentence was shortened to fit ONE line in the 264px rail, so the second move
    // reads「说明需求」instead of「右侧描述」. Same requirement: name both moves on screen.
    if (hint.includes("新任务") && hint.includes("说明需求")) {
      console.log("  ✅ the empty state is actionable");
    } else {
      failures++;
      console.log(`  ❌ the empty state is not actionable: ${JSON.stringify(hint)}`);
    }
  } else {
    console.log("  (skip) empty state not on screen — this backend already has conversations");
  }
  await shot(page, theme, "rail-top");
}

// The 连接器 row must open the EXISTING connectors panel (连接器 + MCP 服务器 tabs), never a new page.
async function connectorsCheck(page, theme) {
  if (!(await clickWait(page, '[data-testid="nav-connectors"]', "connectors nav", 5000))) {
    failures++;
    console.log("  ❌ the 连接器 row is not clickable");
    return;
  }
  await shot(page, theme, "connectors-panel");
  await layoutCheck(page, "connectors-panel");
  const body = (await page.locator("body").innerText().catch(() => "")) || "";
  for (const expected of ["连接器", "MCP 服务器"]) {
    if (!body.includes(expected)) {
      failures++;
      console.log(`  ❌ the 连接器 entry did not land on the connectors panel (missing ${expected})`);
      return;
    }
  }
  console.log("  ✅ the 连接器 row lands on the existing connectors panel");
}

// Step 16 (D29/D30) + the door step 17 hangs on: the ⌘N → bell → 更新中心 → back-to-work journey,
// walked in one pass and in this order, because the three parts share state (the accelerator has to
// work while the menu is open; the menu is the only door to the update centre; the update centre has
// to hand the user back to the conversation). Every beat is REQUIRED: a failure here is a failure,
// not a skip — this is the path the owner will actually take.
async function newTaskNotifyUpdatesCheck(page, theme) {
  const mod = process.platform === "darwin" ? "Meta" : "Control";
  const sessionId = () => page.locator('[data-testid="app-root"]').getAttribute("data-session");
  const visible = (sel) => page.locator(sel).first().isVisible().catch(() => false);

  // Beat 1 — ⌘N from inside the composer starts a new task (D29). The draft must not follow: a new
  // task that opens holding the previous half-typed message is the "which task am I in?" defect.
  if (!(await visible(".composer textarea"))) {
    failures++;
    console.log("  ❌ ⌘N journey: no composer on the conversation surface");
    return;
  }
  const before = await sessionId();
  const box = page.locator(".composer textarea").first();
  await box.click();
  await box.fill("旅程草稿：这行字不该出现在新任务里");
  await page.keyboard.press(`${mod}+n`);
  await page.waitForTimeout(800);
  if ((await sessionId()) === before) {
    failures++;
    console.log(`  ❌ ⌘N did not start a new task (data-session stayed ${before})`);
  } else if ((await box.inputValue().catch(() => "?")) !== "") {
    failures++;
    console.log("  ❌ the new task opened holding the previous draft");
  } else {
    console.log("  ✅ ⌘N started a new task from inside the composer, with an empty draft");
  }
  await shot(page, theme, "new-task-shortcut");

  // Beat 2 — the bell is the two-row notification menu, and it is a real menu (D30).
  await clickWait(page, '[data-testid="rail-top-notify"]', "notification bell");
  if (!(await waitVisible(page, '[data-testid="notify-menu"]', "notification menu landing"))) {
    failures++;
    console.log("  ❌ the bell did not open a notification menu");
    return;
  }
  const rows = await page.locator('[data-testid="notify-menu"] [role="menuitem"]').count();
  if (rows !== 2) {
    failures++;
    console.log(`  ❌ the notification menu offers ${rows} rows, expected 收件箱 + 更新中心`);
  } else {
    console.log("  ✅ the bell opens a two-row notification menu (收件箱 / 更新中心)");
  }
  await shot(page, theme, "notify-menu");

  // Beat 3 — the accelerator still works with the menu OPEN, and the menu gets out of the way.
  const withMenu = await sessionId();
  await page.keyboard.press(`${mod}+n`);
  await page.waitForTimeout(800);
  if ((await sessionId()) === withMenu) {
    failures++;
    console.log("  ❌ ⌘N inside the open notification menu did not start a new task");
  } else if (await visible('[data-testid="notify-menu"]')) {
    failures++;
    console.log("  ❌ the notification menu stayed open over the new task");
  } else {
    console.log("  ✅ ⌘N from inside the open menu started a task and closed the menu");
  }

  // Beat 4 — the menu's second row is the update centre, and the door really leads there.
  await clickWait(page, '[data-testid="rail-top-notify"]', "notification bell (second visit)");
  if (!(await clickWait(page, '[data-testid="notify-menu-updates"]', "更新中心 row", 8000))) {
    failures++;
    console.log("  ❌ the notification menu has no working 更新中心 row");
    return;
  }
  if (!(await visible('[data-testid="update-center"]'))) {
    failures++;
    console.log("  ❌ the 更新中心 row did not open the update centre");
    return;
  }
  if ((await page.locator('[data-testid="app-root"]').getAttribute("data-surface")) !== "updates") {
    failures++;
    console.log("  ❌ the update centre is not the active surface");
  }

  // Beat 5 — run the REAL check. In this harness the window has no updater (the vite shell), so the
  // honest answer is "there is no channel to check" — and the one answer that must never appear is
  // 已是最新, which D30 exists to stop a failed check from printing.
  await clickWait(page, '[data-testid="update-check"]', "check for updates");
  await page.waitForTimeout(1200);
  const body = ((await page.locator('[data-testid="update-center"]').innerText().catch(() => "")) || "");
  if (body.includes("已是最新")) {
    failures++;
    console.log("  ❌ the update centre answered 已是最新 without a channel ever answering");
  }
  if (!(await visible('[data-testid="update-unsupported"]'))) {
    failures++;
    console.log("  ❌ the real check did not report that this window has no update channel");
  } else if (!(await visible('[data-testid="update-center-unsupported"]'))) {
    failures++;
    console.log("  ❌ the update centre does not name the missing channel before the check");
  } else {
    console.log("  ✅ the update centre ran a real check and said it has no channel — never 已是最新");
  }
  await shot(page, theme, "update-centre");
  await layoutCheck(page, "update-centre");

  // Beat 6 — back to the conversation, through the rail row a user would press.
  if (!(await clickWait(page, '[data-testid="rail-new-task"]', "新任务 row"))) {
    failures++;
    console.log("  ❌ the update centre offers no way back to the conversation");
    return;
  }
  if (!(await visible('[data-testid="composer-row"]'))) {
    failures++;
    console.log("  ❌ 新任务 did not return to the conversation surface");
  } else {
    console.log("  ✅ back on the conversation surface from the update centre");
  }
}

// 阶段 1 ②: the employee roster against the REAL backend. This checkout's state dir has no
// employees.json, so the honest result is the empty state — and the beat asserts exactly that,
// against the endpoint's OWN answer (never a guess from the UI): the rail row exists, it opens the
// roster, the empty state has its dedicated creation form and a disclosed CLI alternative.
// A machine WITH employees shows rows instead; the check reads `/v1/employees` first and
// asserts the copy that matches what the backend actually returned.
async function employeeRosterCheck(page, theme) {
  const real = await fetch(`${BACKEND_URL}/v1/employees`, {
    headers: { "X-Kdna-Work-Token": TOKEN },
  })
    .then((r) => (r.ok ? r.json() : null))
    .catch(() => null);
  if (!real || real.ok !== true) {
    failures++;
    console.log("  ❌ /v1/employees did not answer — the roster has nothing honest to show");
    return;
  }

  if (!(await clickWait(page, '[data-testid="nav-employees"]', "员工 row", 5000))) {
    failures++;
    console.log("  ❌ the 员工 row is not clickable");
    return;
  }
  await shot(page, theme, "employee-roster");
  await layoutCheck(page, "employee-roster");
  const surface = page.locator('[data-testid="employee-roster"]').first();
  if (!(await surface.isVisible().catch(() => false))) {
    failures++;
    console.log("  ❌ the 员工 row did not open the roster surface");
    return;
  }

  const count = Number(real.count ?? (real.employees || []).length);
  if (count === 0) {
    const empty = surface.locator('[data-testid="employee-roster-empty"]');
    const intro = surface.locator('[data-testid="work-home-intro-employees"]');
    const heading = intro.getByRole("heading", { level: 2, name: "让专业员工各司其职，持续推进工作", exact: true });
    const description = (await intro.locator(".kdna-page-intro-description").innerText().catch(() => "")).trim();
    if (await empty.count() !== 1 || await heading.count() !== 1 || !(await heading.isVisible().catch(() => false)) ||
        description !== "为不同职责配置员工，在这里查看工作进展、日常安排和需要你处理的事项。" ||
        await surface.locator('[data-testid="employee-roster-error"]').count()) {
      failures++;
      console.log("  ❌ the backend has no employees but the roster does not say so honestly");
      return;
    }
    const initiallyHiddenForm = surface.locator('[data-testid="employee-create"]');
    if (await initiallyHiddenForm.count() !== 1 || await initiallyHiddenForm.isVisible() || await initiallyHiddenForm.getAttribute("hidden") === null) {
      failures++;
      console.log("  ❌ the empty roster opened its create form before the explicit action");
    }
    const create = surface.locator('[data-testid="employee-create-open"]');
    if (await create.count() !== 1 || !(await create.isVisible().catch(() => false)) || (await create.innerText()).trim() !== "添加员工" ||
        !(await clickWait(page, '[data-testid="employee-create-open"]', "empty roster Add employee", 5000))) {
      failures++;
      console.log("  ❌ the empty roster has no usable explicit Add employee action");
      return;
    }
    if (!(await empty.isVisible().catch(() => false))) {
      failures++;
      console.log("  ❌ the explicit empty-roster action did not reveal its setup form");
      return;
    }
    if (!(await clickWait(page, '[data-testid="employee-roster-empty"] details summary', "employee setup disclosure", 5000))) {
      failures++;
      console.log("  ❌ the empty roster has no setup disclosure");
    }
    const text = (await empty.innerText().catch(() => "")) || "";
    if (!text.includes("在下面的表单里直接创建，或用命令行：") || !text.includes("python -m coworker.employees create")) {
      failures++;
      console.log(`  ❌ the empty roster does not tell the user how to create one: ${JSON.stringify(text.slice(0, 80))}`);
    } else {
      console.log("  ✅ the empty roster says so and names the CLI command (matches /v1/employees)");
    }
    if (await page.locator('[data-testid="employee-roster-list"]').count()) {
      failures++;
      console.log("  ❌ an empty roster still renders a list");
    }
    const form = surface.locator('[data-testid="employee-create"]');
    if ((await form.count()) !== 1 || !(await form.isVisible().catch(() => false))) {
      failures++;
      console.log("  ❌ the empty roster does not have exactly one dedicated employee creation form");
    } else {
      for (const id of ["employee-create-name", "employee-create-persona", "employee-create-submit"]) {
        if (!(await form.locator(`[data-testid="${id}"]`).isVisible().catch(() => false))) {
          failures++;
          console.log(`  ❌ the dedicated employee creation form has no ${id}`);
        }
      }
      if (!(await form.locator('[data-testid="employee-create-submit"]').isDisabled().catch(() => false))) {
        failures++;
        console.log("  ❌ the blank employee creation form permits submission");
      }
    }
  } else {
    const rows = await page.locator('[data-testid^="employee-row-"]').count();
    if (rows !== count) {
      failures++;
      console.log(`  ❌ /v1/employees reports ${count} employees but the roster drew ${rows} rows`);
    } else {
      console.log(`  ✅ the roster drew ${rows} row(s), matching /v1/employees`);
    }
  }

  // The empty state's one dedicated creation form is the accepted writer. The remaining roster
  // still has no write-looking controls; a populated roster has no exemption.
  for (const word of ["新建", "编辑", "保存", "删除", "归档"]) {
    const forbidden = await surface.locator(`button:has-text("${word}")`).evaluateAll(
      (nodes, allowEmptyCreate) => nodes.filter(node => !(allowEmptyCreate && node.closest('[data-testid="employee-create"]'))).length,
      count === 0,
    );
    if (forbidden) {
      failures++;
      console.log(`  ❌ the roster offers a write-looking control (${word})`);
    }
  }
}

// 阶段 10 (D36): 派活 against the REAL backend. This checkout has dispatched nothing, so the honest
// result is the empty state — and the beat asserts exactly that, against the endpoint's OWN answer
// (never a guess from the UI): the global phone utility opens the remote hub, the channels return
// icon restores that hub, and the copy matches whatever `/v1/tasks` actually returned. A
// machine WITH dispatched tasks shows rows instead; the beat counts them and compares.
async function dispatchedTasksCheck(page, theme) {
  const real = await fetch(`${BACKEND_URL}/v1/tasks`, {
    headers: { "X-Kdna-Work-Token": TOKEN },
  })
    .then((r) => (r.ok ? r.json() : null))
    .catch(() => null);
  if (!real || real.ok !== true) {
    failures++;
    console.log("  ❌ /v1/tasks did not answer — the surface has nothing honest to show");
    return;
  }

  if (!(await clickWait(page, '[data-testid="rail-top-phone"]', "phone/channels utility", 5000))) {
    failures++;
    console.log("  ❌ the phone/channels utility is not clickable");
    return;
  }
  await shot(page, theme, "dispatched-tasks");
  await layoutCheck(page, "dispatched-tasks");
  const surface = page.locator('[data-testid="tasks-surface"]').first();
  if (!(await surface.isVisible().catch(() => false)) ||
      (await page.locator('[data-testid="app-root"]').getAttribute("data-surface")) !== "tasks") {
    failures++;
    console.log("  ❌ the phone utility did not select the tasks surface");
    return;
  }
  if (await page.locator('[data-testid="tasks-error"]').count()) {
    failures++;
    console.log("  ❌ the task surface reports an endpoint error although /v1/tasks answered");
    return;
  }

  for (const id of ["phone-connections", "remote-channels"]) {
    if (!(await page.locator(`[data-testid="${id}"]`).isVisible().catch(() => false))) {
      failures++;
      console.log(`  ❌ the remote hub has no ${id}`);
    }
  }
  for (const id of ["tasks-compose", "tasks-input", "tasks-send", "nav-tasks"]) {
    if (await page.locator(`[data-testid="${id}"]`).count()) {
      failures++;
      console.log(`  ❌ the remote hub still renders retired ${id}`);
    }
  }

  if (!(await clickWait(page, '[data-testid="remote-channels"]', "remote channels settings", 5000)) ||
      !(await waitVisible(page, '[data-testid="channels-section"]', "channels settings landing")) ||
      (await page.locator('[data-testid="app-root"]').getAttribute("data-surface")) !== "settings") {
    failures++;
    console.log("  ❌ the remote hub's channels control did not select the channels settings");
  } else if (!(await clickWait(page, '.page-back[aria-label="手机与渠道"]', "channels return icon", 2000)) ||
      !(await waitVisible(page, '[data-testid="tasks-surface"]', "phone/channels return landing")) ||
      (await page.locator('[data-testid="app-root"]').getAttribute("data-surface")) !== "tasks" ||
      !(await page.locator('[data-testid="phone-connections"]').isVisible().catch(() => false)) ||
      await page.locator('[data-testid="channels-section"]').count()) {
    failures++;
    console.log("  ❌ the channels return icon did not restore the phone/channels hub");
  }

  const count = (real.tasks || []).length;
  if (count === 0) {
    if (!(await page.locator('[data-testid="tasks-empty"]').first().isVisible().catch(() => false))) {
      failures++;
      console.log("  ❌ /v1/tasks returned nothing but the surface does not say so honestly");
      return;
    }
    if (await page.locator('[data-testid="tasks-list"]').count()) {
      failures++;
      console.log("  ❌ an empty task list still renders rows");
      return;
    }
    console.log("  ✅ the task surface says nothing is dispatched (matches /v1/tasks)");
  } else {
    const rows = await page.locator('[data-testid^="task-row-"]').count();
    if (rows !== count) {
      failures++;
      console.log(`  ❌ /v1/tasks reports ${count} tasks but the surface drew ${rows} rows`);
    } else {
      console.log(`  ✅ the task surface drew ${rows} row(s), matching /v1/tasks`);
    }
  }

  // 继续 must really open that task's OWN thread — this is the P0 the gate had been blind to
  // (audit 2026-09-19). The old beat stopped at "the surface drew N rows", so a click that opened
  // `__task__<id>` and was then dragged back to the previous conversation ~30ms later (the code
  // surface is opt-IN and OFF by factory default, while task threads are pinned to it) read as
  // a pass. The gate now clicks and verifies the ACTIVE conversation, over time.
  // The FIRST row that is actually openable, exactly how the GUI picks it: a task with a
  // session id, and the persona that session was pinned to (the desktop's own entry leaves
  // `session_agent` empty until the run starts one, which the GUI reads as the code form).
  const openable = real.tasks.find((t) => t.session_id);
  const expectedAgent = (openable && (openable.session_agent || "code")) || "";
  if (!openable) {
    // No dispatch here has a thread yet (a queued task is "no workspace" or "not started"), so
    // there is nothing to open. Said out loud rather than silently skipped — this checkout's
    // default state is exactly this, and the e2e suite (tasks-surface.spec.ts) is what pins the
    // click against a pinned backend answer.
    console.log("  ⚠️  no dispatched task on this machine carries a session yet — 继续 not exercised here");
  } else {
    const shell = page.locator('[data-testid="app-root"]');
    const before = await shell.getAttribute("data-session");
    const clicked = await clickWait(page, `[data-testid="task-open-${openable.task_id}"]`, "任务继续", 5000);
    if (!clicked) {
      failures++;
      console.log(`  ❌ 继续 (${openable.task_id}) is not clickable`);
    } else {
      // The thread must HOLD. Sampling across ~1.5s is the whole point: the regression was a
      // bounce, so a single read right after the click would have caught the "open" half of it.
      const observations = [];
      for (let i = 0; i < 15; i++) {
        observations.push({
          session: await shell.getAttribute("data-session"),
          agent: await shell.getAttribute("data-agent"),
        });
        await page.waitForTimeout(100);
      }
      const sessions = [...new Set(observations.map((o) => o.session))];
      const agents = [...new Set(observations.map((o) => o.agent))];
      if (sessions.length !== 1 || sessions[0] !== openable.session_id) {
        failures++;
        console.log(
          `  ❌ 继续 did not hold the task's thread: wanted [${openable.session_id}] the whole time, ` +
            `saw ${JSON.stringify(sessions)} (before=${before})`,
        );
      } else if (agents.length !== 1 || agents[0] !== expectedAgent) {
        failures++;
        console.log(
          `  ❌ the task thread opened on agent ${JSON.stringify(agents)}, expected [${expectedAgent}] ` +
            `(as reported by /v1/tasks)`,
        );
      } else {
        console.log(
          `  ✅ 继续 opened ${openable.session_id} on agent ${expectedAgent} and it stayed open for 1.5s`,
        );
        await shot(page, theme, "dispatched-task-thread");
        await layoutCheck(page, "dispatched-task-thread");
      }
      // Leave the beat on the 派活 surface it found, so the next beat starts where it always did.
      if (!(await clickWait(page, '[data-testid="rail-top-phone"]', "phone utility (return)", 5000)) ||
          !(await waitVisible(page, '[data-testid="tasks-surface"]', "task thread return landing")) ||
          (await shell.getAttribute("data-surface")) !== "tasks") {
        failures++;
        console.log("  ❌ returning from the task thread did not select the phone/channels hub");
      }
    }
  }

  // Left standing on the 派活 surface, exactly like the roster beat leaves the app on its own
  // surface: the next beat (the rail's mode switch → the panel) does not depend on where we are.
}

// Step 17 (D31): the 浏览器 tab reads `/v1/browser/state` — the state of the browser the assistant
// actually drives — instead of pretending to embed a page. Driven here UNPINNED, against the real
// backend and the real endpoint, because that is the one thing the visual gate cannot prove (it pins
// the state on purpose so its assertions are about rendering, never about what this machine happens
// to be browsing). The tab's verdict is compared against the endpoint's OWN answer.
async function browserTabCheck(page, theme) {
  const visible = (sel) => page.locator(sel).first().isVisible().catch(() => false);
  const real = await fetch(`${BACKEND_URL}/v1/browser/state`, {
    headers: { "X-Kdna-Work-Token": TOKEN },
  })
    .then((r) => r.json())
    .catch(() => null);
  if (!real) {
    failures++;
    console.log("  ❌ /v1/browser/state did not answer — the 浏览器 tab has nothing honest to show");
    return;
  }

  await toggleRailByKeyboard(page);
  if (!(await visible(".right-rail"))) {
    failures++;
    console.log("  ❌ the side panel did not open for the 浏览器 tab");
    return;
  }
  await clickWait(page, '[data-testid="rail-add-view"]', "view picker (+)");
  if (!(await clickWait(page, '[data-testid="rail-add-browser"]', "浏览器 view in +", 8000))) {
    failures++;
    console.log("  ❌ 浏览器 is not in the + menu");
    return;
  }
  if (!(await waitVisible(page, '[data-testid="browser-view"]', "browser view landing"))) {
    failures++;
    console.log("  ❌ 浏览器 renders no view");
    return;
  }
  if (await visible('[data-testid="rail-view-placeholder-browser"]')) {
    failures++;
    console.log("  ❌ 浏览器 is still the 待接入 placeholder (D31 wired it)");
  }

  // The UI must agree with the endpoint: 浏览中 exactly when the backend says open.
  const status = ((await page.locator('[data-testid="browser-status"]').first().innerText().catch(() => "")) || "").trim();
  const wantsOpen = status.includes("浏览中");
  if (wantsOpen !== !!real.open) {
    failures++;
    console.log(
      `  ❌ 浏览器 says ${JSON.stringify(status)} but /v1/browser/state says open=${real.open} (status=${real.status})`,
    );
  } else if (real.open) {
    if (!(await visible('[data-testid="browser-url"]'))) {
      failures++;
      console.log("  ❌ 浏览器 is open per the backend but shows no URL");
    } else {
      const shown = ((await page.locator('[data-testid="browser-url"]').first().innerText().catch(() => "")) || "").trim();
      if (shown !== real.url) {
        failures++;
        console.log(`  ❌ 浏览器 shows ${JSON.stringify(shown)} but the backend's url is ${JSON.stringify(real.url)}`);
      } else {
        console.log("  ✅ 浏览器 shows the live browser session the backend reports");
      }
    }
  } else if (!(await visible('[data-testid="browser-empty"]'))) {
    failures++;
    console.log("  ❌ 浏览器 is closed per the backend but does not say so");
  } else {
    console.log("  ✅ 浏览器 reads the real /v1/browser/state (no session open) and says so");
  }

  // The system-browser row must name the channel this window really has. In a vite dev window that
  // is a plain browser tab; the row must not promise the desktop shell's opener (it ships none).
  const channel = ((await page.locator('[data-testid="browser-channel"]').first().innerText().catch(() => "")) || "").trim();
  if (!channel.includes("标签页")) {
    failures++;
    console.log(`  ❌ 浏览器 does not name its real system-open channel (got ${JSON.stringify(channel)})`);
  } else {
    console.log("  ✅ 浏览器 names the system-browser channel it really has");
  }
  await shot(page, theme, "browser-tab");
  await layoutCheck(page, "browser-tab");

  // Leave the panel shut, so the sections after this one see the screen they expect.
  await toggleRailByKeyboard(page);
}

// Step 18 (D32): the 终端 tab, walked the way a user reaches it.
//
// This harness runs the app in a BROWSER, and a browser has no local shell — so the honest thing
// to assert here is the admission: the tab says this window has no terminal, names where one does
// exist, and does NOT draw a console. (The visual gate measures the wired-up tab against an
// injected shell; the real pty is proven by `src-tauri/tests/terminal_pty.rs`.)
async function terminalTabCheck(page, theme) {
  const visible = (sel) => page.locator(sel).first().isVisible().catch(() => false);
  await toggleRailByKeyboard(page);
  if (!(await visible(".right-rail"))) {
    failures++;
    console.log("  ❌ the side panel did not open for the 终端 tab");
    return;
  }
  await clickWait(page, '[data-testid="rail-add-view"]', "view picker (+)");
  if (!(await clickWait(page, '[data-testid="rail-add-terminal"]', "终端 view in +", 8000))) {
    failures++;
    console.log("  ❌ 终端 is not in the + menu");
    return;
  }
  if (!(await waitVisible(page, '[data-testid="terminal-unavailable"]', "terminal panel landing"))) {
    failures++;
    console.log("  ❌ 终端 does not say anything in a window with no pty");
  } else {
    const text = ((await page.locator('[data-testid="terminal-unavailable"]').first()
      .innerText().catch(() => "")) || "").trim();
    if (!text.includes("这个窗口没有终端") || !text.includes("桌面应用")) {
      failures++;
      console.log(`  ❌ 终端 does not state the honest boundary (got ${JSON.stringify(text.slice(0, 60))})`);
    } else {
      console.log("  ✅ 终端 says this window has no terminal, and names where one exists");
    }
  }
  if (await visible('[data-testid="terminal-host"]')) {
    failures++;
    console.log("  ❌ 终端 drew a console in a window with no pty");
  }
  if (await visible('[data-testid="rail-view-placeholder-terminal"]')) {
    failures++;
    console.log("  ❌ 终端 is still the 待接入 placeholder (D32 wired it)");
  }
  await shot(page, theme, "terminal-tab");
  await layoutCheck(page, "terminal-tab");
  // Leave the panel shut, so the sections after this one see the screen they expect.
  await toggleRailByKeyboard(page);
}

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch();

  for (const theme of ["light", "dark"]) {
    console.log(`\n=== THEME: ${theme} ===`);
    step = 0;

    // Reset activation so each theme starts from the same clean state.
    try {
      await fetch(`${BACKEND_URL}/v1/kdna/deactivate`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Kdna-Work-Token": TOKEN },
        body: "{}",
      });
    } catch { /* non-fatal */ }

    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await ctx.newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push(String(e).slice(0, 200)));

    await page.addInitScript((t) => {
      try {
        localStorage.clear();
        localStorage.setItem("openwork-theme", t);
        localStorage.setItem("openwork-language", "zh");
      } catch {}
    }, theme);

    // Navigate to KDNA panel
    // The first screen under test is the EMPTY install's, so its inputs are pinned rather than
    // taken from whatever the machine happens to have. Until step 12 this section read the real
    // session list — on a developer's machine that is their own last conversation, and the D13
    // assertions then measured a transcript while claiming to measure the first screen (found
    // 2026-09-17 while adding D22/D23). The visual gate already pins these two; the journey did not.
    await page.route("**/v1/sessions*", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: '{"sessions":[]}' }));
    await page.route("**/v1/workspaces/recent", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: '{"workspaces":[]}' }));
    // Wait for the screen to EXIST before measuring it. A fixed 2s sleep is what turned a slow
    // boot on a loaded machine into "the starter row has 0 chips" / "could not measure the
    // hero" — a product finding manufactured by the harness (2026-09-17, step 12).
    // 阶段 A 收口 补 (2026-09-21): the two 30s budgets are unchanged, but they are now inside the
    // shared bounded loop, so a boot that does not come up is retried with a fresh navigation and
    // then NAMED (`NavFailure`: the url, the bound, every attempt's reason) instead of leaving the
    // beats to measure a splash screen.
    await openPage(page, BASE, { label: `${theme} boot`, ready: journeyAppReady });
    await page.waitForTimeout(600);
    await assertTarget(page);

    // D1: the first screen must be usable — no configuration gate in front of it.
    if (await page.locator(".gate-overlay").isVisible().catch(() => false)) {
      failures++;
      console.log("  ❌ folder gate shown on the first screen (D1)");
    } else {
      console.log("  ✅ first screen is usable (no folder gate)");
    }

    // Rail top (step 3): identity row + the two global tools, 新任务 as a row, KDNA 资产,
    // 首屏降噪 (step 4): three layers, three chips, no cards/lede/footer hint line. Runs on the
    // pristine first paint — the rail steps below move the screen.
    await firstScreenCheck(page, theme);
    // The rest of the journey is about the LIVE backend (the KDNA panel, the activation path), so
    // the pins come off as soon as the first screen has been measured.
    await page.unroute("**/v1/sessions*");
    await page.unroute("**/v1/workspaces/recent");

    // Step 5 (D14/D15): the conversation header owns the column's top-left, and the panel opens
    // with content instead of a blank "no views" room.
    // Step 8 (D18): this one runs on a pinned conversation — an empty first screen has no head.
    await withPinnedConversation(page, theme, () => sessionHeadAndPanelCheck(page, theme));

    // Rail top (step 3): identity row + the two global tools, 新任务 as a row, KDNA 资产,
    // 连接器 → the existing connectors/MCP panel, and an actionable empty state.
    await railTopCheck(page, theme);
    // Step 16 (D29/D30): ⌘N → the notification menu → the update centre → a REAL check → back to
    // the conversation. Runs on the session surface (the door needs the composer), so it sits
    // between the rail-top walk and the 连接器 walk — both of which assume where the other leaves off.
    await newTaskNotifyUpdatesCheck(page, theme);
    // Step 17 (D31): the 浏览器 tab against the REAL `/v1/browser/state` (the visual gate pins that
    // endpoint on purpose; this beat is what keeps the real one exercised).
    await browserTabCheck(page, theme);
    // Step 18 (D32): the 终端 tab. This window has no local shell, so the beat asserts the honest
    // admission (and that nothing pretends to be a console).
    await terminalTabCheck(page, theme);
    await connectorsCheck(page, theme);
    // 阶段 1 ②: the employee roster — the rail row, the surface, and the empty-state copy read
    // against the REAL /v1/employees answer (this state dir has no employees.json).
    await employeeRosterCheck(page, theme);
    // 阶段 10 (D36): the 派活 surface against the REAL /v1/tasks answer (this state dir has
    // dispatched nothing, so the honest result is the empty state + remote connections).
    await dispatchedTasksCheck(page, theme);

    // The panel is reached through the rail's mode switch, exactly as a user reaches it (D20).
    const panelReached = await clickWait(page, '[data-testid="rail-mode-kdna"]', "KDNA panel via mode switch", 6000);
    if (!panelReached) {
      failures++;
      console.log("  ❌ KDNA panel unreachable from the first screen");
    }
    await page.waitForTimeout(1000);
    await shot(page, theme, "panel-entry");
    await layoutCheck(page, "panel-entry");

    if (!(await page.locator('[data-testid="kdna-panel"]').isVisible().catch(() => false)) ||
        (await page.locator('[data-testid="app-root"]').getAttribute("data-surface")) !== "kdna") {
      failures++;
      console.log("  ❌ the mode switch did not select the existing KDNA panel");
    }

    // Reach the retained protocol browser through real UI controls. The default KDNA
    // creation/library surfaces are local previews; they cannot stand in for activation.
    const protocolRequests = [];
    const recordProtocolRequest = request => {
      const pathname = new URL(request.url()).pathname;
      if (request.method() === "POST" && /^\/v1\/kdna\/(sample\/install|inspect|validate|plan-load|activate)$/.test(pathname)) {
        protocolRequests.push({ pathname, confirmed: pathname.endsWith("/activate") ? request.postDataJSON()?.confirmed : undefined });
      }
    };
    page.on("request", recordProtocolRequest);
    const browseReached = await protocolBrowseFromEmptyJudgment(page);
    let samplePath = "";
    if (!browseReached) {
      failures++;
      console.log("  ❌ the retained protocol browser is unreachable through judgment -> manual form -> Back");
    } else {
      const loadSample = page.locator('.kdna-workspace-host button').filter({ hasText: /^载入示例$/ });
      const emptySample = await loadSample.isVisible().catch(() => false);
      if (emptySample) {
        if (!(await clickWait(page, '.kdna-workspace-host button:has-text("载入示例")', "install bundled judgment sample", 5000))) failures++;
      } else {
        // The next theme retains the installed file, while the activation reset above
        // clears only the ledger. Exercise that real installed-asset path as well.
        if (!(await clickWait(page, '.kdna-workspace-host [data-testid="kdna-asset-row"]:has-text("judgment.kdna")', "installed sample judgment", 5000)) ||
            !(await clickWait(page, '[data-testid="kdna-contract-details"] summary', "sample consumption checks", 3000)) ||
            !(await clickWait(page, '[data-testid="kdna-contract-details"] button[title="查看"]', "inspect installed sample", 5000)) ||
            !(await clickWait(page, '[data-testid="kdna-contract-details"] button[title="校验"]', "validate installed sample", 5000)) ||
            !(await clickWait(page, '.kdna-workspace-host button:has-text("授权加载…")', "review installed sample LoadPlan", 5000))) failures++;
      }
      const confirm = '.kdna-workspace-host button:has-text("确认并激活")';
      const gateVisible = await waitVisible(page, confirm, "explicit sample authorization gate");
      samplePath = await visibleSelectedAssetPath(page, `${theme} sample authorization`);
      const before = await activationLedger();
      if (!gateVisible || !samplePath || !before || before.active_record || protocolRequests.some(request => request.pathname.endsWith("/activate"))) {
        failures++;
        console.log("  ❌ the sample did not reach an unactivated, path-bound explicit authorization gate");
      }
      for (const action of ["inspect", "validate", "plan-load", ...(emptySample ? ["sample/install"] : [])]) {
        if (!protocolRequests.some(request => request.pathname === `/v1/kdna/${action}`)) {
          failures++;
          console.log(`  ❌ the real sample flow never requested ${action}`);
        }
      }
      await shot(page, theme, "auth-gate");
      await layoutCheck(page, "auth-gate");
      if (!gateVisible || !(await clickWait(page, confirm, "confirm sample activation", 5000))) {
        failures++;
        console.log("  ❌ the explicit activation confirmation could not be used");
      } else {
        await page.waitForTimeout(4000);
        const after = await activationLedger();
        const activates = protocolRequests.filter(request => request.pathname.endsWith("/activate"));
        if (activates.length !== 1 || activates[0].confirmed !== true || !after?.active_record || after.active_record.path !== samplePath) {
          failures++;
          console.log("  ❌ explicit confirmation did not activate exactly the selected real sample");
        } else console.log(`  ✅ ${emptySample ? "freshly installed" : "already installed"} sample activated only after explicit confirmation`);
        await shot(page, theme, "activated");
        await layoutCheck(page, "activated");
      }
    }
    page.off("request", recordProtocolRequest);

    // D6 rev (owner direction 2026-09-16) put the activated judgment in the conversation header as
    // a chip. Step 13 (D24, owner direction 2026-09-17) RETIRED that chip — "我们不需要显示判断
    // 资产" — so this step now asserts the opposite of what it used to: after a real activation the
    // header must carry NO chip, and the panel must still start CLOSED. The standing fact keeps a
    // home (the panel's 判断 view, one click away) and per-turn attribution rides the message
    // identity row; what is gone is the second, always-on copy of one fact in the chrome.
    // Step 10 (D20) moved the way back. The rail's 新任务 row is WORK-ONLY now (KDNA mode is the
    // asset workbench: "kdna 模式下页面显示 kdna 相关的资产创建和资产管理"), so from the panel the
    // door back to the conversation is the mode switch's WORK segment. The old row is kept as a
    // fallback so this step still describes the journey on a build that has only one of the two.
    const backViaSwitch = await clickWait(page, '[data-testid="rail-mode-work"]', "back to WORK", 3000);
    if (!backViaSwitch) {
      await clickWait(
        page,
        '[data-testid="rail-new-task"], button:has-text("新任务"), button:has-text("New task")',
        "back to the conversation",
        5000,
      );
    }
    await page.waitForTimeout(1200);
    const railOpen = await page.locator(".right-rail").isVisible().catch(() => false);
    if (railOpen) {
      // This route explicitly opened the judgment viewer before the manual form.
      // Its remembered state is user input; verify the close control, rather than
      // mislabel that deliberate opening as a first-paint default regression.
      await toggleRailByKeyboard(page);
      if (await page.locator(".right-rail").isVisible().catch(() => false)) {
        failures++;
        console.log("  ❌ the explicitly opened judgment viewer could not be closed");
      }
    } else {
      console.log("  ✅ the conversation returned with its viewer closed");
    }
    const chip = page.locator('[data-testid="judgment-chip"], .judgment-chip');
    if ((await chip.count()) > 0) {
      // D24: the chip is a stop-list entry now. A REAL activation just happened, which is exactly
      // the state it used to appear in — so this is the strictest possible place to assert it gone.
      failures++;
      const chipText = await chip.first().innerText().catch(() => "");
      console.log(`  ❌ the retired 判断 chip came back after activation (D24): ${JSON.stringify(chipText.slice(0, 40))}`);
      await shot(page, theme, "judgment-chip-returned");
      await layoutCheck(page, "judgment-chip-returned");
    } else {
      console.log("  ✅ no 判断 chip in the header after a real activation (D24 retired it)");
      // The fact is still reachable — one click away, in the panel the user opens on purpose. The
      // panel is opened with ⌘⇧B, which works from ANY state (the head's own toggle only exists
      // once a conversation has turns), and then its 判断 tab is opened from the tab bar.
      await page.keyboard.press("Meta+Shift+B");
      await page.waitForTimeout(900);
      if (!(await page.locator(".right-rail").isVisible().catch(() => false))) {
        failures++;
        console.log("  ❌ ⌘⇧B did not open the panel, so the standing judgment has no door (D24)");
      } else {
        // Reaching the 判断 view is an explicit path now (open the panel, then the `+` menu's 判断
        // entry) — the panel opens on 成果, and nothing here pretends the fact is on screen again.
        await clickWait(page, '[data-testid="rail-add-view"]', "open the add-view menu", 3000);
        await clickWait(page, '[data-testid="rail-add-kdna"]', "open the 判断 view", 3000);
        await page.waitForTimeout(900);
        const kdnaTab = await page
          .locator('[data-testid="rail-tab-kdna"]')
          .getAttribute("aria-pressed")
          .catch(() => null);
        const active = await page.locator('[data-testid="rail-kdna-active"]').isVisible().catch(() => false);
        if (kdnaTab === "true" && active) {
          console.log("  ✅ the standing judgment is one panel away, on the 判断 tab (D24)");
        } else {
          failures++;
          console.log(`  ❌ the panel's 判断 tab does not show the active judgment (pressed=${kdnaTab}, active=${active})`);
        }
      }
      await shot(page, theme, "panel-via-shortcut");
      await layoutCheck(page, "panel-via-shortcut");
      // Shared viewer navigation stays quiet. Result ownership/counts belong to the
      // employee/project overview; the viewer tab must not invent a second counter.
      if (await page.locator('.right-rail [data-testid="rail-tab-artifacts-count"]').count()) {
        failures++;
        console.log("  ❌ the shared viewer restores the retired task-files navigation counter");
      }
      // Close it again: the remaining steps are about the KDNA panel surface.
      await page.keyboard.press("Meta+Shift+B");
      await page.waitForTimeout(600);
    }

    // D7 ① (steps 6–7): the per-turn attribution and the asset's declared scope are the ENGINE's
    // fact about a TURN, never a property of the session. This moment is the strongest possible
    // place to prove it: a judgment IS active (the chip above says so) and no turn has run in
    // this conversation — so if either ever appears here, the conversation is borrowing the
    // activation ledger, which is the exact claim steps 6–7 refuse to make.
    const turnChip = await page.locator('[data-testid="message-kdna"]').count();
    const turnScope = await page.locator('[data-testid="message-kdna-scope"]').count();
    if (turnChip === 0 && turnScope === 0) {
      console.log("  ✅ an active judgment alone puts no per-turn attribution in the conversation");
    } else {
      failures++;
      console.log(
        `  ❌ the conversation borrowed the ledger's judgment: chips=${turnChip} scopePanels=${turnScope}`,
      );
    }

    // A full reload discards retained React views. Recover the real active asset
    // through its judgment management doorway, rather than a preview-library route.
    await reopen(page, { label: `${theme} active judgment cold reopen`, ready: journeyAppReady });
    if (!(await page.locator(".right-rail").isVisible().catch(() => false))) await toggleRailByKeyboard(page);
    if (!(await clickWait(page, '[data-testid="rail-add-view"]', "active judgment view picker", 3000)) ||
        !(await clickWait(page, '[data-testid="rail-add-kdna"]', "active judgment view after reload", 3000)) ||
        !(await waitVisible(page, '[data-testid="rail-kdna-active"]', "persisted active judgment")) ||
        !(await clickWait(page, '[data-testid="rail-kdna-active"] button:has-text("调整 / 管理判断")', "manage persisted judgment", 3000)) ||
        !(await waitVisible(page, '.kdna-workspace-host [data-testid="kdna-add-files"]', "retained protocol management browser"))) {
      failures++;
      console.log("  ❌ the active judgment cannot return to its real lifecycle controls after a cold reopen");
    }
    const reopenedLedger = await activationLedger();
    if (!reopenedLedger?.active_record || reopenedLedger.active_record.path !== samplePath) {
      failures++;
      console.log("  ❌ cold reopening changed or lost the current activation ledger");
    }

    // The lineage door lives on the consumption pipeline, which needs a SELECTED asset — the
    // journey just left the panel, so re-select one the same way Path B does.
    if (!(await page.locator('button:has-text("来源与版本")').isVisible().catch(() => false))) {
      if (!(await clickWait(page, '.kdna-workspace-host [data-testid="kdna-asset-row"]:has-text("judgment.kdna")', "asset row (for lineage)", 3000))) {
        failures++;
        console.log("  ❌ the selected sample asset has no lineage entrance");
      }
    }

    // Lineage returns to this selected asset, not merely any asset-looking page.
    const selectedOverview = page.locator('.kdna-workspace-host [data-testid="kdna-asset-overview"]').filter({ visible: true });
    const selectedAssetPath = await visibleSelectedAssetPath(page, `${theme} selected asset before lineage`);
    if (!(await selectedOverview.isVisible().catch(() => false)) || !selectedAssetPath) {
      failures++;
      console.log("  ❌ the selected asset has no visible overview/path before lineage");
    }
    const lineageClicked = await clickWait(page, 'button:has-text("来源与版本")', "lineage", 3000);
    if (lineageClicked) {
      const title = (await page.locator('.kdna-workspace-host .page-title').innerText().catch(() => "")).trim();
      if (title !== "资产谱系 · Provenance") {
        failures++;
        console.log(`  ❌ the lineage door landed on ${JSON.stringify(title)}`);
      }
      await shot(page, theme, "lineage");
      await layoutCheck(page, "lineage");
      if (!(await clickWait(page, '.kdna-workspace-host .page-back[aria-label="返回"]', "back from lineage", 2000)) ||
          !(await waitVisible(page, '.kdna-workspace-host [data-testid="kdna-back-list"]', "selected asset return landing")) ||
          (await page.locator('[data-testid="app-root"]').getAttribute("data-surface")) !== "kdna" ||
          !(await selectedOverview.isVisible().catch(() => false)) ||
          (await visibleSelectedAssetPath(page, `${theme} selected asset after lineage`)) !== selectedAssetPath ||
          (await page.locator('.kdna-workspace-host .page-title').innerText().catch(() => "")).trim() === "资产谱系 · Provenance") {
        failures++;
        console.log("  ❌ the lineage return icon did not restore the selected asset view");
      }
    } else {
      failures++;
      console.log("  ❌ the selected asset's lineage door is not reachable");
    }

    // MCP is an explicit advanced disclosure in the retained browse view.
    const advanced = page.locator('.kdna-workspace-host [data-testid="kdna-advanced"]');
    if ((await advanced.getAttribute("open").catch(() => null)) === null &&
        !(await clickWait(page, '.kdna-workspace-host [data-testid="kdna-advanced"] summary', "advanced asset tools", 3000))) {
      failures++;
      console.log("  ❌ the selected asset's advanced tools are not reachable");
    }
    const mcpClicked = await clickWait(page, '.kdna-workspace-host [data-testid="kdna-advanced"] button:has-text("MCP 桥接")', "mcp", 3000);
    if (mcpClicked) {
      const title = (await page.locator('.kdna-workspace-host .page-title').innerText().catch(() => "")).trim();
      if (title !== "MCP 桥接" || (await page.locator('[data-testid="app-root"]').getAttribute("data-surface")) !== "kdna") {
        failures++;
        console.log(`  ❌ the MCP door did not select its panel (${JSON.stringify(title)})`);
      }
      await shot(page, theme, "mcp");
      await layoutCheck(page, "mcp");
    } else {
      failures++;
      console.log("  ❌ the MCP panel is not reachable through advanced asset tools");
    }

    if (errors.length) {
      failures++;
      console.log(`  ❌ JS errors: ${errors.join(" | ")}`);
    }

    await ctx.close();
  }

  await browser.close();
  console.log(`\nScreenshots → ${OUT}`);
  console.log(failures ? `\n❌ ${failures} failure(s)` : "\n✅ All journey checks passed");
  process.exit(failures ? 1 : 0);
})();
