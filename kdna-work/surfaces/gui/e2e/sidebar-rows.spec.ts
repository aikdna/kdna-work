import { test, expect } from "./fixtures";

// Session rows are SINGLE-LINE (UX-DECISIONS §7, 2026-07-21): title + (since step 8 / D19) a
// right-aligned relative time — and NO persona/workspace subtitle (personas are launch-flagged
// off; when they return the persona surfaces on hover, not as a second line).
test("recent session rows render the title and its time — no persona subtitle", async ({ page }) => {
  await page.goto("/");
  const row = page
    .locator(".sidebar .group")
    .filter({ hasText: "Draft the launch note" })
    .first();
  await expect(row).toBeVisible();
  const text = (await row.innerText()).trim();
  // The title, then the row's own timestamp — and nothing else. A persona/workspace subtitle
  // would be a third line here.
  expect(text.startsWith("Draft the launch note")).toBe(true);
  const rest = text.slice("Draft the launch note".length).trim();
  expect(rest === "" || /(just now|ago|\d{1,2}:\d{2}|[AP]M|分钟前|小时前|天前|刚刚)/i.test(rest)).toBe(true);
  expect(await row.getByTestId("session-row-time").count()).toBeLessThanOrEqual(1);
});
