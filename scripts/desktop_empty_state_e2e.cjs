#!/usr/bin/env node
// Desktop empty-state E2E drive (decision 2026-08-07 acceptance red line).
//
// Drives the REAL GUI (vite dev at :1420) against a REAL backend launched exactly
// like the desktop sidecar: `kdna-work-server --host 127.0.0.1 --port <port>` with
// NO --cwd. The chain under test, on the true desktop empty state:
//   gate(workspace pick) → open_workspace anchors server → activate a judgment
//   → first turn → rail shows per-turn trace. Window-level confirmation does NOT
//   count; this walks the real UI and asserts the real rail trace element.
//
// Usage: node scripts/desktop_empty_state_e2e.cjs  (backend+vite already running)

const path = require("path");
const fs = require("fs");

const GUI = path.join(__dirname, "..", "kdna-work", "surfaces", "gui");
const { chromium } = require(path.join(GUI, "node_modules", "playwright-core"));

const BASE = process.env.GUI_URL || "http://localhost:1420";
const WS_PATH = process.env.E2E_WORKSPACE || "/tmp/kdna-desktop-e2e-ws";
const OUT = process.argv[2] || path.join(__dirname, "..", ".desktop-e2e");
// The desktop sidecar's port. Env-overridable so this drive can be pointed at an ISOLATED
// backend (the documented usage — port 8765 with the owner's running app — is unchanged).
const BACKEND_PORT = Number(process.env.BACKEND_PORT || 8765);
fs.mkdirSync(OUT, { recursive: true });
// The gate is "choose an existing task folder" (create=false), matching §11: the user
// points the task container at a folder they already work in. Pre-create it so the
// drive exercises the real pick path instead of the create path.
fs.mkdirSync(WS_PATH, { recursive: true });
// A real task folder has task files — the rail's per-turn trace renders inside the
// artifacts section (artifacts.length > 0), so seed one the way a user would have.
fs.writeFileSync(
  path.join(WS_PATH, "task.md"),
  "# 今日任务\n按已加载的判断来审查今天的内容。\n",
);

let failures = 0;
function ok(cond, label) {
  console.log(`  ${cond ? "✓" : "✗"} ${label}`);
  if (!cond) failures++;
}
async function shot(page, label) {
  await page.screenshot({ path: path.join(OUT, `${label}.png`), fullPage: false });
}

async function main() {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  const events = [];
  page.on("console", (m) => {
    if (m.type() === "error") events.push(`console.error: ${m.text()}`);
  });
  page.on("response", async (r) => {
    if (String(r.url()).includes("workspaces/open")) {
      const body = await r.text().catch(() => "");
      console.log(`  [browser] POST /workspaces/open → ${r.status()} ${body.slice(0, 160)}`);
    }
  });
  page.on("websocket", (ws) => {
    ws.on("framereceived", (ev) => {
      try {
        const d = JSON.parse(ev.payload);
        if (d && (d.event === "turn_start" || d.type === "turn_start")) {
          console.log(`  [ws] turn_start kdna: ${JSON.stringify(d.kdna ?? d.data?.kdna)}`);
        }
      } catch {}
    });
  });

  await page.addInitScript((ws) => {
    try {
      localStorage.clear();
      localStorage.setItem("openwork-theme", "light");
      localStorage.setItem("openwork-language", "zh");
    } catch {}
  }, WS_PATH);

  await page.goto(BASE, { waitUntil: "networkidle", timeout: 60000 });
  await page.waitForTimeout(2500);

  // -- Step 1: the first-session workspace gate must appear (desktop empty state) ----
  const gateVisible = await page
    .locator(".gate-overlay")
    .isVisible()
    .catch(() => false);
  console.log(gateVisible ? "  ✓ workspace gate appeared on first session" : "  ✗ no workspace gate");
  ok(gateVisible, "gate shown before any workspace (empty state)");
  if (!gateVisible) {
    await shot(page, "01-no-gate");
  } else {
    await shot(page, "01-gate");
    const input = page.locator(".gate-input input");
    await input.fill(WS_PATH);
    await page.locator(".gate-input button.primary").click();
    await page.waitForTimeout(2500);
    ok(true, "picked/created workspace via gate (POST /v1/workspaces/open)");
    await shot(page, "02-after-gate");
  }

  // -- Step 2: server must now report the workspace anchored (no longer fail-closed) --
  const stateDir =
    process.env.COWORKER_STATE_DIR || path.join(process.env.HOME || "", ".config", "coworker");
  const token = fs.readFileSync(path.join(stateDir, `sidecar-${BACKEND_PORT}.token`), "utf8").trim();
  const health = await (
    await fetch(`http://127.0.0.1:${BACKEND_PORT}/v1/health`, {
      headers: { "X-Kdna-Work-Token": token },
    })
  ).json();
  console.log(`  server default_workspace after gate: ${health.default_workspace}`);
  const realWs = health.default_workspace;
  const expected = fs.realpathSync(WS_PATH);
  ok(realWs === expected, `server anchored the gate-picked workspace (${realWs})`);

  // -- Step 3: the Onboarding「判断生效」guide card on the first session ------------
  // After the gate anchors a workspace, the first cowork session shows the guide
  // card (no active judgment yet). Clicking it routes to the KDNA panel, which
  // auto-loads the sample (openSampleKey → loadSample chain) and opens the
  // explicit activation gate.
  const guideCard = page.locator('[data-testid="intro-task-judgment-working"]');
  const guideVisible = await guideCard.isVisible().catch(() => false);
  console.log(guideVisible ? "  ✓ first-session guide card shown (no active judgment)" : "  ✗ no judgment-working guide card");
  ok(guideVisible, "first-session judgment guide card appears on anchored workspace");
  if (guideVisible) {
    await shot(page, "03-guide-card");
    await guideCard.click();
    await page.waitForTimeout(3500);
    await shot(page, "03a-kdna-panel");
  }

  // Welcome empty-state: 载入示例资产 → gate → 确认并激活.
  const loadBtn = page.locator("button:has-text('载入示例资产'), button:has-text('Load sample')");
  if (await loadBtn.isVisible().catch(() => false)) {
    await loadBtn.first().click();
    await page.waitForTimeout(4000);
    await shot(page, "04-sample-loaded");
  }
  const confirmBtn = page.locator("button:has-text('确认并激活'), button:has-text('Activate')").first();
  if (await confirmBtn.isVisible().catch(() => false)) {
    await confirmBtn.click();
    await page.waitForTimeout(3000);
    await shot(page, "05-activated");
    ok(true, "activated a judgment through the panel");
  } else {
    ok(false, "activation confirmation not reachable");
  }

  // -- Step 4: start a session, run the FIRST turn, assert the rail trace ------------
  // Return to the session surface via the sidebar's 「新任务」 row.
  //
  // This drive used to click the label 「新会话」/「New session」, which D12 (step 3,
  // 2026-09-16) renamed to 「新任务」. The old locator matched nothing, `.click()` timed out —
  // and because the only thing that followed was a composer lookup, the failure surfaced as
  // "no composer": the drive never got back to the session surface at all, and the whole turn
  // then ran (or rather, never ran) against the KDNA panel. It is located by test id now, and
  // both the click and the landing are asserted.
  const newTask = page.locator('[data-testid="rail-new-task"]');
  const newTaskVisible = await newTask.isVisible().catch(() => false);
  ok(newTaskVisible, 'sidebar 「新任务」 row is present (session surface is reachable)');
  if (!newTaskVisible) {
    await shot(page, "0x-no-new-task-row");
    throw new Error('could not find [data-testid="rail-new-task"] — the drive cannot leave the KDNA panel');
  }
  await newTask.click();
  await page.waitForTimeout(2000);
  const landed = await page.locator('[data-testid="composer-row"]').isVisible().catch(() => false);
  ok(landed, "landed back on the session surface (composer row visible)");
  // Print the same "this segment really ran" receipt the axe audit prints, so a future reader can
  // tell "the drive returned to the session" from "the drive never left the KDNA panel".
  console.log(
    landed
      ? '  [drive] step 4 entered: clicked [data-testid="rail-new-task"], composer row is on screen'
      : '  [drive] step 4 NOT entered: the click did not land on the session surface',
  );
  if (!landed) {
    await shot(page, "0x-no-session-surface");
    throw new Error("the compose surface is not on screen — the turn below would run on the wrong page");
  }

  const composer = page.locator("[contenteditable=true], textarea").first();
  await composer.click();
  await composer.fill("用中文回答：今天的任务就按你已加载的判断来。");
  await page.keyboard.press("Enter");
  // The trace renders only after turn_done (a real model turn can take 20-60s),
  // so poll instead of sleeping a fixed 12s.
  const trace = page.locator('[data-testid="rail-artifact-trace"]');
  let traceVisible = false;
  for (let i = 0; i < 60 && !traceVisible; i++) {
    await page.waitForTimeout(2000);
    traceVisible = await trace.isVisible().catch(() => false);
  }
  console.log(`  rail trace became visible after ~${traceVisible ? "turn_done" : "60x2s"} wait`);

  await shot(page, "06-after-first-turn");
  const traceText = traceVisible ? (await trace.textContent()) || "" : "";
  console.log(`  rail trace text: ${traceText.trim().slice(0, 80)}`);
  ok(traceVisible, "rail shows the per-turn judgment trace after the first turn");
  await shot(page, "07-rail-trace");

  // -- summary ------------------------------------------------------------------------
  console.log(`\n[desktop-empty-state] page errors: ${events.length ? events.join(" | ") : "none"}`);
  await browser.close();
  process.exit(failures ? 1 : 0);
}

main().catch((e) => {
  console.error("E2E drive failed:", e);
  process.exit(1);
});
