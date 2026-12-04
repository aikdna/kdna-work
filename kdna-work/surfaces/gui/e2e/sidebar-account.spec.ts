// The sidebar bottom is exactly ONE row — the account anchor (UX-DECISIONS §26).
// Contract under test: the account entry keeps identity/settings without a permanent account
// explanation or Inbox chip. The top notification menu is the single Inbox entrance.
import { expect } from "@playwright/test";
import { test, openWorkTool } from "./fixtures";

test("the bottom is one account row — the old rows are gone", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByTestId("account-row")).toBeVisible();
  await expect(page.getByRole("button", { name: /Settings & more/i })).toHaveCount(0);
  await expect(page.getByTestId("account-pending-note")).toHaveCount(0);
  await expect(page.getByTestId("inbox-chip")).toHaveCount(0);
  // Inbox appears only after opening the top notification menu.
  await expect(page.locator(".sidebar").getByRole("button", { name: "Inbox", exact: true })).toHaveCount(0);
});

test("pending items: the top notification menu opens Inbox and returns to the same conversation", async ({
  page,
}) => {
  await page.goto("/");
  const conversation = page.locator(".sidebar").getByText("Draft the launch note", { exact: true });
  await conversation.click();
  const composer = page.getByTestId("composer-wrap").getByRole("textbox");
  await composer.fill("Keep this unsent thought");
  await page.getByTestId("rail-top-notify").click();
  const inbox = page.getByTestId("notify-menu-inbox");
  await expect(inbox).toContainText(/\d/); // fixtures seed pending attention → menu count
  await inbox.click();
  await expect(page.getByTestId("account-menu")).toHaveCount(0);
  await expect(page.getByTestId("notify-menu")).toHaveCount(0);
  await expect(page.getByText("Approve: run_shell")).toBeVisible();
  await conversation.click();
  await expect(page.getByText("Approve: run_shell")).not.toBeVisible();
  await expect(composer).toHaveValue("Keep this unsent thought");
});

test("the account menu keeps Settings, and More tools lists Connectors and Automations", async ({
  page,
}) => {
  await page.goto("/");
  await page.getByTestId("account-row").click();
  const menu = page.getByTestId("account-menu");
  await expect(menu.getByRole("button", { name: "Inbox" })).toHaveCount(0);
  await expect(menu.getByRole("button", { name: /Settings/ })).toContainText("⌘");
  await page.locator(".fixed.inset-0.z-30").first().click();
  await page.getByTestId("nav-more-tools-summary").click();
  await expect(page.getByTestId("nav-connectors")).toBeVisible();
  await expect(page.getByTestId("nav-automations")).toBeVisible();
  await expect(page.getByTestId("nav-audit")).toBeVisible();
});

test("Activity in More tools opens the audit log, and Inbox Configure contains Unrouted", async ({
  page,
}) => {
  await page.goto("/");
  await openWorkTool(page, "nav-audit");
  await expect(page.getByRole("heading", { name: "Activity" })).toBeVisible();

  // §28: Messaging routing left the Connectors sub-nav entirely (Connectors · MCP only)…
  await openWorkTool(page, "nav-connectors");
  await expect(page.getByRole("button", { name: "MCP servers" })).toBeVisible();
  await expect(page.getByRole("button", { name: /Messaging routing/ })).toHaveCount(0);
  // The old fourth sub-nav tab is gone — exactly one page is named Activity now.
  await expect(page.getByRole("main").getByRole("button", { name: "Activity", exact: true })).toHaveCount(0);

  // …and Unrouted rides the Inbox's Configure tab.
  await page.getByTestId("rail-top-notify").click();
  await page.getByTestId("notify-menu-inbox").click();
  await page.getByTestId("inbox-tab-configure").click();
  await expect(page.getByTestId("unrouted-section")).toBeVisible();
});
