// Step 5 (D15, owner direction 2026-09-16): the conversation header owns the content column's
// top-left — the layout WorkBuddy, Codex and the rest of this family share — and the answer
// carries an identity row plus a STANDING action bar instead of a hover secret.
//
// Three things are pinned here that the visual harness cannot see on an empty first screen:
//   · the title's left edge IS the reading column's left edge (measured, both boxes);
//   · the finished turn's duration rides the answer's identity row (it used to float between the
//     transcript and the composer as a bare `> 用时 8s`);
//   · 引用 puts the message into the input box through the app's existing prefill channel.
import fs from "node:fs";
import path from "node:path";
import { expect } from "@playwright/test";
import { test } from "./fixtures";

// Step 12 (D22), the one surface no standalone harness can reach: the 历史 popover only exists
// once a conversation has turns, and building a turn needs the scripted agent this fixture
// provides. Same lesson as the step-7 declaration panel — a layer nothing ever opens is a hole in
// the gate rather than a quiet corner of the product.
const AXE_SOURCE = fs.readFileSync(
  path.resolve("node_modules", "axe-core", "axe.min.js"),
  "utf8",
);

const geometry = `(() => {
  const q = (s) => document.querySelector(s);
  const title = q('[data-testid="session-title"]');
  const card = q(".composer");
  const head = q('[data-testid="session-head"]');
  const actions = q('[data-testid="session-actions"]');
  const col = q(".main-chat");
  if (!title || !card || !head || !actions || !col) return null;
  const t = title.getBoundingClientRect();
  const c = card.getBoundingClientRect();
  const h = head.getBoundingClientRect();
  const a = actions.getBoundingClientRect();
  const first = q(".main-scroll .transcript > *");
  const btns = Array.from(actions.querySelectorAll("button")).filter(
    (b) => b.getBoundingClientRect().width > 0,
  );
  const lastBtn = btns[btns.length - 1];
  const lastSvg = lastBtn && lastBtn.querySelector("svg");
  const colR = col.getBoundingClientRect();
  return {
    titleLeft: Math.round(t.left),
    cardLeft: Math.round(c.left),
    titleTop: Math.round(t.top),
    colTop: Math.round(colR.top),
    colWidth: colR.width,
    titleLeftInset: t.left - colR.left,
    lastIconRightInset: lastSvg ? colR.right - lastSvg.getBoundingClientRect().right : null,
    headTop: Math.round(h.top),
    // D24: the head is ONE line, so the title's own centre is the band's centre.
    titleCentre: t.top + t.height / 2,
    titleBottom: t.bottom,
    actionsCentre: a.top + a.height / 2,
    firstItemTop: first ? first.getBoundingClientRect().top : null,
  };
})()`;

test("the header sits at the content column's left edge; the top strip keeps no title or model", async ({
  page,
}) => {
  await page.goto("/");
  // Step 8 (D18): an EMPTY conversation renders no head at all, so the head's own assertions run
  // once the conversation HAS history — which is the state the head describes. (The empty half is
  // asserted right here, before the first turn.)
  await expect(page.getByTestId("session-head")).toHaveCount(0);
  await page.getByText("Draft the launch note").first().click();

  // The facts line only exists once the session has history (unchanged rule); drive one turn so
  // the model fact is really on screen and can be checked where it now lives.
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("hello head");
  await box.press("Enter");
  await expect(page.getByText(/Echo: hello head/)).toBeVisible({ timeout: 10_000 });

  await expect(page.getByTestId("session-title")).toHaveText("Draft the launch note");
  // The retired layout centred the title on the top strip; that element is gone, not empty.
  await expect(page.locator(".main-title")).toHaveCount(0);

  const geom = (await page.evaluate(geometry))!;
  // Step 13 (D24) RETIRED the old "title left == input box left" rule. The owner's side-by-side
  // showed the cause of the "further right / smaller / more cramped" reading: our header was
  // trapped inside the 768px reading column (≈171px of inset in a 1375px window) while WorkBuddy's
  // header spans the whole content column. The header now uses the column's own gutter and is
  // asserted as a PROPORTION of the column, measured off the reference screenshot: name ink 25/935
  // = 0.0267, last icon ink 20/935 = 0.0214. The reading column (transcript + composer) is
  // untouched — so the title is deliberately NOT on the input box's left edge any more.
  const titleRatio = geom.titleLeftInset / geom.colWidth;
  expect(Math.abs(titleRatio - 0.0267)).toBeLessThanOrEqual(0.01);
  expect(geom.lastIconRightInset).not.toBeNull();
  const iconRatio = geom.lastIconRightInset! / geom.colWidth;
  expect(Math.abs(iconRatio - 0.0214)).toBeLessThanOrEqual(0.01);
  // Step 13 (D24, owner direction 2026-09-17): "标题和右上角的按钮目前太低了". The head used to ride
  // the flow BELOW a 48px strip (title top ≈62px); it now OCCUPIES that strip's band, so the head
  // starts at the column's top and both the title line and the action row centre on the axis the
  // rail's tools and the real window's traffic lights sit on (21.5px below the window's top edge —
  // the recorded value, `TRAFFIC_LIGHT_RECORD` in scripts/gui_visual_check.cjs).
  expect(geom.headTop - geom.colTop).toBeLessThanOrEqual(2);
  const AXIS = 21.5;
  expect(Math.abs(geom.titleCentre - AXIS)).toBeLessThanOrEqual(2);
  expect(Math.abs(geom.actionsCentre - AXIS)).toBeLessThanOrEqual(2);
  // …and the conversation starts at paragraph rhythm under that one line, not after a dead band.
  expect(geom.firstItemTop).not.toBeNull();
  expect(geom.firstItemTop! - geom.titleBottom).toBeLessThanOrEqual(48);
  // The retired 判断 chip is gone from here — and from everywhere else (D24).
  await expect(page.locator('[data-testid="judgment-chip"], .judgment-chip')).toHaveCount(0);
  // The band is still a window-drag surface now that real content covers it.
  await expect(page.getByTestId("session-head")).toHaveAttribute("data-tauri-drag-region", /.*/);

  // The head is ONE line: the session name. The facts line under it is gone (D24) — the model is
  // still on screen in the composer's chip and on every answer's action row, and the folder in the
  // composer's 空间 chip, so nothing was lost by removing a second line from the header.
  await expect(page.getByTestId("session-subtitle")).toHaveCount(0);
  await expect(page.locator(".session-sub")).toHaveCount(0);
  await expect(page.locator(".main-topbar")).not.toContainText("Claude Opus 4.8");

  // The head's one action is named and honest about what it searches.
  const search = page.getByTestId("session-action-search");
  await expect(search).toHaveAttribute("aria-label", /.+/);
  await expect(search).toHaveAttribute("title", /conversation|会话/);
});

test("the answer starts without an identity label, with measured timing and a message menu", async ({
  page,
}) => {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("hello head");
  await box.press("Enter");

  const answer = page.getByTestId("assistant-answer").last();
  await expect(answer).toBeVisible({ timeout: 10_000 });
  await expect(answer.getByTestId("message-identity")).toHaveCount(0);
  await expect(answer.getByTestId("message-context")).toHaveCount(0);
  const turn = page.getByTestId("completed-turn").last();

  // The turn that just finished states how long it took — on the MESSAGE, where that number
  // belongs. (The inline progress line is live-only now; it used to keep the frozen duration.)
  const completed = turn.getByTestId("message-completed");
  await expect(completed).toHaveText(/\d+s/, { timeout: 10_000 });
  await expect(completed).toHaveAttribute("title", /.+/);

  const menu = turn.getByTestId("message-actions");
  await expect(menu.locator("summary")).toBeVisible();
  await expect(menu.getByTestId("bubble-quote")).toBeHidden();
  const userStrip = page.locator(".group.self-end").last().getByTestId("bubble-copy").locator("xpath=..");
  await expect(userStrip).toHaveCSS("opacity", "0");
});

test("引用 hands the message back to the input box — nothing is sent", async ({ page }) => {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("hello quote");
  await box.press("Enter");

  const answer = page.getByTestId("assistant-answer").last();
  await expect(answer).toBeVisible({ timeout: 10_000 });
  const menu = page.getByTestId("completed-turn").last().getByTestId("message-actions");
  await menu.locator("summary").press("Enter");
  await menu.getByTestId("bubble-quote").click();

  // The quoted line lands in the box as a markdown quote, with an empty line under it to type on.
  await expect(box).toHaveValue(/^> .*Echo: hello quote/);
  // A prefill is a DRAFT: no new turn was started by the click.
  await expect(page.getByTestId("assistant-answer")).toHaveCount(1);
});

// ── Step 12 (D22/D23, owner direction 2026-09-17) ───────────────────────────────────────────
// The header's action group became WorkBuddy's row minus share (搜索 / 历史 / 展开折叠), the
// panel's width became the user's to drag, and its button became a Codex-style maximize.
// 阶段 17m (owner direction 2026-09-21) added a fourth standing control to that row — the door to
// the overview — because this row IS the window's top-right control row, and the owner asked for
// the overview to be one click away instead of folded into the panel. The assertions below name
// that fourth control explicitly, so a fifth one still fails.
// `ascii` here is not decoration: the mock returns no messages, so an empty conversation is the
// state most specs open on — and this step's first promise is that an empty one shows NOTHING at
// the top right.

test("an empty conversation shows nothing at the top right; history appears with the first turn", async ({
  page,
}) => {
  await page.goto("/");
  // No conversation header at all (D18), so no controls to offer in that corner.
  await expect(page.getByTestId("session-head")).toHaveCount(0);
  await expect(page.locator(".main-topbar-actions button")).toHaveCount(0);
  // The retired topbar toggle is gone from EVERY state, not just this one.
  await expect(page.locator('[aria-label="Show side panel"]')).toHaveCount(0);
  await expect(page.locator('[aria-label="Hide side panel"]')).toHaveCount(0);

  await page.getByText("Draft the launch note").first().click();
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("hello history");
  await box.press("Enter");
  await expect(page.getByText(/Echo: hello history/)).toBeVisible({ timeout: 10_000 });

  // Continuing a conversation keeps these actions in their own header slots.
  await expect(page.getByTestId("session-temporary-toggle")).toHaveCount(0);
  await expect(page.getByTestId("work-judgment-panel-toggle")).toBeVisible();
  await expect(page.getByTestId("session-action-search")).toBeVisible();
  await expect(page.getByTestId("session-action-history")).toBeVisible();
  await expect(page.getByTestId("session-action-panel")).toBeVisible();
  await expect(page.getByTestId("hud-toggle")).toBeVisible();
  for (const id of [
    "session-action-search",
    "session-action-history",
    "session-action-panel",
    "hud-toggle",
  ]) {
    const btn = page.getByTestId(id);
    await expect(btn).toHaveAttribute("aria-label", /.+/);
    await expect(btn).toHaveAttribute("title", /.+/);
  }
  // …and the panel toggle is NOT a second copy in the top strip (one function, one place).
  await expect(page.locator('.main-topbar-actions button[aria-label*="面板"]')).toHaveCount(0);
});

test("历史 lists this conversation's turns and really jumps to the one clicked", async ({ page }) => {
  await page.setViewportSize({ width: 1200, height: 700 });
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  for (const n of [1, 2, 3, 4, 5]) {
    await box.fill(`hello turn ${n}`);
    await box.press("Enter");
    await expect(page.getByText(new RegExp(`Echo: hello turn ${n}`))).toBeVisible({ timeout: 10_000 });
  }

  await page.getByTestId("session-action-history").click();
  const menu = page.getByTestId("turn-history");
  await expect(menu).toBeVisible();
  // One row per user message — the transcript's own turn count, not a guess.
  await expect(menu.locator(".turn-history-row")).toHaveCount(5);
  // The row names its own ordinal; the suite runs in whatever locale the fixture pins, so the
  // assertion accepts either rendering (the visual harness, which pins zh, checks the Chinese one).
  await expect(menu).toContainText(/第 5 轮|Turn 5/);

  // Park the column at the top, then jump to the FIRST turn and require both a moved scroll
  // position and the highlight landing on that turn's own anchor.
  const scroll = page.locator(".main-scroll");
  await scroll.evaluate((el) => { el.scrollTop = el.scrollHeight; });
  await page.waitForTimeout(150);
  const before = await scroll.evaluate((el) => Math.round(el.scrollTop));
  await menu.locator(".turn-history-row").first().click();
  await expect(menu).toHaveCount(0); // the list is a shortcut, not a trap
  const flashed = page.locator(".turn-anchor-flash").first();
  await expect(flashed).toHaveAttribute("data-item-index", "0");
  await expect
    .poll(() => scroll.evaluate((el) => Math.round(el.scrollTop)), { timeout: 4000 })
    .toBeLessThan(before - 40);
});

for (const theme of ["light", "dark"] as const) {
  test(`the open history popover has no accessibility violations — ${theme}`, async ({ page }) => {
    await page.context().addInitScript((t) => localStorage.setItem("openwork-theme", t), theme);
    await page.goto("/");
    await page.getByText("Draft the launch note").first().click();
    const box = page.getByTestId("composer-wrap").getByRole("textbox");
    await box.fill("hello a11y history");
    await box.press("Enter");
    await expect(page.getByText(/Echo: hello a11y history/)).toBeVisible({ timeout: 10_000 });

    await page.getByTestId("session-action-history").click();
    const menu = page.getByTestId("turn-history");
    await expect(menu).toBeVisible();

    await page.addScriptTag({ content: AXE_SOURCE });
    const result = await page.evaluate(async () => {
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      const axe = (window as any).axe;
      const r = await axe.run(document, { resultTypes: ["violations"] });
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      return r.violations.map((v: any) => ({ id: v.id, impact: v.impact, nodes: v.nodes.map((node: any) => node.target) }));
    });
    const p0 = result.filter((v: { impact: string }) => v.impact === "critical" || v.impact === "serious");
    expect(p0, `P0 violations over the history popover: ${JSON.stringify(p0)}`).toEqual([]);
    expect(result, `any violation: ${JSON.stringify(result)}`).toEqual([]);
    // …and the popover really was on screen while axe looked.
    await expect(menu).toBeVisible();
    await expect(menu.locator(".turn-history-row")).toHaveCount(1);
  });
}

test("the panel's width is dragged and remembered; the strip's button maximizes like Codex", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("hello panel");
  await box.press("Enter");
  await expect(page.getByText(/Echo: hello panel/)).toBeVisible({ timeout: 10_000 });

  await page.getByTestId("session-action-panel").click();
  const rail = page.locator(".right-rail");
  await expect(rail).toBeVisible();
  const railWidth = () => rail.evaluate((el) => Math.round(el.getBoundingClientRect().width));
  const chatMargin = () =>
    page.locator(".main-chat").evaluate((el) => Math.round(parseFloat(getComputedStyle(el).marginRight) || 0));

  // The two-stop switch is retired — its absence is the point of this step.
  await expect(page.getByTestId("rail-width-toggle")).toHaveCount(0);
  const start = await railWidth();

  const handle = page.getByTestId("rail-resize-handle");
  await expect(handle).toHaveAttribute("role", "separator");
  await expect(handle).toHaveAttribute("aria-orientation", "vertical");
  await expect(handle).toHaveAttribute("aria-valuenow", String(start));
  const grip = (await handle.boundingBox())!;
  await page.mouse.move(grip.x + grip.width / 2, grip.y + 120);
  await page.mouse.down();
  await page.mouse.move(grip.x + grip.width / 2 - 150, grip.y + 120, { steps: 10 });
  await page.mouse.up();
  await expect.poll(railWidth, { timeout: 3000 }).toBeGreaterThan(start + 100);
  const dragged = await railWidth();
  // One number drives the panel AND the column beside it (otherwise the chrome slides under it).
  expect(Math.abs((await chatMargin()) - dragged)).toBeLessThanOrEqual(2);
  // …and the choice survives a reload.
  expect(await page.evaluate(() => localStorage.getItem("coworker:rail-width:v1"))).toBe(String(dragged));
  await page.reload();
  await expect.poll(async () => {
    const width = await page.locator(".right-rail").evaluate((el) => Math.round(el.getBoundingClientRect().width));
    return Math.abs(width - dragged) <= 2;
  }, { timeout: 3000 }).toBe(true);
  const afterReload = await page.locator(".right-rail").evaluate((el) => Math.round(el.getBoundingClientRect().width));
  expect(Math.abs(afterReload - dragged)).toBeLessThanOrEqual(2);

  // Codex's maximize: the panel takes everything right of the sidebar, the conversation steps
  // aside, the LEFT RAIL STAYS.
  const room = await page.locator(".main-workspace").evaluate((el) => Math.round(el.getBoundingClientRect().width));
  await page.getByTestId("rail-maximize-toggle").click();
  await expect(page.locator(".main-chat")).toBeHidden();
  await expect(page.locator(".sidebar")).toBeVisible();
  await expect.poll(railWidth, { timeout: 3000 }).toBeGreaterThan(room - 4);

  await page.getByTestId("rail-maximize-toggle").click();
  await expect(page.locator(".main-chat")).toBeVisible();
  expect(Math.abs((await railWidth()) - afterReload)).toBeLessThanOrEqual(2);
});
