// FB-013: a signed-in user opened the rail's connect pane and was told to sign in —
// the rail's single cloud-status fetch rendered PENDING (and any failure) as signed-out,
// with nothing that could ever flip it back. Contract now: unknown status shows a neutral
// "checking" line, never the sign-in ask; the pane polls while open; and completing
// sign-in from the inline prompt flips the pane itself (no other section's poll needed).
import { expect } from "@playwright/test";
import { openRailView, test } from "./fixtures";

const openGmailPane = async (page: import("@playwright/test").Page) => {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  // D6 rev (2026-09-16): the panel starts closed and the Access section (with its cloud-status
  // pane) lives in the 审查 view.
  await openRailView(page, "review");
  await page.getByTestId("access-toggle").click();
  await page.getByTestId("access-add-source").click();
  await page.getByTestId("access-add-gmail").click();
};

test("pending status shows 'checking', never the sign-in ask; resolves to one-click", async ({
  page,
}) => {
  // Hold every /v1/cloud/status response (test routes outrank the fixture's) — the user
  // IS signed in, the app just doesn't know yet.
  let release!: () => void;
  const gate = new Promise<void>((r) => (release = r));
  await page.route("**/v1/cloud/status", async (route) => {
    await gate;
    await route.fulfill({
      json: { signed_in: true, account: "her@example.com", user_id: "u1", telemetry_enabled: true },
    });
  });

  await openGmailPane(page);
  await expect(page.getByTestId("cloud-status-pending")).toBeVisible();
  await expect(page.getByTestId("inline-cloud-sign-in")).toHaveCount(0);

  release();
  await expect(page.getByRole("button", { name: "Connect Gmail with one click" })).toBeVisible();
  await expect(page.getByTestId("cloud-status-pending")).toHaveCount(0);
});

test("signed-out rail prompt shows the pending one-click state, not a sign-in button", async ({
  page,
}) => {
  // Fixture default: signed out — the resolved signed-out state honestly reports the
  // pending one-click (the account system isn't deployed, so there's no sign-in CTA).
  await openGmailPane(page);
  await expect(page.getByTestId("inline-cloud-sign-in")).toBeVisible();
  await expect(page.getByTestId("cloud-status-pending")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /one click/i })).toHaveCount(0);
});
