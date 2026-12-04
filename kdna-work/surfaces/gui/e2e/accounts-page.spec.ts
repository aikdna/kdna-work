// Notion exercises local multi-account setup, default selection, and disconnect.
import { expect } from "@playwright/test";
import { test, openWorkTool } from "./fixtures";

async function openConnectors(page) {
  await page.goto("/");
  await openWorkTool(page, "nav-connectors");
}

async function connectFirstWorkspace(page) {
  await openConnectors(page);
  await page.getByRole("button", { name: "Connect Notion", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Connect Notion" });
  await dialog.getByPlaceholder("ntn_…").fill("fixture-only-first-notion-secret");
  await dialog.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByTestId("connector-notion")).toContainText("Rohit's Workspace", {
    timeout: 10_000,
  });
}

async function addSecondWorkspace(page) {
  await page.getByTestId("add-account-btn").click();
  const form = page.getByTestId("accounts-manual-add");
  await form.getByPlaceholder("ntn_…").fill("fixture-only-second-notion-secret");
  await form.getByRole("button", { name: "Connect", exact: true }).click();
}

test("connect and add a second local workspace, keeping the first as default", async ({
  page,
}) => {
  await connectFirstWorkspace(page);
  await page.getByTestId("connector-notion").click();
  await expect(page.getByTestId("accounts-detail")).toBeVisible();

  await addSecondWorkspace(page);
  const first = page.getByTestId("account-ws-1");
  const second = page.getByTestId("account-ws-2");
  await expect(second).toBeVisible({ timeout: 10_000 });
  await expect(first).toContainText("Rohit's Workspace");
  await expect(first).toContainText("Default");
  await expect(second).not.toContainText("Default");
  // list row summarizes the multi-account state
  await page.getByTestId("connectors-breadcrumb").click();
  await expect(page.getByTestId("connector-notion")).toContainText("2 accounts");
});

test("Make default moves the badge; disconnecting the default repoints it", async ({
  page,
}) => {
  await connectFirstWorkspace(page);
  await page.getByTestId("connector-notion").click();
  await addSecondWorkspace(page);
  await expect(page.getByTestId("account-ws-2")).toBeVisible({ timeout: 10_000 });

  await page.getByTestId("account-make-default-ws-2").click();
  await expect(page.getByTestId("account-ws-2")).toContainText("Default");
  await expect(page.getByTestId("account-ws-1")).not.toContainText("Default");

  await page.getByTestId("account-disconnect-ws-2").click();
  await expect(page.getByTestId("account-ws-2")).toHaveCount(0);
  await expect(page.getByTestId("account-ws-1")).toContainText("Default");
});

test("the manual pane opens first and the one-click pane explains availability", async ({
  page,
}) => {
  await openConnectors(page);
  await page.getByRole("button", { name: "Connect Notion", exact: true }).click();
  await expect(page.getByPlaceholder("ntn_…")).toBeVisible();
  await page.getByTestId("modal-pane-one").click();
  await expect(page.getByTestId("inline-cloud-sign-in")).toContainText("Account features await the account service");
  await expect(page.getByTestId("modal-generic-one-click")).toHaveCount(0);
  await page.getByTestId("modal-pane-manual").click();
  await expect(page.getByPlaceholder("ntn_…")).toBeVisible();
});
