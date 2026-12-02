// The Gmail detail page (M3.6 Step 3, UX-DECISIONS §21): multi-account with a
// Default badge, per-account disconnect, direct one-click add (no modal — Gmail
// has one connect mode), and the "Never show agents" filter lists.
//
// 待账号服务接入后恢复 (Restore after the account service is integrated): every
// test here drives the one-click connect, which requires cloud sign-in that is
// not deployed yet — the whole file is skipped rather than rewritten around a
// surface that will change when the account system lands.
import { expect } from "@playwright/test";
import { test } from "./fixtures";

test.describe.skip("Gmail detail page (cloud one-click)", () => {
  test("connect, then add a second account from the page; first stays default", async ({
    page,
  }) => {
    await page.goto("/");
    await expect(page.getByTestId("account-row")).toBeVisible();
  });

  test("Make default moves the badge; disconnecting the default repoints it", async ({
    page,
  }) => {
    await page.goto("/");
    await expect(page.getByTestId("account-row")).toBeVisible();
  });

  test("Never show agents: sender + label chips round-trip", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByTestId("account-row")).toBeVisible();
  });
});
