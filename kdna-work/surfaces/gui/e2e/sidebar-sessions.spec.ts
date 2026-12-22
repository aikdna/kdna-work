import type { Page } from "@playwright/test";
import { test, expect } from "./fixtures";

// The title lives on an inner span and is cleared while the row menu is open, so locate
// the row container by its visible text instead of getByTitle(...).getByTestId(...).
const rowFor = (page: Page, title: string) =>
  page.locator("div.group").filter({ has: page.getByText(title, { exact: true }) }).last();

// Sidebar session lifecycle (owner testing pass, 2026-07-03): the peek cap (sessions_peek=5 →
// "Show more (2)" with 7 sessions), reversible archive with the Archived disclosure, and the
// two-step delete (Delete arms → "Delete?" confirms). All row actions sit behind the per-row
// ⋮ kebab (FB-011), so each flow goes hover → kebab → menu item.

test("session list caps at the peek count with Show more", async ({ page }) => {
  await page.goto("/");
  // Boot resumes a cowork session, so the Coworker accordion body is expanded. The body holds
  // 8 sessions (7 weekly plans + the Slack-origin one, §31 rev) against sessions_peek=5.
  await expect(page.getByTitle("Weekly plan 1")).toBeVisible();
  await expect(page.getByTitle("Weekly plan 5")).toBeVisible();
  await expect(page.getByTitle("Weekly plan 6")).toHaveCount(0);

  await page.getByRole("button", { name: "Show more (3)" }).click();
  await expect(page.getByTitle("Weekly plan 6")).toBeVisible();
  await expect(page.getByTitle("Weekly plan 7")).toBeVisible();
});

test("archive via the row menu is reversible via the Archived disclosure", async ({ page }) => {
  await page.goto("/");
  const row = rowFor(page, "Weekly plan 2");
  await expect(row).toBeVisible();

  await row.hover();
  await row.getByTestId("row-menu").click();
  await page.getByTestId("row-menu-archive").click();

  // Gone from the main list; parked under the Archived disclosure.
  await expect(page.getByTitle("Weekly plan 2")).toHaveCount(0);
  await page.getByRole("button", { name: /Archived \(1\)/ }).click();
  const archivedRow = rowFor(page, "Weekly plan 2");
  await expect(archivedRow).toBeVisible();

  // Unarchive (same menu slot on an archived row) brings it straight back; the disclosure
  // disappears with its last item.
  await archivedRow.hover();
  await archivedRow.getByTestId("row-menu").click();
  await expect(page.getByTestId("row-menu-archive")).toHaveText("Unarchive");
  await page.getByTestId("row-menu-archive").click();
  await expect(page.getByRole("button", { name: /Archived/ })).toHaveCount(0);
  await expect(page.getByTitle("Weekly plan 2")).toBeVisible();
});

test("a mention-spawned conversation opens directly from the conversation list", async ({
  page,
}) => {
  // Flat chronological layout — the launch default (personas off).
  await page.route("**/v1/settings", (r) => r.fulfill({ json: { nav_layout: "flat" } }));
  await page.goto("/");
  await expect(page.getByTitle("Weekly plan 1")).toBeVisible();

  // No collapsed band; the session sits directly in Recent, exactly once (its fixture
  // timestamp sorts it past the peek cap, so expand first)…
  await expect(page.getByTestId("from-slack-toggle")).toHaveCount(0);
  await page.getByText(/Show \d+ more/).click();
  const row = page.getByTitle("#general — check the deploy?");
  await expect(row).toBeVisible();
  await expect(page.getByTitle("#general — check the deploy?")).toHaveCount(1);
  await row.click();
  await expect(page.getByTestId("app-root")).toHaveAttribute("data-session", "slack-thread-1");
});

test("pin via the row menu moves the session to the Pinned band and back", async ({ page }) => {
  await page.goto("/");
  const row = rowFor(page, "Weekly plan 4");
  await expect(row).toBeVisible();

  await row.hover();
  await row.getByTestId("row-menu").click();
  await expect(page.getByTestId("row-menu-pin")).toHaveText("Pin");
  await page.getByTestId("row-menu-pin").click();

  // Pinned rows live ONLY in the cross-persona Pinned band — no duplicate in the body.
  const pinnedBand = page.getByText("Pinned", { exact: true }).locator("..");
  await expect(pinnedBand.getByTitle("Weekly plan 4")).toBeVisible();
  await expect(page.getByTitle("Weekly plan 4")).toHaveCount(1);

  const pinnedRow = rowFor(page, "Weekly plan 4");
  await pinnedRow.hover();
  await pinnedRow.getByTestId("row-menu").click();
  await expect(page.getByTestId("row-menu-pin")).toHaveText("Unpin");
  await page.getByTestId("row-menu-pin").click();
  await expect(pinnedBand.getByTitle("Weekly plan 4")).toHaveCount(0);
  await expect(page.getByTitle("Weekly plan 4")).toHaveCount(1);
});

test("delete requires an explicit confirmation from the session menu", async ({ page }) => {
  await page.goto("/");
  const row = rowFor(page, "Weekly plan 3");
  await expect(row).toBeVisible();

  await row.hover();
  await row.getByTestId("row-menu").click();
  await page.getByTestId("row-menu-delete").click();
  // First click only opens the confirmation modal — the row remains until confirmed.
  const modal = page.getByTestId("session-delete-modal");
  await expect(modal).toBeVisible();
  await expect(page.getByTitle("Weekly plan 3")).toHaveCount(1);

  await page.getByTestId("session-delete-confirm").click();
  await expect(modal).toHaveCount(0);
  await expect(page.getByTitle("Weekly plan 3")).toHaveCount(0);
});
