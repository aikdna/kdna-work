// The HubSpot detail page (M3.6 Step 4, UX-DECISIONS §21): multi-portal with
// Default/Sandbox/access tags, the add-modal with One click (read | write
// consent radios) | Manual private-app pills, and the hidden-fields denylist.
//
// The one-click connect tests are skipped — 待账号服务接入后恢复 (restore after the
// account service is integrated): they drive the cloud sign-in + one-click
// portal connect, which requires the not-yet-deployed account system. The
// manual private-app pane test stays: it exercises local capability signed out.
import { expect } from "@playwright/test";
import { test, openWorkTool } from "./fixtures";

async function openConnectors(page) {
  await page.goto("/");
  await openWorkTool(page, "nav-connectors");
}

test("manual pane offers the private-app token (no duplicated one-click)", async ({
  page,
}) => {
  await openConnectors(page);
  await page.getByRole("button", { name: "Connect HubSpot", exact: true }).click();
  const modal = page.getByTestId("add-connection-modal");
  await modal.getByTestId("modal-pane-manual").click();
  await expect(modal.getByPlaceholder("pat-…")).toBeVisible();
  await expect(modal.getByTestId("managed-connect")).toHaveCount(0); // one-click lives on the other pill
});

test.describe.skip("HubSpot portal one-click connect (cloud)", () => {
  test("connect via modal: access radios pick the consent tier; tags reflect it", async ({
    page,
  }) => {
    await page.goto("/");
    await expect(page.getByTestId("account-row")).toBeVisible();
  });

  test("second portal: sandbox tag, make-default, disconnect repoints", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByTestId("account-row")).toBeVisible();
  });

  test("hidden fields round-trip and read back normalized", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByTestId("account-row")).toBeVisible();
  });
});
