import { expect, openRailView, test } from "./fixtures";
import type { Page } from "@playwright/test";

async function openGmailPane(page: Page) {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  await openRailView(page, "review");
  await page.getByTestId("access-toggle").click();
  await page.getByTestId("access-add-source").click();
  await page.getByTestId("access-add-gmail").click();
}

test("session source setup opens Gmail manually without checking legacy cloud status", async ({ page }) => {
  let cloudRequests = 0;
  await page.route("**/v1/cloud/status", async (route) => {
    cloudRequests++;
    await route.fulfill({ status: 503 });
  });

  await openGmailPane(page);
  const access = page.getByTestId("access-section");
  await expect(access.getByTestId("conn-field-gmail-access_token")).toBeVisible();
  await expect(access.getByTestId("cloud-status-pending")).toHaveCount(0);
  await expect(access.getByTestId("inline-cloud-sign-in")).toHaveCount(0);
  expect(cloudRequests).toBe(0);
});

test("leaving Gmail setup returns to the current session's source list", async ({ page }) => {
  await openGmailPane(page);
  const access = page.getByTestId("access-section");
  await access.getByRole("button", { name: "Back to sources" }).click();
  await expect(access.getByTestId("access-add-source")).toBeVisible();
  await expect(access.getByTestId("conn-field-gmail-access_token")).toHaveCount(0);
  await expect(page.getByTestId("composer-wrap")).toBeVisible();
});
