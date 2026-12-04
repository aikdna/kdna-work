// Left-nav polish (§20): collapse (⌘B / brand button → reveal button docks it back) and the
// RECENT-header group/filter popover (Group by Persona↔Chronological, Filter by coworker).
import { expect } from "@playwright/test";
import { test } from "./fixtures";

test("collapse hides the sidebar and reclaims the width; reveal button docks it back", async ({
  page,
}) => {
  await page.goto("/");
  const app = page.locator(".app");
  await expect(page.locator(".sidebar")).toBeVisible();

  // Collapse via the brand button.
  await page.getByRole("button", { name: "Collapse sidebar" }).click();
  await expect(app).toHaveClass(/nav-collapsed/);
  // The floating reveal affordance appears; clicking it docks the nav back.
  const reveal = page.getByRole("button", { name: "Show sidebar" });
  await expect(reveal).toBeVisible();
  await reveal.click();
  await expect(app).not.toHaveClass(/nav-collapsed/);
});

test("⌘B toggles the sidebar collapse", async ({ page }) => {
  await page.goto("/");
  const app = page.locator(".app");
  // The boot splash's keydown handling must not eat the shortcut — let boot settle first.
  await expect(app).not.toHaveClass(/boot-splash/, { timeout: 15_000 });
  await page.keyboard.press("Meta+b");
  await expect(app).toHaveClass(/nav-collapsed/);
  await page.keyboard.press("Meta+b");
  await expect(app).not.toHaveClass(/nav-collapsed/);
});

test("RECENT header group/filter popover: switch grouping + see coworker filters", async ({
  page,
}) => {
  await page.goto("/");
  const header = page.getByTestId("recent-header");
  await expect(header).toContainText("Conversations");

  // The sliders control is the ONLY thing in this header besides the fold toggle (step 9 kept it:
  // it is the real group/filter menu, not decoration). It carries both a title and an
  // aria-label, so it is reachable by name and explicable on hover.
  const sliders = header.getByRole("button", { name: "Group and filter conversations" });
  await expect(sliders).toHaveAttribute("title", "Group and filter conversations");
  await sliders.click();
  const menu = page.getByTestId("group-filter-menu");
  await expect(menu).toContainText("Group by");
  await expect(menu).toContainText("Filter by coworker");

  // Switch to Chronological → the persona accordion collapses into a flat list (the "kdna work"
  // persona group header is no longer a row; sessions list directly).
  await menu.getByText("Chronological").click();
  await expect(menu.getByText("Chronological").locator("xpath=..")).toContainText("✓");

  // Filter-by-coworker checkboxes are present (none checked by default → all shown).
  await expect(menu).toContainText("None checked shows all.");

  // …and checking one actually narrows the list: the check lands on that row's own box, the
  // "clear" affordance appears (it only renders when a filter is set), and clearing drops it.
  // This is the third path of the control the owner asked to keep — group / filter / clear.
  const filterRow = menu.locator('[data-testid^="persona-filter-"]').first();
  await expect(filterRow).toBeVisible();
  const clear = menu.getByText("Clear", { exact: true });
  await expect(clear).toHaveCount(0);
  await filterRow.click();
  await expect(filterRow).toHaveAttribute("aria-checked", "true");
  await expect(clear).toBeVisible();
  await clear.click();
  await expect(filterRow).toHaveAttribute("aria-checked", "false");
  await expect(clear).toHaveCount(0);
});
