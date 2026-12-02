import type {Page} from "@playwright/test";
import {test, expect, SETTINGS, sendAppEvent} from "./fixtures";

const activeId = "activity-current";
const backgroundId = "activity-background";
const backgroundTitle = "Review the source notes";
const baseline = "1:background-baseline";
const returned = "2:background-returned";
const readKey = `coworker:reply-reading:local:session:${backgroundId}`;

type Message = {role: "user" | "assistant"; content: string; ts?: number};

function gate() {
  let release!: () => void;
  const waiting = new Promise<void>(resolve => {release = resolve;});
  return {waiting, release};
}

/** Extend the shared hermetic server, preserving its real app-event and session sockets. */
async function activityFixture(page: Page, theme: "light" | "dark", includeProject = false) {
  const historyGate = gate(), proofGate = gate();
  let historyRequests = 0, proofsReturned = 0, projectRunning = includeProject;
  const first: Message[] = [
    {role: "user", content: "Please review the supplied notes."},
    {role: "assistant", content: "The original notes have been reviewed.", ts: 10},
  ];
  let messages = first;
  const session = (session_id: string, title: string, response_revision: string, pinned: boolean) => ({
    session_id, title, response_revision, pinned, workspace: "", agent: "cowork",
    model: SETTINGS.model, mode: "interactive", messages: 2, archived: false,
    updated_at: pinned ? "2026-10-03 10:00:00" : "2026-10-02 10:00:00",
    attention: 0, liveness: "idle", subscriptions: [],
  });
  const rows = [session(activeId, "Prepare the meeting outline", "1:current-baseline", true),
    session(backgroundId, backgroundTitle, baseline, false)];
  await page.addInitScript(value => localStorage.setItem("openwork-theme", value), theme);
  await page.route("**/v1/settings", route => route.fulfill({json: {...SETTINGS, nav_layout: "flat"}}));
  // Keep this capture about project/session activity, with both rows in the narrow viewport.
  await page.route("**/v1/automations", route => route.fulfill({json: {tasks: []}}));
  // A local, signed-out scope is deliberate; the feature must not depend on a real account.
  await page.route("**/v1/super-assistant", route => route.fulfill({
    json: {ok: true, authenticated: false, identity: null},
  }));
  await page.route(/\/v1\/sessions(?:\?|$)/, route => route.fulfill({json: {sessions: rows}}));
  await page.route("**/v1/sessions/*/messages", async route => {
    const sid = decodeURIComponent(new URL(route.request().url()).pathname.split("/")[3]);
    if (sid !== backgroundId) {
      return route.fulfill({json: {
        messages: [{role: "user", content: "Prepare an outline."},
          {role: "assistant", content: "The meeting outline is ready.", ts: 1}],
        response_revision: "1:current-baseline", latest_response: {text: "The meeting outline is ready.", ts: 1},
      }});
    }
    const request = ++historyRequests;
    // Capture one server snapshot before either network delay, like the actual API.
    const snapshot = {
      messages: messages.map(message => ({...message})), response_revision: rows[1].response_revision,
      latest_response: {text: messages[messages.length - 1].content, ts: messages[messages.length - 1].ts ?? null},
    };
    await (request === 1 ? historyGate.waiting : proofGate.waiting);
    await route.fulfill({json: snapshot});
    if (request > 1) proofsReturned++;
  });
  await page.route("**/v1/projects?**", route => route.fulfill({json: {
    ok: true, projects: includeProject ? [{
      id: "activity-project", title: "Prepare the workshop", goal: "Review the workshop materials",
      workspace: "", scope: "project", status: "active", members: [], archived_members: [],
      coordinator_agent_id: "", coordinator_may_add_members: false,
      tasks: projectRunning ? {running: 1} : {reported: 1}, task_items: [],
      queued_tasks: [], interrupted_tasks: [], artifacts: 0, needs_you: [],
    }] : [], residents: [], team: [],
  }}));
  return {
    historyGate, proofGate,
    historyRequests: () => historyRequests,
    proofsReturned: () => proofsReturned,
    async update({reply, running}: {reply?: string; running: boolean}) {
      if (reply !== undefined) {
        messages = [...first, {role: "user", content: "Please check the second set of notes."},
          {role: "assistant", content: reply, ts: 20}];
        rows[1].response_revision = returned;
        rows[1].messages = messages.length;
        rows[1].updated_at = "2026-10-03 11:00:00";
      }
      rows[1].liveness = running ? "working" : "idle";
      await sendAppEvent(page, {type: "data_changed", data: {scope: "sessions"}});
    },
    async finishProject() {
      projectRunning = false;
      await sendAppEvent(page, {type: "data_changed", data: {scope: "projects"}});
    },
  };
}

async function awayFromSidebar(page: Page) {
  await page.mouse.move((page.viewportSize()?.width || 1000) - 40, 90);
}

async function afterPaint(page: Page) {
  await page.evaluate(() => new Promise<void>(resolve =>
    requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
}

async function bootWithBaseline(page: Page) {
  await page.goto("/");
  await page.bringToFront();
  await expect(page.locator(".sidebar").getByTitle(backgroundTitle)).toBeVisible();
  await expect(page.locator(".main-scroll")).toContainText("The meeting outline is ready.");
  await expect.poll(() => page.evaluate(key => localStorage.getItem(key), readKey)).toBe(baseline);
  await expect(page.getByTestId(`session-activity-${backgroundId}`)).toHaveCount(0);
  await expect(page.getByTestId(`session-activity-${activeId}`)).toHaveCount(0);
}

test("reply stays unread through loading and reading earlier text, then remains read after reload", async ({page}, testInfo) => {
  test.setTimeout(60000);
  await page.setViewportSize({width: 1440, height: 900});
  const server = await activityFixture(page, "light");
  await bootWithBaseline(page);
  const marker = page.getByTestId(`session-activity-${backgroundId}`);
  const ending = "The second review is complete and ready to use.";
  const longReply = Array.from({length: 32}, (_, index) =>
    `### Source note ${index + 1}\n\nThe supplied material has been checked against the meeting outline. Keep the original wording and its source reference together.`
  ).join("\n\n") + `\n\n${ending}`;
  await server.update({reply: longReply, running: false});
  await awayFromSidebar(page);
  await expect(marker).toHaveAttribute("data-state", "unread");
  await expect(marker).toBeInViewport();
  await page.screenshot({path: testInfo.outputPath("sidebar-unread-wide-light.png"), animations: "disabled"});

  await page.locator(".sidebar").getByTitle(backgroundTitle).click();
  await awayFromSidebar(page);
  await expect.poll(server.historyRequests).toBe(1);
  await expect(marker).toHaveAttribute("data-state", "unread");
  await expect(page.locator(".main-scroll")).not.toContainText(ending);
  server.historyGate.release();
  await expect(page.locator(".main-scroll")).toContainText(ending);
  await expect.poll(server.historyRequests).toBeGreaterThanOrEqual(2);
  // The transcript is present; reading proof is still in flight, so selection is insufficient.
  await expect(marker).toHaveAttribute("data-state", "unread");
  const scroll = page.locator(".main-scroll");
  await expect.poll(() => scroll.evaluate(el => el.scrollHeight - el.scrollTop - el.clientHeight)).toBeLessThan(32);
  await scroll.hover();
  await page.mouse.wheel(0, -12000);
  await expect.poll(() => scroll.evaluate(el => el.scrollHeight - el.scrollTop - el.clientHeight)).toBeGreaterThan(300);
  await expect.poll(() => page.evaluate(() => document.hasFocus() && document.visibilityState === "visible")).toBe(true);
  server.proofGate.release();
  await expect.poll(server.proofsReturned).toBeGreaterThan(0);
  await afterPaint(page);
  await expect(marker).toHaveAttribute("data-state", "unread");
  expect(await page.evaluate(key => localStorage.getItem(key), readKey)).toBe(baseline);

  // Idle conversations have no jump control; read to the end through the actual scroll port.
  await scroll.hover();
  await page.mouse.wheel(0, 12000);
  await expect.poll(() => scroll.evaluate(el => el.scrollHeight - el.scrollTop - el.clientHeight)).toBeLessThan(32);
  await expect(marker).toHaveCount(0);
  await expect.poll(() => page.evaluate(key => localStorage.getItem(key), readKey)).toBe(returned);
  await page.screenshot({path: testInfo.outputPath("sidebar-read-wide-light.png"), animations: "disabled"});
  await page.reload();
  await expect(page.locator(".main-scroll")).toContainText(ending);
  await expect(page.locator(".sidebar").getByTitle(backgroundTitle)).toBeVisible();
  await expect(marker).toHaveCount(0);
  expect(await page.evaluate(key => localStorage.getItem(key), readKey)).toBe(returned);
});

test("running replaces the dot; completion clears after foreground history and proof arrive", async ({page}, testInfo) => {
  test.setTimeout(60000);
  await page.setViewportSize({width: 1000, height: 720});
  const server = await activityFixture(page, "dark", true);
  await bootWithBaseline(page);
  const marker = page.getByTestId(`session-activity-${backgroundId}`);
  const project = page.getByTestId("project-running-activity-project");
  await expect(project).toHaveAttribute("data-state", "running");
  await server.update({running: true});
  await awayFromSidebar(page);
  await expect(marker).toHaveAttribute("data-state", "running");
  await server.update({reply: "The background source review has finished.", running: true});
  await expect(marker).toHaveAttribute("data-state", "running");
  await expect(marker.locator(".sidebar-activity-dot")).toHaveCount(0);
  await expect(marker).toBeInViewport();
  await expect(project).toBeInViewport();
  await page.screenshot({path: testInfo.outputPath("sidebar-running-narrow-dark.png"), animations: "disabled"});
  await server.update({running: false});
  await expect(marker).toHaveAttribute("data-state", "unread");
  await expect(marker).toBeInViewport();
  await page.screenshot({path: testInfo.outputPath("sidebar-returned-narrow-dark.png"), animations: "disabled"});
  await server.finishProject();
  await expect(project).toHaveCount(0);

  await page.locator(".sidebar").getByTitle(backgroundTitle).click();
  await awayFromSidebar(page);
  await expect.poll(server.historyRequests).toBe(1);
  server.historyGate.release();
  await expect(page.locator(".main-scroll")).toContainText("The background source review has finished.");
  await expect.poll(server.historyRequests).toBeGreaterThanOrEqual(2);
  await expect.poll(() => page.locator(".main-scroll").evaluate(el => el.scrollHeight - el.scrollTop - el.clientHeight)).toBeLessThan(32);

  // This journey covers a foreground reader. Native browser focus loss was not verified:
  // headless Chromium kept hasFocus() true across tabs. Focus/background/account races are
  // covered separately by the hook tests, not claimed by this browser fixture.
  await expect(marker).toHaveAttribute("data-state", "unread");
  expect(await page.evaluate(key => localStorage.getItem(key), readKey)).toBe(baseline);
  await expect.poll(() => page.evaluate(() => document.hasFocus() && document.visibilityState === "visible")).toBe(true);
  server.proofGate.release();
  await expect.poll(server.proofsReturned).toBeGreaterThan(0);
  await expect(marker).toHaveCount(0);
  await expect.poll(() => page.evaluate(key => localStorage.getItem(key), readKey)).toBe(returned);
});
