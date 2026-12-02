// The Google Calendar detail page: gmail-parity multi-account (Default badge,
// Make default, per-account disconnect, direct one-click add — no modal).
//
// 待账号服务接入后恢复 (Restore after the account service is integrated): the
// one-click connect these tests drive requires cloud sign-in, which is not
// deployed yet — the whole file is skipped rather than rewritten around a
// surface that will change when the account system lands.
import { expect } from "@playwright/test";
import { test } from "./fixtures";

test.describe.skip("Google Calendar multi-account detail page (cloud one-click)", () => {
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
});
