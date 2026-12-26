#!/usr/bin/env node
// Tool-based accessibility audit for the kdna work GUI (queue #3, baseline §8).
//
// Runs axe-core (not eyeballing) against the REAL GUI on real pages. Drives the
// same surfaces a user reaches and reports violations split by impact:
//   P0 = critical + serious   (keyboard traps, missing labels, contrast AA)
//   P1 = moderate + minor
//
// Each violation is emitted with: id, impact, help URL, target selector, and the
// failure summary. The script exits 1 when any P0 (critical/serious) is found —
// the CI gate; P1 is reported but does not fail the build (audit output only).
//
// Prerequisites:
//   - Backend:  kdna-work-server running (desktop sidecar shape, no --cwd) with
//               its sidecar-<port>.token under COWORKER_STATE_DIR.
//   - Frontend: vite dev server on :1420 (COWORKER_STATE_DIR must match).
//
// Bounded (阶段 A 收口 补, 2026-09-21). This harness used to boot and to step with fixed one-shot
// waits: run 35584783085's dark theme failed `06c-connectors-email-wizard` with a locator timeout
// on the same build whose light theme had passed it, and the log carried neither the locator nor an
// attempt. Boot and each step now run through the shared bounds in `scripts/gui_bounded.cjs` (the
// same loop the visual harness navigates with), no per-attempt timeout is raised, and giving up
// names the step, the bound and every attempt's reason. The axe judgement itself is untouched.
//
// Usage: node scripts/gui_axe_audit.cjs [out-dir]   (from repo root)

const path = require("path");
const fs = require("fs");
const assert = require("node:assert/strict");

const GUI = path.join(__dirname, "..", "kdna-work", "surfaces", "gui");
const { chromium } = require(path.join(GUI, "node_modules", "playwright-core"));
const axeSource = fs.readFileSync(
  path.join(GUI, "node_modules", "axe-core", "axe.min.js"),
  "utf8",
);

const BASE = process.env.GUI_URL || "http://localhost:1420";
// Shared bounded waits (阶段 A 收口 补, 2026-09-21). CI run 35584783085's dark theme died in step
// 06c with `TimeoutError: locator.waitFor: Timeout 8000ms exceeded.` — no locator, no attempt — the
// same shape the visual harness had already fixed for its navigation. The boot and every STEP now
// run through `scripts/gui_bounded.cjs`; the per-attempt budgets below are unchanged.
const { openPage } = require("./gui_nav.cjs");
const { BoundedFailure, withRetry } = require("./gui_bounded.cjs");

// How many times a failing step may be re-run, and the wall-clock ceiling for the whole step
// (both bounds checked between attempts, exactly like the navigation loop). The per-ATTEMPT budget
// is whatever the step itself uses — nothing here raises an 8s wait to 16s.
const STEP_ATTEMPTS = Math.max(1, Number(process.env.GUI_AUDIT_STEP_ATTEMPTS || 3));
const STEP_BUDGET_MS = Math.max(1000, Number(process.env.GUI_AUDIT_STEP_BUDGET_MS || 90000));
const STEP_BOOT_RESET = process.env.GUI_AUDIT_STEP_RESET !== "keep";

// Same target guard as gui_visual_check.cjs: this gate was once pointed at the owner's dev
// instance instead of the job's own build (see the visual harness's targetProblems for the
// full story). A page whose build marker does not match CI's commit is not graded at all.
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
  // The rail witness only applies once the app SHELL is up. This audit deliberately inspects
  // pre-shell surfaces too (the login wall / onboarding card), where the rail does not exist and
  // its absence says nothing about which build is being audited — run 35310747654 failed here on
  // exactly that, with the build marker already proving the right checkout. The marker plus the
  // origin are the fingerprint; the witness is the extra check when there is a shell to check.
  const shellUp = await page.locator('[data-testid="app-root"]').count();
  const witness = await page.locator(TARGET_WITNESS).count();
  if (shellUp && !witness) {
    problems.push(`${TARGET_WITNESS} is missing on a booted shell — the page under test predates step 16`);
  }
  console.log(
    `[axe-audit] target ${page.url()} · build ${sha ? sha.slice(0, 12) : "(no marker)"} · ` +
      `shell ${shellUp ? "up" : "pre-shell"} · witness ${witness ? "present" : "n/a"}`,
  );
  if (problems.length) throw new Error(`axe-audit measured the wrong page: ${problems.join("; ")}`);
}
const WS_PATH = process.env.AUDIT_WORKSPACE || "/tmp/kdna-a11y-ws";
const OUT = process.argv[2] || path.join(__dirname, "..", ".a11y-audit");
fs.mkdirSync(OUT, { recursive: true });

// Fault injection for the NEGATIVE CONTROLS of this gate (work order 2026-09-19, P1.3; two more
// modes added 阶段 A 收口 补, 2026-09-21). A gate is worth what its red state is worth, so the
// conditions this audit used to tolerate silently have to be provable without waiting for the
// product to break:
//   GUI_AUDIT_FAULT=pageerror           → throw an uncaught error in the page after boot
//   GUI_AUDIT_FAULT=required            → delete a required step's anchor ($GUI_AUDIT_FAULT_SELECTOR)
//   GUI_AUDIT_FAULT=late-anchor         → hide $GUI_AUDIT_FAULT_SELECTOR for $GUI_AUDIT_FAULT_MS
//                                         (default 60000) in front of the FIRST attempt of
//                                         $GUI_AUDIT_FAULT_STEP (default `04b-back-to-work`). The
//                                         element really is missing while that step waits for it, so
//                                         attempt 1 must fail on the step's OWN budget and a later one
//                                         must be rescued by the bounded retry + boot reset — the
//                                         shape CI run 35584783085 hit for real. The fault is armed
//                                         once, in front of one attempt: the reset page is a healthy
//                                         page, which is the whole point of the control.
//   GUI_AUDIT_FAULT=first-attempt-fails → every step's attempt 1 refuses before touching the page, so
//                                         the retry+reset path runs for EVERY step instead of only
//                                         the one a real failure happens to hit. The audit must stay
//                                         green and say `settled on attempt N` each time.
// Unset (every real run) this is inert. Used by kdna-work/tests/test_gui_gate_negative_controls.py.
const FAULT = process.env.GUI_AUDIT_FAULT || "";
const FAULT_SELECTOR = process.env.GUI_AUDIT_FAULT_SELECTOR || '[data-testid="rail-mode-work"]';
const FAULT_MS = Math.max(1000, Number(process.env.GUI_AUDIT_FAULT_MS || 60000));
const FAULT_STEP = process.env.GUI_AUDIT_FAULT_STEP || "04b-back-to-work";

/** Hide the injected anchor the way a slow paint does: present in the DOM, not visible yet. */
async function armLateAnchor(page) {
  await page.evaluate(
    ([sel, ms]) => {
      const nodes = Array.from(document.querySelectorAll(sel));
      const before = nodes.map((n) => n.style.display);
      nodes.forEach((n) => { n.style.display = "none"; });
      setTimeout(() => nodes.forEach((n, i) => { n.style.display = before[i]; }), ms);
    },
    [FAULT_SELECTOR, FAULT_MS],
  );
  console.log(
    `[axe-audit] injected fault late-anchor: ${FAULT_SELECTOR} hidden for ${FAULT_MS}ms in front of ` +
      `${FAULT_STEP} (negative control: the bounded retry must rescue it and say so)`,
  );
}

async function injectFault(page) {
  if (!FAULT) return;
  if (FAULT === "first-attempt-fails") {
    // Nothing to do to the page: the refusal happens in the step wrapper (see runStep), so the
    // reset+retry path runs for EVERY step rather than for whichever one a real failure hit.
    console.log(
      "[axe-audit] injected fault first-attempt-fails: every step's attempt 1 is refused " +
        "(negative control: the bounded retry must rescue each step and say so)",
    );
    return;
  }
  if (FAULT === "late-anchor") {
    // Armed per step attempt (see runStep), so the anchor is hidden in front of exactly one attempt.
    return;
  }
  if (FAULT === "pageerror") return page.evaluate(() => { setTimeout(() => { throw new Error("injected page error (negative control)"); }, 0); });
  if (FAULT === "required") return page.evaluate((sel) => { document.querySelectorAll(sel).forEach((n) => n.remove()); }, FAULT_SELECTOR);
  throw new Error(`unknown GUI_AUDIT_FAULT: ${FAULT}`);
}

const data = (id) => `[data-testid="${id}"]`;
const WORK = ['[data-testid="app-root"][data-surface="session"]', data("composer-row")];
const SETTINGS = '[data-testid="app-root"][data-surface="settings"]';
const MODELS = [SETTINGS, 'button[data-testid^="set-provider-"]', data("composer-picker"), data("compaction-model")];
const EMAIL = [data("add-connection-modal"), data("conn-field-email-address")];
const FOLDER_GATE = ".gate-overlay:has(.gate-input input)";
const ACTIVATION = { label: "activation confirmation", locate: (page) =>
  page.locator(".kdna-workspace-host").getByRole("button", { name: "确认并激活", exact: true }) };

async function requireAuditSurface(page, name, witnesses, timeout = 8000) {
  for (const witness of witnesses) {
    const label = typeof witness === "string" ? witness : witness.label;
    const locator = typeof witness === "string" ? page.locator(witness) : witness.locate(page);
    try {
      await locator.first().waitFor({ state: "visible", timeout });
    } catch (cause) {
      throw new Error(`${name}: missing visible audit target ${label}`, { cause });
    }
  }
}

async function captureAudit(page, theme, name, witnesses) {
  await requireAuditSurface(page, `${theme}/${name} screenshot`, witnesses);
  const screenshot = `${theme}-${name}.png`;
  await page.screenshot({ path: path.join(OUT, screenshot) });
  await requireAuditSurface(page, `${theme}/${name} axe scan`, witnesses, 1000);
  const result = await page.evaluate(
    (src) => {
      (0, eval)(src);
      return axe.run(document, {
        runOnly: {
          type: "tag",
          values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "best-practice"],
        },
      });
    },
    axeSource,
  );
  return { name, screenshot, witnesses: witnesses.map((w) => typeof w === "string" ? w : w.label), result };
}

async function returnToWork(page) {
  await page.locator(data("rail-new-task")).click();
  await requireAuditSurface(page, "return to Work", WORK);
}

async function openSettingsTab(page, tab) {
  const button = page.locator(data(`settings-tab-${tab}`));
  if (!(await button.isVisible())) {
    await page.locator(data("account-row")).click();
    await page.locator(data("account-menu")).getByRole("button", { name: /^(设置|Settings)$/ }).click();
  }
  await button.click();
}

// Each step either names its scan target or captures multiple states while they are visible.
// A failed owned cleanup must never seed a later attempt with an unknown fetch/route scope.
const UNCLEAN_LOCAL_TIER_SCOPES = new WeakSet();

const STEPS = [
  { name: "01-session-empty", required: true, witnesses: [...WORK, data("nav-super-assistant"), data("intro-chips")] },
  {
    name: "02-workspace-gate",
    witnesses: [FOLDER_GATE, ".gate-input input", ".gate-input button.primary"],
    run: async (page) => {
      // Desktop empty state only: no gate when the server already has a workspace.
      await page.locator(FOLDER_GATE).waitFor({ state: "visible", timeout: 4000 });
    },
    optional: true,
  },
  {
    name: "02b-after-gate",
    // `continue`: this step READS the gate 02 left on screen (it is skipped when there is none),
    // so a boot reset between attempts would audit a screen this step never asked for.
    entry: "continue",
    optional: true,
    witnesses: WORK,
    run: async (page) => {
      if (!(await page.locator(FOLDER_GATE).isVisible())) throw new Error("no workspace gate to submit");
      const input = page.locator(".gate-input input");
      await input.fill(WS_PATH);
      await page.locator(".gate-input button.primary").click();
      await page.locator(FOLDER_GATE).waitFor({ state: "hidden", timeout: 8000 });
    },
  },
  {
    name: "03-kdna-panel",
    required: true,
    witnesses: [
      `${data("rail-mode-kdna")}[aria-checked="true"]`, data("nav-super-assistant"),
      data("kdna-panel"), `${data("kdna-journey")}[data-step="1"]`, data("journey-next"),
    ],
    run: async (page) => {
      // Step 10 (D20): the 「KDNA 资产」 nav row was retired; the rail's mode switch is the one
      // door into the panel now. `rail-mode-kdna` lands on the SAME KdnaPanel surface, so this
      // audit scans the same screen it always did.
      await page.locator('[data-testid="rail-mode-kdna"]').click();
      await page.waitForTimeout(2000);
    },
  },
  {
    name: "04-kdna-activation-gate",
    // `continue`: reached THROUGH step 03's mode switch. After a boot reset the KDNA panel is not on
    // screen, and this step's own first move is conditional — it would report "ran" without having
    // audited the activation gate at all. Same for 05d, which needs 05c's menu to still be open.
    entry: "continue",
    required: true,
    witnesses: [".kdna-workspace-host", ACTIVATION],
    run: async (page) => {
      // The generic welcome removed its sample guide. Audit the actual retained
      // authorization UI through existing judgment -> manual -> Back controls.
      const posts = [];
      const record = request => {
        const pathname = new URL(request.url()).pathname;
        if (request.method() === "POST" && pathname.startsWith("/v1/kdna/")) posts.push(pathname);
      };
      page.on("request", record);
      try {
        await page.locator('[data-testid="rail-mode-work"]').click();
        await page.locator('[data-testid="rail-new-task"]').click();
        if (!(await page.locator(".right-rail").isVisible().catch(() => false))) {
          const mod = process.platform === "darwin" ? "Meta" : "Control";
          await page.keyboard.press(`${mod}+Shift+B`);
        }
        await page.locator('[data-testid="rail-add-view"]').click();
        await page.locator('[data-testid="rail-add-kdna"]').click();
        await page.locator('[data-testid="rail-kdna-create"]').click();
        await page.locator('[data-testid="create-kdna-manual"]').click();
        await page.locator('.kdna-workspace-host .page-back[aria-label="返回"]').click();
        await page.locator('.kdna-workspace-host [data-testid="kdna-add-files"]').waitFor({ state: "visible", timeout: 8000 });
        await page.locator('.kdna-workspace-host [data-testid="kdna-asset-row"], .kdna-workspace-host button:has-text("载入示例")').first().waitFor({ state: "visible", timeout: 8000 });
        const load = page.locator('.kdna-workspace-host button').filter({ hasText: /^载入示例$/ });
        if (await load.isVisible().catch(() => false)) await load.click();
        else {
          await page.locator('.kdna-workspace-host [data-testid="kdna-asset-row"]:has-text("judgment.kdna")').click();
          await page.locator('.kdna-workspace-host button:has-text("授权加载…")').click();
        }
        const confirm = page.locator('.kdna-workspace-host button:has-text("确认并激活")');
        await confirm.waitFor({ state: "visible", timeout: 8000 });
        if (!(await confirm.isEnabled()) || !posts.includes("/v1/kdna/plan-load") || posts.includes("/v1/kdna/activate")) {
          throw new Error("the audited authorization gate is not a real unconfirmed LoadPlan");
        }
        console.log("  ✔ 04-kdna-activation-gate ran: real LoadPlan awaits explicit confirmation; no activation was sent");
      } finally {
        page.off("request", record);
      }
    },
  },
  {
    name: "04b-back-to-work",
    // REQUIRED, and new in step 10 (D20).
    //
    // Steps 03–04 deliberately put the app in KDNA MODE, and KDNA mode does not render the two
    // WORK-only rail rows (新任务 / 最近) that 05 and 05b audit. The rail's mode switch is how a
    // user gets back, so it is how the audit gets back too. The landing check matters: without it
    // a missed click would surface at 05 as "the rail has no 新任务 row" — a false defect — instead
    // of here, where it actually happened.
    required: true,
    witnesses: WORK,
    run: async (page) => {
      await page.locator('[data-testid="rail-mode-work"]').click();
      if (!(await page.locator(WORK[0]).isVisible()) || !(await page.locator(WORK[1]).isVisible())) {
        await returnToWork(page);
      }
      await page.locator(".kdna-workspace-host").waitFor({ state: "hidden", timeout: 8000 });
      console.log("  ✔ 04b-back-to-work ran: WORK mode restored through the rail's mode switch (D20)");
    },
  },
  {
    name: "05-session-rail",
    // REQUIRED — and that is a fix, not a decoration.
    //
    // This step used to look for the label 「新会话」/「New session」, which D12 (step 3,
    // 2026-09-16) renamed to 「新任务」. A locator that matches nothing throws NOTHING here: the
    // `if (isVisible())` simply fell through, and the step went on to axe-scan whatever the
    // previous step had left on screen — the KDNA assets panel — while still printing
    // `05-session-rail`. So the accessibility gate never audited the session surface at all,
    // and said it did. The control is now located by its stable test id, and not finding it
    // fails the run instead of quietly auditing a different page.
    required: true,
    witnesses: WORK,
    run: async (page) => {
      const newTask = page.locator('[data-testid="rail-new-task"]');
      await newTask.waitFor({ state: "visible", timeout: 8000 });
      await newTask.click();
      await page.waitForTimeout(2000);
      // Landing check: the composer's own row (D16) is the session surface's anchor. Without
      // it, "the step ran" and "the click missed" would look identical in the log.
      await page.locator('[data-testid="composer-row"]').waitFor({ state: "visible", timeout: 8000 });
      // D7 ① (steps 6–7): audit the session surface WITHOUT the declaration panel on it. Stated
      // out loud, because a panel that is merely `visibility: hidden` would leave axe nothing to
      // scan while the log still claimed this step covered the conversation. (The panel itself
      // is audited revealed, in e2e/session-judgment.spec.ts — no model turn is possible here.)
      const panels = await page.locator('[data-testid="message-kdna-scope"]').count();
      const chips = await page.locator('[data-testid="message-kdna"]').count();
      if (panels !== 0 || chips !== 0) {
        throw new Error(
          `the resting session surface already renders judgment attribution (chips=${chips} panels=${panels})`,
        );
      }
      console.log("  ✔ 05-session-rail: no judgment attribution in the resting chrome (D7 ①)");
      console.log('  ✔ 05-session-rail ran: clicked [data-testid="rail-new-task"], landed on [data-testid="composer-row"]');
    },
  },
  {
    name: "05b-recent-group-menu",
    // REQUIRED, and new in step 9.
    //
    // The 「最近」 header's sliders button opens a `role="menu"` popover. No gate had ever
    // audited that POPOVER — the audit script did not open it and the e2e only read its text —
    // so axe's `aria-required-children` (impact: critical) sat there unnoticed: the menu owned
    // plain <div> labels and plain <button>s, none of which is an allowed child of `role="menu"`.
    // Reproduced on the parent commit d295969 and fixed in the same change; this step is what
    // makes it stay fixed.
    required: true,
    witnesses: [...WORK, data("group-filter-menu")],
    run: async (page) => {
      const sliders = page
        .locator('[data-testid="recent-header"]')
        .getByRole("button", { name: /分组和筛选会话|Group and filter conversations/ });
      await sliders.first().waitFor({ state: "visible", timeout: 8000 });
      await sliders.first().click();
      // Landing check: without it, "the menu opened" and "the click missed" would look identical
      // while the step still reported coverage of the popover.
      await page.locator('[data-testid="group-filter-menu"]').waitFor({ state: "visible", timeout: 8000 });
      console.log('  ✔ 05b-recent-group-menu ran: the RECENT header menu is open on screen');
    },
  },
  {
    name: "05c-notify-menu",
    // REQUIRED, new in step 16 (D30).
    //
    // Until this step the bell WAS the Inbox: one click, one surface, no popover — so no gate had
    // ever scanned a notification MENU, because none existed. The menu introduced here is
    // `role="menu"`, the exact shape axe's `aria-required-children` (impact: critical) is strictest
    // about (step 9 fixed one of these in the 「最近」 header), so it is audited OPEN, with a
    // landing check so "the click missed" can never be scored as coverage.
    required: true,
    witnesses: [data("notify-menu"), `${data("notify-menu")} [role="menuitem"]`],
    run: async (page) => {
      // 05b left the 「最近」 group menu open; close it the way a user would before opening another.
      if (await page.locator('[data-testid="group-filter-menu"]').isVisible().catch(() => false)) {
        await page.mouse.click(900, 300);
        await page.waitForTimeout(300);
      }
      await page.locator('[data-testid="rail-top-notify"]').click();
      await page.locator('[data-testid="notify-menu"]').waitFor({ state: "visible", timeout: 8000 });
      const rows = await page.locator('[data-testid="notify-menu"] [role="menuitem"]').count();
      if (rows !== 2) {
        throw new Error(
          `the notification menu offers ${rows} menu items, expected 2 (收件箱 + 更新中心)`,
        );
      }
      console.log("  ✔ 05c-notify-menu ran: 收件箱 + 更新中心 are on screen as menu items");
    },
  },
  {
    name: "05d-update-center",
    // REQUIRED, new in step 16 (D30): the second row's surface, audited where the user lands —
    // and with the check RUN, because the result line ("暂时取不到更新信息" in the browser shell)
    // is part of what has to be readable.
    required: true,
    entry: "continue",
    witnesses: [data("update-center"), data("update-check"), data("update-unsupported")],
    run: async (page) => {
      await page.locator('[data-testid="notify-menu-updates"]').click();
      await page.locator('[data-testid="update-center"]').waitFor({ state: "visible", timeout: 8000 });
      await page.locator('[data-testid="update-check"]').click();
      await page.locator(data("update-unsupported")).waitFor({ state: "visible", timeout: 8000 });
      console.log("  ✔ 05d-update-center ran: the update center is on screen and its check ran");
    },
  },
  {
    name: "05e-back-to-work",
    // REQUIRED: 05c/05d deliberately left the session surface. 06 (account menu) and 07 (onboarding)
    // both work from anywhere, but the audit's own claims about the conversation surface should not
    // rest on a page the previous step happened to leave on screen. Landing check, as in 04b.
    required: true,
    witnesses: WORK,
    run: async (page) => {
      await returnToWork(page);
      console.log("  ✔ 05e-back-to-work ran: back on the conversation surface");
    },
  },
  {
    name: "05f-terminal",
    // REQUIRED, new in step 18 (D32).
    //
    // The 终端 tab is a new surface and it is scanned where this audit can actually reach it: a
    // BROWSER window, which has no local shell — so what gets audited is the honest admission
    // panel (a paragraph of copy), NOT the emulator. Said out loud because it is a real limit:
    // xterm's own DOM is only on screen in the desktop app or when a harness injects a shell,
    // and this audit injects neither. The landing check keeps "the tab opened" and "the click
    // missed" from looking alike.
    required: true,
    witnesses: [...WORK, `${data("rail-tab-terminal")}[aria-pressed="true"]`, data("terminal-unavailable")],
    run: async (page) => {
      // 05e left the conversation surface with the panel shut; the panel's own door is the
      // shortcut the other harnesses use, which works from any state.
      const mod = process.platform === "darwin" ? "Meta" : "Control";
      if (!(await page.locator(".right-rail").isVisible())) await page.keyboard.press(`${mod}+Shift+B`);
      await page.locator('[data-testid="rail-add-view"]').click();
      await page.locator('[data-testid="rail-add-terminal"]').click();
      await page.locator('[data-testid="terminal-unavailable"]').waitFor({ state: "visible", timeout: 8000 });
      console.log("  ✔ 05f-terminal ran: the 终端 tab's honest no-pty panel is on screen");
    },
    after: async (page) => {
      const mod = process.platform === "darwin" ? "Meta" : "Control";
      await page.locator(data("rail-tab-close-terminal")).click();
      if (await page.locator(".right-rail").isVisible()) await page.keyboard.press(`${mod}+Shift+B`);
      await page.locator(".right-rail").waitFor({ state: "hidden", timeout: 8000 });
    },
  },
  {
    name: "05g-employee-roster",
    // REQUIRED, new in 阶段 1 ②.
    //
    // The employee roster is a new surface, so it gets its own scan instead of riding on 05's
    // session screen. This audit runs against the job's own backend, which has no employees.json
    // — so what is scanned is the EMPTY state (a card of copy + the CLI command), not a roster of
    // rows. The step therefore creates nothing and still fails the audit if the endpoint is
    // unreachable, because "the roster errored" must not be scored as coverage.
    required: true,
    witnesses: [data("employee-roster"), `${data("employee-create-open")}, ${data("employee-roster-list")}`],
    run: async (page) => {
      await page.locator('[data-testid="nav-employees"]').click();
      await page.locator('[data-testid="employee-roster"]').waitFor({ state: "visible", timeout: 8000 });
      if (await page.locator('[data-testid="employee-roster-error"]').count()) {
        throw new Error("the roster surface reported an endpoint error — the empty state cannot be audited");
      }
      const state = (await page.locator('[data-testid="employee-roster-list"]').count())
        ? "rows"
        : "empty-state";
      console.log(`  ✔ 05g-employee-roster ran: the roster surface is on screen (${state})`);
    },
    after: returnToWork,
  },
  {
    name: "05i-projects-band",
    // REQUIRED, new in B3 / P2 (R19); RELOCATED 2026-09-30 (930 a11y gate repair).
    //
    // afccd79d（2026-09-24 导航重构）把这个带**移出了会话左栏**：它现在只活在员工名册页的
    // 一个默认收起的「我的团队」`<details>` 里，而那个挂载点传 `initialTab="team"`，于是
    // 「按项目 / 我的团队」那个 radiogroup **根本不再渲染**。所以这一步改成**走到带子真正
    // 所在的位置**（员工名册 → 展开 disclosure）再取样——原来的写法在左栏等一个产品已经
    // 删掉的选择器，8s 超时正是要修的「门↔产品漂移」。判据本意不变、仍然是 required：带子
    // 必须在屏上，端点报错仍然直接红（"取不到"不算覆盖率）。变的只是**如实的覆盖声明**——
    // 这个挂载点显示的是 team 视图，因为那个双视图 radiogroup 在当前产品里已无处可达。
    required: true,
    witnesses: [data("employee-roster"), `details[open] ${data("projects-band")} ${data("team-view")}`],
    run: async (page) => {
      await page.locator('[data-testid="nav-employees"]').click();
      await page.locator('[data-testid="employee-roster"]').waitFor({ state: "visible", timeout: 8000 });
      // 带子藏在一个原生 <details> 里；先按用户的方式把它展开，再扫描。
      const disclosure = page.locator(`details:has(${data("projects-band")})`).first();
      if ((await disclosure.getAttribute("open")) === null) await disclosure.locator("summary").first().click();
      await page.locator('[data-testid="projects-band"]').waitFor({ state: "visible", timeout: 8000 });
      if (await page.locator('[data-testid="projects-load-failed"]').count()) {
        throw new Error("the projects band reported an endpoint error — the view cannot be audited");
      }
      const state = (await page.locator('[data-testid="team-row"]').count()) ? "rows" : "empty-state";
      console.log(`  ✔ 05i-projects-band ran: the band's team view is on screen in the roster page (${state})`);
    },
    after: returnToWork,
  },
  {
    name: "05h-dispatched-tasks",
    // REQUIRED, new in 阶段 10 (D36).
    //
    // 派活 is a new surface (rail row + list + compose box), so it gets its own scan rather than
    // riding on 05's session screen. This audit runs against the job's own backend, which has
    // dispatched nothing — so what is scanned is the surface with its compose box and its honest
    // empty state. The step still fails if the endpoint errors: "the list errored" is not
    // coverage.
    required: true,
    run: async (page, { scan }) => {
      // afccd79d（2026-09-24）退休了左栏的「派活」行：远程任务面的门现在是**顶栏手机键**，
      // 与 `e2e/tasks-surface.spec.ts` 走的迁移同源（`nav-tasks` → `rail-top-phone`）。
      // 继续等那个被删掉的 testid，就是这次漂移的另一半。
      await page.locator('[data-testid="rail-top-phone"]').click();
      await page.locator('[data-testid="tasks-surface"]').waitFor({ state: "visible", timeout: 8000 });
      if (await page.locator('[data-testid="tasks-error"]').count()) {
        throw new Error("the dispatched-task surface reported an endpoint error — the empty state cannot be audited");
      }
      const state = (await page.locator('[data-testid="tasks-list"]').count())
        ? "rows"
        : "empty-state";
      console.log(`  ✔ 05h-dispatched-tasks ran: the task surface is on screen (${state})`);
      await scan("05h-dispatched-tasks", [data("tasks-surface"), data("tasks-create-open"), `${data("tasks-empty")}, ${data("tasks-list")}`]);
      await page.locator(data("tasks-create-open")).click();
      await scan("05h-dispatched-tasks-create", [data("tasks-surface"), data("tasks-create-panel"), data("tasks-create-text")]);
    },
    after: async (page) => {
      await page.locator(data("tasks-create-cancel")).click();
      await returnToWork(page);
    },
  },
  {
    name: "06-settings-models",
    required: true,
    witnesses: MODELS,
    run: (page) => openSettingsTab(page, "models"),
  },
  {
    name: "06b-settings-channels",
    // REQUIRED, new in 渠道面 (2026-09-20). The channel surface is a new page with its own
    // controls (a status light, a wizard, a folded advanced block, a list of ⌀ rows), so it gets
    // its own scan instead of riding on 06's Models tab. This audit's backend has no channel
    // connected — what is scanned is the honest state the owner will actually meet first: two
    // channels with 未连接 lights, the wizard, and the "not supported" rows.
    required: true,
    witnesses: [SETTINGS, `${data("channels-section")}[aria-busy="false"]`, data("channels-list")],
    run: async (page) => {
      await openSettingsTab(page, "channels");
      await page.locator(data("channels-list")).waitFor({ state: "visible", timeout: 8000 });
      if (await page.locator(data("channels-refresh-error")).isVisible()) throw new Error("the channels did not load");
      const rows = await page.locator('[data-testid^="channel-"]').count();
      if (!rows) throw new Error("the channel surface rendered no channel rows");
      console.log(`  ✔ 06b-settings-channels ran: the channel surface is on screen (${rows} handles)`);
    },
    after: returnToWork,
  },
  {
    name: "06c-connectors-email-wizard",
    // REQUIRED, new in 邮件向导 (2026-09-20 第二单). The email wizard stopped being a flat list of
    // seven inputs: it is now two fields + a folded block that OPENS ITSELF when the server cannot
    // recognize the mail domain, plus a detected-servers line and the honest "send only" note.
    // Those are states nobody had enumerated, so they get their own scan — and the two negative
    // controls (a known domain stays folded; an unknown one unfolds with EMPTY host fields) are
    // asserted here, on the real backend, so "the client invented a server" cannot pass unseen.
    required: true,
    run: async (page, { scan }) => {
      // Record what the autofill endpoint ACTUALLY answered. Two CI runs (35509231771 and
      // 35523204027) failed here with the wizard showing 没认出这个邮箱域名… for `me@163.com`,
      // and "the app never asked", "the backend said unknown" and "the request failed" are three
      // different defects with the same screen — so the step now carries its own evidence instead
      // of leaving the next reader to guess.
      const autofillAnswers = [];
      const recordAutofill = (res) => {
        if (!res.url().includes("/v1/connectors/email/autofill")) return;
        res
          .text()
          .then((body) => autofillAnswers.push(`${res.status()} ${body.replace(/\s+/g, " ").slice(0, 200)}`))
          .catch(() => autofillAnswers.push(`${res.status()} (body unreadable)`));
      };
      page.on("response", recordAutofill);
      try {
        // 06b left the app on the conversation surface.
        await page.locator('[data-testid="account-row"]').click();
        await page.waitForTimeout(500);
        await page
          .locator('[data-testid="account-menu"] button:has-text("连接器"), [data-testid="account-menu"] button:has-text("Connectors")')
          .first()
          .click();
        // The list folds after 8 available rows, so find the mailbox the way a user would: search.
        const search = page.locator('input[placeholder="搜索"], input[placeholder="Search"]').first();
        await search.waitFor({ state: "visible", timeout: 8000 });
        await search.fill("email");
        const row = page.locator('[data-testid="connector-email"]');
        await row.waitFor({ state: "visible", timeout: 8000 });
        await row.click();
        await page.locator('[data-testid="available-connect"]').waitFor({ state: "visible", timeout: 8000 });
        await page.locator('[data-testid="available-connect"]').click();
        await page.locator('[data-testid="add-connection-modal"]').waitFor({ state: "visible", timeout: 8000 });
        await page.locator('[data-testid="conn-field-email-address"]').waitFor({ state: "visible", timeout: 8000 });

        // The first step asks for two fields and nothing else.
        const inputs = await page.locator('[data-testid="add-connection-modal"] input').count();
        if (inputs !== 2) throw new Error(`the email wizard asks for ${inputs} inputs, expected 2`);
        if (await page.locator('[data-testid="conn-field-email-imap_host"]').isVisible().catch(() => false)) {
          throw new Error("the IMAP host stood in front of the user before the fold was opened");
        }
        const honest = await page.locator('[data-testid="conn-one-way-note"]').innerText();
        if (!honest.includes("只能发")) throw new Error(`the one-way note is missing: ${honest}`);
        await scan("06c-connectors-email-wizard-initial", [...EMAIL, data("conn-one-way-note")]);

        // A domain the preset table knows: the servers are stated and the fold stays shut.
        await page.locator('[data-testid="conn-field-email-address"]').fill("me@163.com");
        await page.locator('[data-testid="conn-autofill"]').waitFor({ state: "visible", timeout: 8000 });
        // …then wait for the ANSWER to the address we just typed. The line is visible the moment ANY
        // autofill answer lands — including the wizard's own "not recognized" paint that is already
        // on screen before the debounced request for "me@163.com" comes back — so reading it right
        // after `visible` races the request. Run 35509231771 read `没认出这个邮箱域名…` here and
        // reported a product defect that was the harness reading a stale line. Bounded, and the
        // assertion below is unchanged: if the right answer never lands, this still fails, with the
        // line's own text in the message.
        await page
          .locator('[data-testid="conn-autofill"]')
          .filter({ hasText: "imap.163.com" })
          .first()
          .waitFor({ state: "visible", timeout: 15000 })
          .catch(() => {});
        const detected = await page.locator('[data-testid="conn-autofill"]').innerText();
        if (!detected.includes("imap.163.com")) {
          throw new Error(
            `no detected servers: ${detected} | autofill answers: ` +
              (autofillAnswers.length ? autofillAnswers.join(" || ") : "(the app never asked)"),
          );
        }
        if (await page.locator('[data-testid="conn-field-email-imap_host"]').isVisible().catch(() => false)) {
          throw new Error("a KNOWN domain unfolded the server fields");
        }
        await scan("06c-connectors-email-wizard-known-domain", [...EMAIL, data("conn-autofill")]);

        // 负向对照: an unknown domain unfolds the host/port block with EMPTY inputs.
        await page.locator('[data-testid="conn-field-email-address"]').fill("me@unheard-of-company.example");
        await page.locator('[data-testid="conn-field-email-imap_host"]').waitFor({ state: "visible", timeout: 8000 });
        const invented = await page.locator('[data-testid="conn-field-email-imap_host"]').inputValue();
        if (invented !== "") throw new Error(`the wizard invented an IMAP host: ${invented}`);
        console.log(
          `  ✔ 06c-connectors-email-wizard ran: 2 fields asked, servers detected (${detected.trim()}), ` +
          "and an unknown domain unfolded empty host/port fields",
        );
        await scan("06c-connectors-email-wizard", [...EMAIL, data("conn-field-email-imap_host")]);
      } finally {
        page.off("response", recordAutofill);
      }
    },
    after: async (page) => {
      await page.keyboard.press("Escape");
      await page.locator(data("add-connection-modal")).waitFor({ state: "hidden", timeout: 8000 });
      await returnToWork(page);
    },
  },
  {
    name: "07-onboarding",
    // The shared onboarding UI opens with the app event. Desktop first launch is outside this gate.
    required: true,
    witnesses: [data("onboarding"), data("ob-provider-gallery"), data("ob-local-run")],
    // First-run wizard (Onboarding.tsx): only reachable on a fresh desktop install
    // (isTauri + not onboarded). Force it by dispatching the same event the
    // Settings ▸ "Run setup again" path uses.
    run: async (page) => {
      await page.evaluate(() => window.dispatchEvent(new Event("coworker:open-onboarding")));
      await page.waitForTimeout(1500);
      await page.locator('[data-testid="onboarding"]').waitFor({ state: "visible", timeout: 8000 });
    },
  },
  {
    name: "17q-local-tier",
    required: true,
    // `continue`: this step walks the onboarding flow 07 just opened. A boot reset is NOT an
    // equivalent pre-state for it — measured, not assumed (阶段 A 收口 补): with the retry's reset
    // in front of it, `[data-testid="local-estimate"]` never arrived inside the step's unchanged 8s
    // budget on a cold page, while the very same step passes on its own pre-state.
    entry: "continue",
    // 17q — the local-tier offer, scanned in both states: "this machine can take it, here is
    // what it will use" and "this machine cannot, here is the way that works". Reachable from
    // the shell by the same event Settings uses, so this is a real screen, not a mock.
    run: async (page, bounds) => {
      if (!bounds || typeof bounds.remainingMs !== "function") throw new Error("17q requires its shared step deadline");
      if (UNCLEAN_LOCAL_TIER_SCOPES.has(page)) throw new Error("17q cannot reuse an unsettled owned fixture scope");
      const statusWitnesses = [];
      const fixtureIssues = [];
      const pendingLocalRoutes = new Set();
      let refusedLocalWrites = 0;
      let entryFetch;
      let fitFetch;
      let noFitFetch;
      let scopeClean = true;
      const issue = (stage, code, extra = {}) => fixtureIssues.push({ stage, code, ...extra });
      // Only this callback's completion promises count as owned work. A fulfilled response/paint
      // can precede its finally; named unroute alone does not wait for those invocations.
      const localSetupReadiness = (route) => {
        let complete;
        const completed = new Promise((resolve) => { complete = resolve; });
        pendingLocalRoutes.add(completed);
        return (async () => {
          let stage = "method";
          let code = "failed";
          let statusCode;
          try {
            if (route.request().method() !== "GET") {
              refusedLocalWrites++;
              stage = "abort";
              await route.abort("blockedbyclient");
              return;
            }
            if (new URL(route.request().url()).pathname !== "/v1/local-setup/status") {
              stage = "continue";
              await route.continue();
              return;
            }
            stage = "fetch";
            const response = await route.fetch();
            stage = "http";
            statusCode = response.status();
            if (statusCode !== 200) { code = "non_200"; throw new Error("status HTTP failure"); }
            stage = "status_json";
            const body = await response.json();
            stage = "shape";
            if (body.ok !== true || typeof body.binary !== "boolean" || typeof body.server_alive !== "boolean") {
              throw new Error("status detection shape failure");
            }
            const payload = { ...body, binary: true, server_alive: true };
            const same = (key) => JSON.stringify(payload[key]) === JSON.stringify(body[key]);
            const unchanged = Object.keys(body).filter((key) => key !== "binary" && key !== "server_alive").every(same);
            stage = "preservation";
            if (!unchanged) throw new Error("status non-detection fields changed");
            stage = "fulfill";
            await route.fulfill({ response, json: payload });
            statusWitnesses.push({
              ok: body.ok === true, binary_present: body.binary === true, server_alive: body.server_alive === true,
              hardware_unchanged: same("hardware"), tiers_unchanged: same("tiers"), other_fields_unchanged: unchanged,
            });
          } catch {
            issue(stage, code, stage === "http" ? { status_code: statusCode } : {});
            try { await route.abort("failed"); }
            catch { issue("abort", "failed"); scopeClean = false; }
          } finally {
            pendingLocalRoutes.delete(completed);
            complete();
          }
        })();
      };
      await page.route("**/v1/local-setup/**", localSetupReadiness);
      let originalRunFailed = false;
      let originalRunError;
      let pendingBeforeSettlement = 0;
      try {
        entryFetch = await page.evaluateHandle(() => window.fetch);
        // Keep the existing fit verdict fixture scoped to these two scans.
        fitFetch = await page.evaluateHandle((original) => {
          const owned = async (input, init) => {
            const url = typeof input === "string" ? input : (input && input.url) || "";
            const response = await original.call(window, input, init);
            if (!url.includes("/v1/local-setup/status")) return response;
            const body = await response.json();
            const rec = body.recommendation || {};
            const json = (payload) =>
              new Response(JSON.stringify(payload), {
                status: 200,
                headers: { "content-type": "application/json" },
              });
            if (rec.fits) return json(body);
            const smallest = (body.tiers || []).find((t) => t && t.quant) || {};
            const size = Number(smallest.size_gb || 1.9);
            return json({
              ...body,
              recommendation: {
                ...rec,
                fits: true,
                code: "fits",
                model: smallest.model || rec.model || "llama3.2:3b",
                quant: smallest.quant || rec.quant || "q4_K_M",
                expected_gb: String(size),
                disk_needed_gb: String(size + 4),
                honest_path: null,
                next_step: null,
                reason:
                  rec.reason ||
                  "pinned fit verdict for this gate; the readings still come from this machine",
              },
            });
          };
          window.fetch = owned;
          return owned;
        }, entryFetch);
        await page.evaluate(() => window.dispatchEvent(new Event("coworker:open-onboarding")));
        // A continued retry inherits LocalSetup.localMode. Re-enter through its real Back control.
        if (bounds.attempt > 1) {
          const back = page.locator('[data-testid="local-back"]').first();
          if (await back.isVisible()) await back.click();
          await page.locator('[data-testid="ob-provider-gallery"]').waitFor({ state: "visible", timeout: 10000 });
        }
        await page.locator('[data-testid="ob-local-run"]').first().click({ timeout: 10000 });
        await page
          .locator('[data-testid="local-model-pane"]')
          .waitFor({ state: "visible", timeout: 20000 });
        const ram = await page.locator('[data-testid="local-hw-ram"]').first().getAttribute("data-gb");
        if (!ram || Number.isNaN(Number(ram))) {
          throw new Error(`the offer does not name this machine's RAM (data-gb=${ram})`);
        }
        await page.waitForSelector('[data-testid="local-estimate"]', { state: "visible", timeout: 8000 });
        await bounds.scan("17q-local-tier-fits", [data("local-model-pane"), data("local-hw-ram"), data("local-estimate")]);
        // second state: a machine whose free disk is below the headroom — no install offered
        noFitFetch = await page.evaluateHandle((original) => {
          const owned = async (input, init) => {
            const url = typeof input === "string" ? input : (input && input.url) || "";
            const response = await original.call(window, input, init);
            if (!url.includes("/v1/local-setup/status")) return response;
            const body = await response.json();
            body.hardware = { ...body.hardware, disk_free_gb: 0.9 };
            body.recommendation = {
              fits: false,
              code: "disk_below_headroom",
              model: null,
              ram_gb: body.hardware.mem_total_gb,
              free_gb: 0.9,
              need_gb: 5.9,
              need_ram_gb: 8,
              detail: "installing llama3.2:3b needs 1.9 GB + 4.0 GB headroom; only 0.9 GB is free",
              next_step: "这台机器建议直接连接你选择的模型服务商：本地档跑不动就不装。",
              honest_path: "cloud_provider",
            };
            return new Response(JSON.stringify(body), {
              status: 200,
              headers: { "content-type": "application/json" },
            });
          };
          window.fetch = owned;
          return owned;
        }, entryFetch);
        await page.locator('[data-testid="local-back"]').first().click();
        await page.locator('[data-testid="ob-local-run"]').first().click({ timeout: 10000 });
        await page.waitForSelector('[data-testid="local-no-fit"]', { state: "visible", timeout: 15000 });
        const buttons = await page.locator('[data-testid="local-pull"]').count();
        if (buttons !== 0) throw new Error(`the honest path still offers ${buttons} download button(s)`);
        await bounds.scan("17q-local-tier", [data("local-model-pane"), data("local-no-fit"), data("local-no-fit-sentence")]);
        console.log("  ✔ 17q-local-tier ran: readings + estimate scanned, and the no-fit state offers no install");
      } catch (error) {
        originalRunFailed = true;
        originalRunError = error;
      } finally {
        pendingBeforeSettlement = pendingLocalRoutes.size;
        // Use only the remainder of this step's existing shared 90s budget, never a new retry budget.
        while (pendingLocalRoutes.size) {
          const remaining = bounds.remainingMs();
          if (remaining <= 0) { issue("pending", "deadline_exhausted"); scopeClean = false; break; }
          let timer;
          const settled = await Promise.race([
            Promise.all([...pendingLocalRoutes]).then(() => true),
            new Promise((resolve) => { timer = setTimeout(() => resolve(false), remaining); }),
          ]);
          clearTimeout(timer);
          if (!settled) { issue("pending", "deadline_exhausted"); scopeClean = false; break; }
        }
        try { await page.unroute("**/v1/local-setup/**", localSetupReadiness); }
        catch { issue("unroute", "failed"); scopeClean = false; }
        if (entryFetch) {
          try {
            const restored = await page.evaluate(({ base, fit, noFit }) => {
              if (window.fetch === base) return true;
              if (window.fetch !== fit && window.fetch !== noFit) return false;
              window.fetch = base;
              return true;
            }, { base: entryFetch, fit: fitFetch || null, noFit: noFitFetch || null });
            if (!restored) { issue("fetch_restore", "ownership_lost"); scopeClean = false; }
          } catch { issue("fetch_restore", "failed"); scopeClean = false; }
        }
        for (const handle of [noFitFetch, fitFetch, entryFetch]) {
          if (handle) {
            try { await handle.dispose(); }
            catch { issue("fetch_dispose", "failed"); }
          }
        }
        if (!scopeClean) UNCLEAN_LOCAL_TIER_SCOPES.add(page);
        console.log(`[axe-audit] 17q-local-tier status witnesses: ${JSON.stringify({
          real_status_reads: statusWitnesses.length, refused_local_writes: refusedLocalWrites,
          fixture_issues: fixtureIssues.length, fixture_issue_details: fixtureIssues,
          pending_before_settlement: pendingBeforeSettlement, pending_after_settlement: pendingLocalRoutes.size,
          original_run_failed: originalRunFailed, witnesses: statusWitnesses,
        })}`);
      }
      if (originalRunFailed) throw originalRunError;
      if (fixtureIssues.length || refusedLocalWrites !== 0 || statusWitnesses.length < 2) {
        throw new Error("the local-tier read-only fixture did not preserve two real status reads with zero local writes and no fixture issues");
      }
    },
  },
];

(async () => {
  const browser = await chromium.launch();
  const all = [];
  const scanned = [];
  const pageErrors = [];
  const requiredFailures = [];
  const unauditedSteps = [];

  // The harness's own "the app is usable" landmark — the same two waits the boot used to make, at
  // the same 30s budgets, now inside the shared bounded loop so "loaded but never came up" is
  // retried with a fresh navigation and reported by name.
  const auditAppReady = async (page, timeout = 30000) => {
    await page.waitForSelector('[data-testid="app-root"]', { state: "attached", timeout });
    await page.waitForSelector(".composer-row", { state: "visible", timeout });
  };

  // One step, run inside the shared bounds. Attempts after the first re-establish the step's entry
  // state first: a step that starts from the app's own boot screen gets a real boot (the stronger
  // reset the visual harness's navigation retry already uses), and the two steps that read what the
  // previous step left behind say so with `entry: "continue"` and are NOT reset under them.
  const runStep = (theme, step, page) => {
    const stepDeadline = Date.now() + STEP_BUDGET_MS;
    return withRetry(
      `${theme}/${step.name}`,
      async ({ attempt }) => {
        if (FAULT === "late-anchor" && attempt === 1 && step.name === FAULT_STEP) {
          await armLateAnchor(page);
        }
        if (attempt > 1 && STEP_BOOT_RESET && step.entry !== "continue") {
          console.log(
            `  (step reset) ${theme}/${step.name}: attempt ${attempt} starts from a fresh boot ` +
              `(the failed attempt left the page somewhere this step did not ask for)`,
          );
          await openPage(page, BASE, {
            label: `${theme}/${step.name} (reset before attempt ${attempt})`,
            ready: auditAppReady,
          });
        }
        if (FAULT === "first-attempt-fails" && attempt === 1) {
          throw new Error("injected negative control: attempt 1 refused before touching the page");
        }
        const captures = [];
        const scan = async (name, witnesses) => {
          captures.push(await captureAudit(page, theme, name, witnesses));
        };
        await step.run?.(page, { attempt, remainingMs: () => Math.max(0, stepDeadline - Date.now()), scan });
        if (step.witnesses) await scan(step.name, step.witnesses);
        if (!captures.length) throw new Error("step completed without a target scan");
        await step.after?.(page);
        return captures;
      },
      {
        // An `optional` step cannot change this gate's verdict (a missing folder gate is an expected
        // shape, not a defect), so it is not worth a boot reset — one bounded attempt, named, is
        // what it gets. Everything else gets the full bounds.
        attempts: step.optional ? 1 : STEP_ATTEMPTS,
        budgetMs: STEP_BUDGET_MS,
        tag: "step",
        headline: "step did not settle",
        log: (line) => console.log(line),
      },
    );
  };

  for (const theme of ["light", "dark"]) {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await ctx.newPage();
    page.on("pageerror", (e) => pageErrors.push(`${theme}: ${String(e).slice(0, 160)}`));
    page.on("console", (m) => {
      if (m.type() === "error") pageErrors.push(`${theme}: ${m.text().slice(0, 120)}`);
    });

    await page.addInitScript(([theme, ws]) => {
      try {
        localStorage.clear();
        localStorage.setItem("openwork-theme", theme);
        localStorage.setItem("openwork-language", "zh");
      } catch {}
    }, [theme, WS_PATH]);
    fs.mkdirSync(WS_PATH, { recursive: true });

    // `networkidle` is a PROXY for "the app is up", and it is not a good one here: the app holds a
    // WebSocket and keeps polling, so a loaded machine can keep the connection table busy past the
    // budget — run 35499442256's visual job died exactly that way (its first `goto` timed out with
    // zero assertions). Wait for the app's own state instead, and fail loudly if it never comes —
    // bounded, and with every attempt's own reason if it never does.
    await openPage(page, BASE, { label: `${theme} boot`, ready: auditAppReady });
    await page.waitForTimeout(800);
    await assertTarget(page);
    // Exercise the same check used immediately before screenshots and scans against a real
    // wrong page. The booted Work surface must never satisfy the Models step's audit target.
    await assert.rejects(
      requireAuditSurface(page, `${theme}/wrong-page control`, MODELS, 250),
      /missing visible audit target/,
    );
    console.log(`[axe-audit] ${theme} wrong-page control: Work home rejected as Models`);
    await openSettingsTab(page, "appearance");
    await requireAuditSurface(page, `${theme}/General controls`, [SETTINGS, data("settings-advanced-summary")]);
    await assert.rejects(
      requireAuditSurface(page, `${theme}/General is not Models`, MODELS, 250),
      /missing visible audit target/,
    );
    console.log(`[axe-audit] ${theme} wrong-page control: General settings rejected as Models`);
    await returnToWork(page);
    await injectFault(page);

    for (const step of STEPS) {
      let captures;
      try {
        ({ value: captures } = await runStep(theme, step, page));
      } catch (e) {
        if (step.optional) continue; // gate absent = not the empty state; skip quietly
        // Three outcomes, said out loud. A required step that did not run is a HOLE and fails the
        // gate; an explicitly `unaudited` surface is reported to the conclusion as NOT COVERED
        // (the audit must not claim it); anything else is a plain skip of an optional gate.
        const kind = step.required ? "[FAIL]" : step.unaudited ? "[UNAUDITED]" : "[skip]";
        // A bounded failure already names the step, the bound and every attempt's own reason (with
        // the locator in it); keep that whole line instead of truncating it back to "TimeoutError".
        const named = e instanceof BoundedFailure ? e.message : String(e);
        const line = `${kind} ${theme}/${step.name}: ${named.slice(0, 600)}`;
        console.log(line);
        if (step.required) requiredFailures.push(line);
        if (step.unaudited) unauditedSteps.push(`${theme}/${step.name}`);
        continue;
      }
      for (const { name, screenshot, witnesses, result } of captures) {
        scanned.push({ theme, step: name, screenshot, witnesses });
        const p0 = result.violations.filter((v) => v.impact === "critical" || v.impact === "serious");
        const p1 = result.violations.filter((v) => v.impact === "moderate" || v.impact === "minor");
        console.log(`\n=== ${theme}/${name} ===`);
        console.log(`P0 (critical/serious): ${p0.length} | P1 (moderate/minor): ${p1.length}`);
        for (const v of [...p0, ...p1]) {
          const target = v.nodes[0];
          const fail = target.failureSummary ? target.failureSummary.replace(/\s+/g, " ").slice(0, 220) : "";
          console.log(`  [${v.impact}] ${v.id} — ${v.help}\n      ${target.target.join(" ")}\n      ${fail}`);
          all.push({ theme, step: name, impact: v.impact, id: v.id, help: v.help, target: target.target.join(" "), nodes: v.nodes.length, failure: fail });
        }
      }
    }
    await ctx.close();
  }

  const p0Count = all.filter((x) => x.impact === "critical" || x.impact === "serious").length;
  const unaudited = [...new Set(unauditedSteps)];
  console.log(
    `\n[axe-audit] total: ${all.length} | P0: ${p0Count} | requiredStepsFailed: ${requiredFailures.length} | ` +
      `pageErrors: ${pageErrors.length ? pageErrors.slice(0, 4).join(" | ") : "none"}`,
  );
  // Browser onboarding uses the app event. Native first-launch UI requires its own evidence.
  console.log(
    `[axe-audit] NOT AUDITED (${unaudited.length}): ${unaudited.length ? unaudited.join(", ") : "none"}`,
  );
  fs.writeFileSync(path.join(OUT, "violations.json"), JSON.stringify(all, null, 2));
  fs.writeFileSync(path.join(OUT, "scanned-surfaces.json"), JSON.stringify(scanned, null, 2));
  await browser.close();
  // CI gate: a critical/serious violation fails the build, so does a REQUIRED surface the audit
  // never reached — and so does an uncaught JS error or console error on any audited page. That
  // last one was the hole: a surface that throws after paint could still be scored "clean on the
  // part that rendered", which is exactly how a page-broken build passed this gate (P1.3, audit
  // fix 2026-09-19). `unaudited` surfaces are named above and do not fail the gate; they must be
  // covered by a harness that can actually reach them (the desktop app / a fresh install).
  process.exit(p0Count || requiredFailures.length || pageErrors.length ? 1 : 0);
})().catch((e) => {
  console.error("AXE AUDIT HARNESS FAIL", e);
  process.exit(2);
});
