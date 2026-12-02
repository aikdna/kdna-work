// Guards the per-session space model (§ roots, 2026-08-08): the app owns a DEFAULT SPACE
// (~/.kdnawork) shown until folders are specified. Folders are peers — no primary/secondary,
// listed in add order, each with its own RO/RW toggle and remove; "Allow writes" is checked
// by default and can be unchecked. Removing the last folder returns to the default space.
import { openRailView, test, expect } from "./fixtures";

test("default space is the base; folders are peers with RW default and per-folder toggles", async ({ page }) => {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  // D6 rev: 空间 is no longer standing rail furniture — the space scope lives in the 文件 view,
  // and the panel starts closed.
  await openRailView(page, "files");

  // Base mode: the file view's scope shows the default space row with its hint — no folders
  // listed.
  const dirs = page.getByTestId("space-section");
  await expect(dirs.getByText("Space", { exact: true })).toBeVisible();
  await expect(dirs.getByTestId("space-base").getByText("Default space")).toBeVisible();
  await expect(dirs.getByTestId("space-base-hint")).toBeVisible();
  await expect(dirs.getByTestId("space-summary")).toHaveText("Default space");

  // Add the first folder — "Allow writes" is CHECKED by default → read-write.
  await dirs.getByRole("button", { name: "Specify a workspace folder" }).click();
  await dirs.getByRole("button", { name: "Choose location" }).click();
  await expect(dirs.getByPlaceholder(/Choose or paste a folder path/)).toHaveValue("/tmp/picked-folder");
  const allowWrites = dirs.locator(".addfolder-write input[type=checkbox]");
  await expect(allowWrites).toBeChecked();
  await dirs.getByPlaceholder(/Choose or paste a folder path/).fill("/tmp/first");
  await dirs.getByRole("button", { name: "Add", exact: true }).click();

  const firstRow = dirs.locator(".root-row").filter({ hasText: "/tmp/first" });
  await expect(firstRow.getByRole("button", { name: "Read-write" })).toBeVisible();
  // The working folder (workspace) is always read-write — its toggle is disabled with an
  // explanatory tooltip; extras carry the live RO/RW gate.
  await expect(firstRow.getByRole("button", { name: "Read-write" })).toBeDisabled();
  await expect(firstRow.getByRole("button", { name: "Read-write" })).toHaveAttribute(
    "title",
    "The working folder is always read-write",
  );

  // Second folder: uncheck "Allow writes" → read-only; toggling flips it to read-write.
  await dirs.getByRole("button", { name: "Give access to a folder" }).click();
  await dirs.getByPlaceholder(/Choose or paste a folder path/).fill("/tmp/second");
  await dirs.locator(".addfolder-write input[type=checkbox]").uncheck();
  await dirs.getByRole("button", { name: "Add", exact: true }).click();

  const secondRow = dirs.locator(".root-row").filter({ hasText: "/tmp/second" });
  await expect(secondRow.getByRole("button", { name: "Read-only" })).toBeVisible();
  await secondRow.getByRole("button", { name: "Read-only" }).click();
  await expect(secondRow.getByRole("button", { name: "Read-write" })).toBeVisible();

  // Remove the second folder → gone; the first stays.
  await secondRow.getByTitle("Remove").click();
  await expect(dirs.locator(".root-row").filter({ hasText: "/tmp/second" })).toHaveCount(0);
  await expect(dirs.locator(".root-row").filter({ hasText: "/tmp/first" })).toHaveCount(1);

  // Remove the last folder → back to the default space row.
  await firstRow.getByTitle("Remove").click();
  await expect(dirs.getByTestId("space-base").getByText("Default space")).toBeVisible();
  await expect(dirs.locator(".root-row")).toHaveCount(1); // just the default space row
});
