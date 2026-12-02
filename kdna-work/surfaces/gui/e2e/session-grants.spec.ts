import { openRailView, test, expect } from "./fixtures";
import type { Page } from "@playwright/test";

// Scripted HTTP through the real browser/product UI. This is not backend authorization proof.
const sid = "pinned-cowork-1";
const snapshot = { ok: true, session_id: sid, mode: "interactive", running: false, tools: ["write_file"], commands: ["printf 'exact command'  "] };
async function open(page: Page) {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  // D6 rev: the panel starts closed; the remembered grants live in the 审查 view.
  await openRailView(page, "review");
  await page.getByTestId("access-toggle").click();
  return page.getByTestId("session-grants");
}
test("shows exact remembered grants; failed persistence preserves them and retry confirms removal", async ({ page }) => {
  let attempts = 0;
  const bodies: unknown[] = [];
  await page.route("**/v1/sessions/*/grants", route => route.fulfill({ json: snapshot }));
  await page.route("**/v1/sessions/*/grants/revoke", async route => {
    bodies.push(route.request().postDataJSON()); ++attempts;
    await route.fulfill(attempts === 1 ? { status:500,json:{ok:false,error:"disk unavailable",code:"save_failed"} } : { json:{...snapshot,commands:[]} });
  });
  const panel = await open(page);
  const button = panel.getByRole("button", { name: "Revoke Exact commands: printf 'exact command'" });
  await button.focus(); await page.keyboard.press("Enter");
  await expect(panel.getByRole("alert")).toContainText("disk unavailable");
  await expect(panel.locator("code").last()).toHaveText("printf 'exact command'  ");
  await expect(panel.getByRole("alert")).toBeFocused();
  await button.click();
  await expect(button).toHaveCount(0);
  await expect(panel.getByText(/Remembered entry removed/)).toBeFocused();
  expect(bodies).toEqual([{kind:"command",value:"printf 'exact command'  "},{kind:"command",value:"printf 'exact command'  "}]);
});
test("a late refresh cannot restore a grant after confirmed revoke", async ({ page }) => {
  let holdRefresh = false;
  let held = false;
  let release!: () => void;
  const stale = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/v1/sessions/*/grants", async route => {
    if (holdRefresh) { held = true; await stale; }
    await route.fulfill({json:snapshot});
  });
  await page.route("**/v1/sessions/*/grants/revoke", route => route.fulfill({json:{...snapshot,tools:[]}}));
  const panel = await open(page);
  await expect(panel.getByText("write_file", {exact:true})).toBeVisible();
  // Initial mount may read twice under React StrictMode; arm the adversarial GET only
  // after the first visible snapshot, not by assuming an initial request ordinal.
  holdRefresh = true;
  await panel.getByRole("button", {name:"Refresh approvals"}).click();
  await expect.poll(() => held).toBe(true);
  await panel.getByRole("button", {name:"Revoke Tools: write_file"}).click();
  await expect(panel.getByText("write_file", {exact:true})).toHaveCount(0);
  await Promise.all([page.waitForResponse(r => r.url().endsWith("/grants")), Promise.resolve().then(release)]);
  await expect(panel.getByText("write_file", {exact:true})).toHaveCount(0);
});
test("unknown is not empty; focus refresh recovers and running work remains protected", async ({ page }) => {
  let recover = false;
  await page.route("**/v1/sessions/*/grants", route => route.fulfill(!recover
    ? {status:404,json:{ok:false,error:"not found",code:"not_found"}}
    : {json:{...snapshot,running:true}}));
  const panel = await open(page);
  await expect(panel.getByRole("alert")).toContainText("approvals are unknown");
  await expect(panel.getByText("No remembered entries in this group.")).toHaveCount(0);
  recover = true;
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(panel.getByRole("alert")).toHaveCount(0);
  await expect(panel.getByRole("button",{name:"Revoke Tools: write_file"})).toBeDisabled();
  await expect(panel).toContainText("awaiting recovery");
});
test("long commands remain complete and all pages are reachable at rail width", async ({ page }) => {
  const commands = Array.from({length:12}, (_,i) => `printf '${i}-${"long".repeat(90)}'  `);
  await page.route("**/v1/sessions/*/grants", route => route.fulfill({json:{...snapshot,commands}}));
  const panel = await open(page);
  await expect(panel.getByText("1–10 of 12")).toBeVisible();
  expect(await panel.locator("code").nth(1).textContent()).toBe(commands[0]);
  await panel.getByRole("button",{name:"Next Exact commands"}).click();
  await expect(panel.getByText("11–12 of 12")).toBeVisible();
  expect(await panel.locator("code").last().textContent()).toBe(commands[11]);
  expect(await panel.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true);
});
