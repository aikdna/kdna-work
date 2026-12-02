import { test, expect } from "./fixtures";

const MOD = process.platform === "darwin" ? "Meta" : "Control";

// Startup has its own bounded witness; the HUD assertions below keep their normal deadlines.
async function waitForRealShell(page: import("@playwright/test").Page) {
  await page.waitForFunction(async () => {
    const visible = (node: Element | null) => {
      if (!node) return false;
      const rect = node.getBoundingClientRect();
      const style = getComputedStyle(node);
      return rect.width > 0 && rect.height > 0 && style.display !== "none" &&
        style.visibility !== "hidden" && style.visibility !== "collapse" && Number(style.opacity) > 0;
    };
    const ready = () => {
      const root = document.querySelector('[data-testid="app-root"]');
      return visible(root) && visible(root?.querySelector(".sidebar") ?? null) &&
        document.querySelector(".boot-splash") === null;
    };
    for (let frame = 0; frame < 3; frame++) {
      await new Promise<void>(resolve => requestAnimationFrame(() => resolve()));
      if (!ready()) return false;
    }
    return true;
  }, undefined, { timeout: 15_000, polling: "raf" });
}

/**
 * Press an accelerator until its effect is on screen.
 *
 * The shell registers its window-level key handlers on mount, behind the boot splash — under a
 * loaded machine the splash can outlast a single press, and "the key did nothing" would be a
 * harness artefact rather than a defect. The loop stops the instant the effect appears, so it can
 * never toggle the same control twice.
 */
async function pressUntil(
  page: import("@playwright/test").Page,
  key: string,
  ready: () => Promise<boolean>,
  tries = 20,
): Promise<boolean> {
  for (let i = 0; i < tries; i++) {
    await page.keyboard.press(key);
    if (await ready()) return true;
    await page.waitForTimeout(400);
  }
  return false;
}

// 阶段 17m — the top-right overview HUD (Owner direction 2026-09-21).
//
// The owner's complaint was structural: "概览性的信息不应该放在折叠的窗口里." This spec pins the
// replacement shape end to end, in a browser, against the hermetic mock:
//   · the overview facts are readable without opening a fold or a tab;
//   · the HUD is a floating overlay — opening and closing it leaves the panel's width, its active
//     tab and its scroll position untouched (the two controls are independent);
//   · ⌘⇧I toggles it and Esc closes it;
//   · the HUD and the panel's docked head state the SAME numbers, because they read one provider.

test.beforeEach(async ({ page }) => {
  // Deterministic facts. Every one of these is a READ-ONLY projection of state that already
  // exists; pinning them here is what makes the six numbers assertable.
  await page.route("**/v1/kdna/subagents", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        subagents: [
          { subagent_id: "s1", kind: "explore", state: "RUNNING", goal_id: null, verdict: null },
          { subagent_id: "s2", kind: "explore", state: "RUNNING", goal_id: null, verdict: null },
        ],
      }),
    }),
  );
  // The read is session-scoped now (对抗审计 R5-d), so the stub matches with a query string too.
  await page.route("**/v1/background-tasks*", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        tasks: [
          {
            task_id: "bg-1", command: "npm run dev -- --port 5199", cwd: "/tmp/w",
            session_id: "S", started_at: 1, status: "running", exit_code: null,
          },
          {
            task_id: "bg-2", command: "pytest -q", cwd: "/tmp/w",
            session_id: "S", started_at: 2, status: "exited", exit_code: 0,
          },
        ],
      }),
    }),
  );
  await page.route(/\/v1\/sessions\/[^/]+\/environment/, (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        available: true, path: "/tmp/w", is_repo: true, branch: "main", detached: false,
        changed: 2, insertions: 12, deletions: 3, untracked: 0,
        upstream: "origin/main", ahead: 1, behind: 0,
      }),
    }),
  );
  await page.route("**/v1/automations", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        tasks: [
          {
            id: "au1", title: "每日总结", instructions: "", schedule: "每天", workspace: "/tmp/w",
            agent: "cowork", enabled: true, next_run: Math.floor(Date.now() / 1000) + 3600,
            last_run: null, last_status: null, run_count: 0, notify_on_completion: false,
            always_allowed: [],
          },
        ],
      }),
    }),
  );
});

test("概览默认即读：不开任何折叠、不开任何 tab，所属事实都在", async ({ page }) => {
  await page.goto("/");
  await waitForRealShell(page);
  // The shared conversation header also belongs to an empty welcome screen.
  // Its visible overview door and keyboard twin must both reach the same panel.
  const head = page.getByTestId("session-head");
  await expect(head).toHaveCount(1);
  await expect(head).toBeVisible();
  const overview = head.getByTestId("hud-toggle");
  await expect(overview).toBeVisible();
  await expect(overview).toBeEnabled();
  await expect(overview).toHaveAttribute("aria-expanded", "false");
  await expect(page.getByTestId("hud-panel")).toHaveCount(0);
  await overview.click();
  await expect(page.getByTestId("hud-panel")).toBeVisible();
  await expect(overview).toHaveAttribute("aria-expanded", "true");
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("hud-panel")).toHaveCount(0);
  await expect(overview).toHaveAttribute("aria-expanded", "false");
  await expect(overview).toBeFocused();

  await pressUntil(page, `${MOD}+Shift+I`, () =>
    page.getByTestId("hud-panel").isVisible().catch(() => false),
  );
  const hud = page.getByTestId("hud-panel");
  await expect(hud).toBeVisible();

  // Healthy subagent activity belongs to the current turn (C2), not a duplicate HUD row.
  // The remaining overview facts are directly readable in this open card.
  await expect(page.getByTestId("hud-fact-subagents")).toHaveCount(0);
  await expect(page.getByTestId("hud-fact-background")).toContainText("1");
  // 对抗审计 R5-d: the label says WHICH conversation the processes belong to.
  await expect(page.getByTestId("hud-label-background")).toHaveText(/本会话|this conversation/i);
  await expect(page.getByTestId("hud-fact-automation")).toContainText(/\d{2}:\d{2}/);
  await expect(page.getByTestId("hud-fact-workspace")).toContainText("main");
  await expect(page.getByTestId("hud-fact-changes")).toContainText("+12");
  await expect(page.getByTestId("hud-fact-pending")).toBeVisible();
  // 对抗审计 R5-b: the label states the scope (all conversations), so this number can never be
  // confused with the sidebar badge, which counts THIS conversation.
  await expect(page.getByTestId("hud-label-pending")).toHaveText(/全部会话|all conversations/i);

  // The command lines are facts too (one row per background task)…
  await expect(page.getByTestId("hud-proc-bg-1")).toContainText("npm run dev");
  // …and the card contains no editing control and no disclosure control.
  await expect(hud.locator("input, textarea, select")).toHaveCount(0);
  await expect(hud.locator("[aria-expanded]")).toHaveCount(0);

  // Esc closes it.
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("hud-panel")).toHaveCount(0);
});

test("两个独立控件：开关浮层不改变停靠栏的宽度、tab 与滚动位置", async ({ page }) => {
  await page.goto("/");
  await pressUntil(page, `${MOD}+Shift+B`, () =>
    page.locator(".right-rail").isVisible().catch(() => false),
  );
  const rail = page.locator(".right-rail");

  // Put the panel in a real reading state: a tab open, and the body scrolled.
  await page.getByTestId("rail-add-view").click();
  await page.getByTestId("rail-add-files").click();
  await expect(page.getByTestId("rail-view-files")).toBeVisible();
  // `.right-rail` is the scroller (overflow-y: auto) — scroll the panel itself.
  await page.getByTestId("rail-view-files").evaluate((el) => {
    const scroller = el.closest(".right-rail") as HTMLElement;
    scroller.scrollTop = 40;
  });

  const before = await rail.evaluate((el) => ({
    width: Math.round(el.getBoundingClientRect().width),
    scroll: el.scrollTop,
  }));
  // The card must FLOAT: the composer (the column's layout anchor) keeps its box through both
  // toggles. This is the half of "no layout change" that a CSS `position: static` regression breaks.
  const composerBox = () =>
    page.locator(".composer").first().evaluate((el) => {
      const r = el.getBoundingClientRect();
      return `${Math.round(r.x)},${Math.round(r.y)},${Math.round(r.width)},${Math.round(r.height)}`;
    });
  const composerBefore = await composerBox();
  const filesVisible = await page.getByTestId("rail-view-files").isVisible();

  // Open the HUD (shortcut — this conversation predates the header, which the mock does not give
  // it), then close it. Neither move may disturb the panel.
  await pressUntil(page, `${MOD}+Shift+I`, () =>
    page.getByTestId("hud-panel").isVisible().catch(() => false),
  );
  await expect(page.getByTestId("hud-panel")).toBeVisible();
  // …measured WITH THE CARD UP — this is the assertion a `position: static` regression breaks
  // (the card becomes a flex row of `.main` and pushes the whole column down).
  expect(await composerBox()).toBe(composerBefore);
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("hud-panel")).toHaveCount(0);
  await pressUntil(page, `${MOD}+Shift+I`, () =>
    page.getByTestId("hud-panel").isVisible().catch(() => false),
  );
  await expect(page.getByTestId("hud-panel")).toBeVisible();
  await pressUntil(page, `${MOD}+Shift+I`, async () =>
    (await page.getByTestId("hud-panel").count()) === 0,
  );
  await expect(page.getByTestId("hud-panel")).toHaveCount(0);

  const after = await rail.evaluate((el) => ({
    width: Math.round(el.getBoundingClientRect().width),
    scroll: el.scrollTop,
  }));
  expect(after.width).toBe(before.width);
  expect(after.scroll).toBe(before.scroll);
  expect(await composerBox()).toBe(composerBefore);
  await expect(page.getByTestId("rail-view-files")).toBeVisible();
  expect(filesVisible).toBe(true);
});

test("17n：状态只在浮层里——右栏一个字都不说，也不跟卡片抢同一个数", async ({ page }) => {
  await page.goto("/");
  await pressUntil(page, `${MOD}+Shift+B`, () =>
    page.locator(".right-rail").isVisible().catch(() => false),
  );

  // 17n: the panel is the work surface. The numbers the retired docked head used to state are NOT
  // here in any form — if one comes back (however it is named), the class/element count fails.
  const aside = page.locator(".right-rail");
  await expect(aside.locator('[data-testid^="rail-dock"]')).toHaveCount(0);
  await expect(aside.locator(".rail-dock")).toHaveCount(0);
  await pressUntil(page, `${MOD}+Shift+I`, () =>
    page.getByTestId("hud-panel").isVisible().catch(() => false),
  );
  // Background processes still belong to the overview. Healthy subagents belong to the turn.
  await expect(page.getByTestId("hud-fact-background")).toContainText("1");
  const hudValue = (await page.getByTestId("hud-fact-background").innerText()).match(/\d+/)?.[0];
  expect(hudValue).toBe("1");
  await expect(page.getByTestId("hud-fact-subagents")).toHaveCount(0);
  // An untouched task opens the tool launcher without inventing results or their count.
  await expect(page.getByTestId("rail-doors")).toBeVisible();
  await expect(page.getByTestId("rail-tab-artifacts")).toHaveCount(0);
  await expect(page.getByTestId("rail-door-artifacts-count")).toHaveCount(0);
});

test("需要我：待审的门通向收件箱，而不是在这张卡里作答", async ({ page }) => {
  await page.goto("/");
  await pressUntil(page, `${MOD}+Shift+I`, () =>
    page.getByTestId("hud-panel").isVisible().catch(() => false),
  );
  await expect(page.getByTestId("hud-panel")).toBeVisible();

  await page.getByTestId("hud-door-inbox").click();
  // The card closes and the surface that owns the items takes over.
  await expect(page.getByTestId("hud-panel")).toHaveCount(0);
  await expect(page.getByTestId("inbox-filters")).toBeVisible();
});
