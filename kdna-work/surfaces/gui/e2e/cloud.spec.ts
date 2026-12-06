import { expect, test, openWorkTool } from "./fixtures";
import type { Page } from "@playwright/test";

async function openSettings(page: Page) {
  await page.getByTestId("account-row").click();
  await page.getByTestId("account-menu").getByRole("button", { name: "Settings", exact: true }).click();
  await expect(page.getByRole("heading", { name: "General", exact: true }).first()).toBeVisible();
}

async function seedOptionalIdentity(page: Page) {
  let signedIn = true;
  await page.route(/\/v1\/wall\/(status|logout)$/, async (route) => {
    const logout = route.request().url().endsWith("/logout");
    if (logout) signedIn = false;
    await route.fulfill({
      json: logout ? { ok: true, signed_in: false } : {
        enabled: false,
        auth_available: true,
        signed_in: signedIn,
        email: signedIn ? "rohit@example.com" : "",
        user_id: signedIn ? "usr_e2e" : "",
      },
    });
  });
}

test("local mode offers manual connector setup without an account", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByTestId("account-row")).toContainText("Local mode");
  await openWorkTool(page, "nav-connectors");
  await page.getByRole("button", { name: "Connect Gmail", exact: true }).click();
  const modal = page.getByRole("dialog", { name: "Connect Gmail" });
  await expect(modal.locator("input[type=password]")).toBeVisible();
  await expect(modal.getByTestId("managed-connect")).toHaveCount(0);
});

test("optional AIKDNA ID sign-out returns to local mode", async ({ page }) => {
  await seedOptionalIdentity(page);
  await page.goto("/");
  const row = page.getByTestId("account-row");
  await expect(row).toContainText("Rohit");
  await row.click();
  const menu = page.getByTestId("account-menu");
  await expect(menu).toContainText("rohit@example.com");
  await menu.getByRole("button", { name: "Sign out" }).click();
  await expect(row).toContainText("Local mode");
  await expect(page.getByTestId("login-wall")).toHaveCount(0);
});

test("Settings offers local controls without retired telemetry controls", async ({ page }) => {
  await seedOptionalIdentity(page);
  await page.goto("/");
  await expect(page.getByTestId("account-row")).toContainText("Rohit");
  await openSettings(page);
  await expect(page.getByTestId("telemetry-toggle")).toHaveCount(0);
  await expect(page.getByText("Privacy", { exact: true })).toHaveCount(0);
});
