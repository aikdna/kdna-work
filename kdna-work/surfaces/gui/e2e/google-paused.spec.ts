// Google one-click paused pending CASA verification (owner ask 2026-07-22): the managed
// button parks with a "Coming soon" badge — pre-connect modal AND the connected page's
// add-account — while the manual token path stays fully live. The shared fixture keeps
// gmail unpaused (the cloud-machinery specs use it as their one-click subject), so this
// spec overrides the connectors payload per test, like automations-quickstart does.
import { expect } from "@playwright/test";
import { test, openWorkTool } from "./fixtures";

const GMAIL_BASE = {
  name: "gmail",
  title: "Gmail",
  icon: "✉",
  blurb: "Search, summarize, draft, and send email.",
  about: "Search, summarize, and send over your Gmail.",
  access: ["Reads and searches your mail."],
  auth: "oauth",
  two_way: false,
  channels: false,
  available: true,
  brand_color: "#ea4335",
  logo: "gmail",
  fields: [
    { key: "access_token", label: "OAuth access token", secret: true, required: true, help: "", placeholder: "" },
  ],
  instructions: [],
  account: null,
  allowed_users: [],
  tools: [],
  managed: true,
  managed_paused: true,
  managed_profile: false,
};

async function serveGmail(page, extra: Record<string, unknown>) {
  await page.route("**/v1/connectors", (route) =>
    route.fulfill({ json: { connectors: [{ ...GMAIL_BASE, connected: false, enabled: false, ...extra }] } }),
  );
}

async function openConnectors(page) {
  await page.goto("/");
  await openWorkTool(page, "nav-connectors");
}

test("local mode offers Gmail's manual path while managed connect is unavailable", async ({
  page,
}) => {
  await serveGmail(page, {});
  await openConnectors(page);
  await page.getByRole("button", { name: "Connect Gmail", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Connect Gmail" });
  await expect(dialog.getByTestId("managed-connect")).toHaveCount(0);
  await expect(dialog.getByText("OAuth access token")).toBeVisible();
});

test("local mode keeps connected Gmail accounts manageable", async ({ page }) => {
  await serveGmail(page, {
    connected: true,
    enabled: true,
    account: "alice@example.com",
    accounts: [
      { email: "alice@example.com", default: true, managed: true, scopes: "gmail", needs_reauth: false },
    ],
    filters: { senders: [], labels: [] },
  });
  await openConnectors(page);
  await page.getByTestId("connector-gmail").click();
  await expect(page.getByTestId("gmail-detail")).toBeVisible();

  await expect(page.getByTestId("add-account-btn")).toHaveCount(0);
  await expect(page.getByTestId("gmail-account-alice@example.com")).toContainText("Default");
});
