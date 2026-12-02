// Regression guard (shipped once, 2026-07-09; reshaped by §26): the account surface must be
// reachable by a FRESH user. The sidebar account row is the permanent account home — always
// visible, never below any fold — and every signed-out one-click pane honestly reports that
// one-click is paused until the account system ships (Manual setup stays available).
import { expect } from "@playwright/test";
import { test } from "./fixtures";

async function openConnectors(page) {
  await page.goto("/");
  await page.getByTestId("account-row").click();
  await page.getByTestId("account-menu").getByRole("button", { name: "Connectors", exact: true }).click();
}

test("the account row is always visible and reports the pending account state from its menu", async ({
  page,
}) => {
  await page.goto("/");
  const row = page.getByTestId("account-row");
  await expect(row).toBeVisible();
  await expect(row).toContainText("Not signed in");

  await row.click();
  // The menu leads with the signed-out state (wall era — the retired cloud
  // pending-copy became "Not signed in", fa03c79); there is no sign-in button yet.
  await expect(page.getByTestId("account-menu")).toContainText(/Not signed in/);
  await expect(page.getByTestId("account-menu").getByTestId("account-sign-in")).toHaveCount(0);
  await expect(
    page.getByTestId("account-menu").getByRole("button", { name: "Sign out" }),
  ).toHaveCount(0);
});

test("signed-out one-click pane reports one-click is paused; manual connect stays available", async ({
  page,
}) => {
  await openConnectors(page);
  // Fresh user path: Available → Connect → the pane must explain the paused one-click honestly.
  await page
    .getByTestId("connector-gmail")
    .getByRole("button", { name: "Connect", exact: true })
    .click();
  await expect(page.getByTestId("inline-cloud-sign-in")).toBeVisible();
  await expect(page.getByTestId("inline-cloud-sign-in")).toContainText(/KDNA account is coming/);
  await expect(page.getByRole("button", { name: /one click/i })).toHaveCount(0);
  // Manual path remains fully available alongside (gmail is single-mode: fields always render).
  const modal = page.getByTestId("add-connection-modal");
  await expect(modal.getByRole("button", { name: /^Connect$/ })).toBeVisible();
  await expect(modal.locator("input[type=password]")).toBeVisible();
});
