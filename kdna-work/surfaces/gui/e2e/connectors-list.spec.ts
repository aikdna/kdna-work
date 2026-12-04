// The Connectors LIST (UX-DECISIONS §21): connected connectors first in their own
// section with a health chip, rows navigate to the connector's detail subpage
// (breadcrumb back), available connectors get a Connect pill → add-connection modal
// with One click | Manual pills for multi-mode connectors.
import { expect } from "@playwright/test";
import { test, openWorkTool } from "./fixtures";

async function openConnectors(page) {
  await page.goto("/");
  await openWorkTool(page, "nav-connectors");
}

test("connected connectors come first with status + health chip", async ({ page }) => {
  await openConnectors(page);

  const slack = page.getByTestId("connector-slack");
  await expect(slack).toContainText("2 workspaces · relay");
  // signed out + relay mode → the honest chip is the actionable one
  await expect(slack).toContainText("Sign-in needed");
  // available section renders the not-connected connectors with a Connect pill
  await expect(
    page.getByRole("button", { name: "Connect Telegram", exact: true }),
  ).toBeVisible();
});

test("row navigates to the detail subpage; breadcrumb returns", async ({ page }) => {
  await openConnectors(page);
  await page.getByTestId("connector-slack").click();
  await expect(page.getByTestId("slack-workspaces")).toBeVisible();
  await page.getByTestId("connectors-breadcrumb").click();
  await expect(page.getByTestId("connector-slack")).toContainText("2 workspaces · relay");
});

test("the built-in Browser detail does not offer disconnect", async ({
  page,
}) => {
  await openConnectors(page);
  // Browser is keyless-connected → generic page, no Disconnect for auth=none
  await page.getByTestId("connector-browser").click();
  await expect(page.getByRole("heading", { name: "Browser", level: 2 })).toBeVisible();
  await expect(page.getByRole("button", { name: "Disconnect" })).toHaveCount(0);
  await page.getByTestId("connectors-breadcrumb").click();
});

test("the Telegram connect button opens its manual setup dialog", async ({
  page,
}) => {
  await openConnectors(page);
  await page.getByRole("button", { name: "Connect Telegram", exact: true }).click();
  const modal = page.getByTestId("add-connection-modal");
  await expect(modal).toBeVisible();
  await expect(modal.locator("input")).not.toHaveCount(0); // manual fields rendered
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("add-connection-modal")).toHaveCount(0);
});

test("filter narrows both sections", async ({ page }) => {
  await openConnectors(page);
  await page.getByPlaceholder("Search").fill("tele");
  await expect(page.getByTestId("connector-telegram")).toBeVisible();
  await expect(page.getByTestId("connector-slack")).toHaveCount(0);
});
