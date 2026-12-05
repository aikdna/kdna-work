// The local-mode account menu stays reachable, and optional account services
// do not gate the connector's manual setup.
import { expect } from "@playwright/test";
import { test, openWorkTool } from "./fixtures";

async function openConnectors(page) {
  await page.goto("/");
  await openWorkTool(page, "nav-connectors");
}

test("the account row identifies local mode and offers optional AIKDNA ID access", async ({
  page,
}) => {
  await page.goto("/");
  const row = page.getByTestId("account-row");
  await expect(row).toBeVisible();
  await expect(row).toContainText("Local mode");

  await row.click();
  await expect(page.getByTestId("account-menu")).toContainText("Local mode");
  await expect(page.getByTestId("account-menu").getByRole("button", { name: "Sign in with AIKDNA ID (optional)" })).toBeVisible();
  await expect(
    page.getByTestId("account-menu").getByRole("button", { name: "Sign out" }),
  ).toHaveCount(0);
});

test("signed-out one-click pane reports one-click is paused; manual connect stays available", async ({
  page,
}) => {
  await openConnectors(page);
  await page.getByRole("button", { name: "Connect HubSpot", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Connect HubSpot" });
  await expect(dialog.getByPlaceholder("pat-…")).toBeVisible();
  await dialog.getByTestId("modal-pane-one").click();
  await expect(dialog.getByTestId("inline-cloud-sign-in")).toContainText("Account features await the account service");
  await dialog.getByTestId("modal-pane-manual").click();
  await expect(dialog.getByRole("button", { name: "Connect", exact: true })).toBeVisible();
  await expect(dialog.getByPlaceholder("pat-…")).toBeVisible();
});
