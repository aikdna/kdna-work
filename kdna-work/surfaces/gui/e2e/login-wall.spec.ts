// kdna work login wall (overseas account gateway §2.2) — independent spec.
//
// The wall is gated by the env-seeded WALL_STATE in fixtures.ts: existing
// specs see it OFF (app enters normally); THIS spec flips it to enabled +
// signed-out to exercise the gate without disturbing the other 156 specs.
//
//   · signed out + wall active → only the login surface (no app chrome);
//   · signing in → the wall clears and the app enters;
//   · sign-out via the wall API → the gate returns;
//   · wall OFF (default) → the app enters untouched (regression guard).
import { expect } from "@playwright/test";
import { mockCompanionReady, test, WALL_STATE } from "./fixtures";

for (const accountsAvailable of [true, false]) {
  test(`welcome keeps local work available with accounts ${accountsAvailable ? "available" : "unavailable"}`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width: 1300, height: 809 });
    await page.emulateMedia({ colorScheme: "dark", reducedMotion: "reduce" });
    await page.addInitScript(() => {
      localStorage.setItem("openwork-theme", "dark");
      localStorage.setItem("kdna-work-language", "zh");
    });
    await page.route("**/v1/wall/status", route => route.fulfill({
      json: {
        ...WALL_STATE,
        enabled: false,
        wall_required: false,
        auth_available: true,
        cloud_signin_enabled: accountsAvailable,
        local_mode: true,
        signed_in: false,
        email: "",
        user_id: "",
      },
    }));
    await mockCompanionReady(page);
    await page.goto("/");
    const wall = page.getByTestId("login-wall");
    const local = wall.getByTestId("auth-entry-skip-local");
    const signup = wall.getByTestId("auth-entry-signup");
    const login = wall.getByTestId("auth-entry-login");
    await expect(wall.getByTestId("welcome-account-note")).toContainText("下载软件更新也无需登录");

    if (accountsAvailable) {
      await expect(wall.locator(".work-welcome-actions > button")).toHaveText(["暂不登录，直接本地使用", "免费注册", "登录"]);
      await expect(signup).toHaveClass("is-primary");
      await expect(login).toBeEnabled();
      await expect(wall.getByTestId("welcome-registration-note")).toContainText("可选接收产品更新邮件");
      await expect(wall.getByTestId("welcome-connect-phone")).toBeVisible();
      await page.screenshot({ path: testInfo.outputPath("welcome-account-enabled.png") });
      await signup.click();
      const dialog = wall.getByRole("dialog", { name: "免费注册" });
      await expect(dialog.getByText("AIKDNA ID", { exact: true })).toBeVisible();
      await expect(dialog.getByRole("checkbox", { name: /接收产品更新邮件/ })).not.toBeChecked();
      await page.screenshot({ path: testInfo.outputPath("welcome-signup-unchecked.png") });
    } else {
      await expect(wall.locator(".work-welcome-actions > button")).toHaveText(["暂不登录，直接本地使用"]);
      await expect(local).toHaveClass("is-primary");
      await expect(signup).toHaveCount(0);
      await expect(login).toHaveCount(0);
      await expect(wall.getByTestId("welcome-registration-note")).toHaveCount(0);
      await expect(wall.getByTestId("welcome-connect-phone")).toHaveCount(0);
      await page.screenshot({ path: testInfo.outputPath("welcome-local-only.png") });
      await local.click();
      await expect(wall).toHaveCount(0);
    }
  });
}

test("Connect phone uses regular login, waits for verification, and can unpair without signing out", async ({ page }, testInfo) => {
  await page.addInitScript(() => localStorage.setItem("kdna-work-language", "zh"));
  await mockCompanionReady(page);
  const status = {
    ...WALL_STATE,
    enabled: false, wall_required: false, auth_available: true, cloud_signin_enabled: true,
    local_mode: true, signed_in: false, email: "", user_id: "", email_masked: "",
  };
  await page.route("**/v1/wall/status", route => route.fulfill({ json: status }));
  await page.route("**/v1/wall/password-login", async route => {
    Object.assign(status, {
      local_mode: false, signed_in: true, user_id: "usr_phone_e2e", email_masked: "p***@example.com",
    });
    await route.fulfill({ json: { ok: true, status: { ...status, identity_state: "ACTIVATED_LOCAL", offline_permanent: true } } });
  });
  let paired = true;
  await page.route("**/v1/devices", route => route.fulfill({
    json: {
      ok: true, pending_pairings: [], requires_verified_account: true,
      devices: [{ device_id: "phone-e2e", display_name: "测试手机", platform: "ios",
        account_id: status.user_id, state: paired ? "active" : "revoked" }],
    },
  }));
  await page.route("**/v1/devices/phone-e2e/revoke", route => {
    expect(route.request().method()).toBe("POST");
    paired = false;
    return route.fulfill({ json: { ok: true } });
  });
  let relayRequests = 0;
  let localRequests = 0;
  await page.route("**/v1/devices/relay-pairing-code", route => {
    relayRequests += 1;
    return route.fulfill({ json: { ok: false, code: "unwired" } });
  });
  await page.route("**/v1/devices/pairing-code", route => {
    localRequests += 1;
    return route.fulfill({ json: { ok: false } });
  });

  await page.goto("/");
  const connect = page.getByTestId("welcome-connect-phone");
  await connect.getByText("连接手机", { exact: true }).click();
  await expect(connect.getByText(/扫码登录暂不可用/)).toBeVisible();
  await expect(page.getByTestId("mobile-pairing-qr")).toHaveCount(0);
  await page.screenshot({ path: testInfo.outputPath("phone-connection-entry.png") });
  await connect.getByRole("button", { name: "使用同一个账号登录 Work" }).click();
  const dialog = page.getByRole("dialog", { name: "登录" });
  await dialog.getByTestId("auth-login-identifier").fill("phone@example.com");
  await dialog.getByTestId("auth-login-password").fill("SyntheticPassword123");
  await dialog.getByTestId("wall-signin").click();

  const settings = page.getByTestId("settings-connect-phone");
  await expect(settings.getByRole("heading", { name: "连接手机" })).toBeVisible();
  await expect(settings.getByTestId("mobile-pairing-account")).toContainText("p***@example.com");
  await settings.getByRole("button", { name: "使用同一账号配对" }).click();
  await expect(settings.getByTestId("mobile-pairing-action-error")).toContainText("暂时无法提供手机配对二维码");
  await expect(settings.getByTestId("mobile-pairing-qr")).toHaveCount(0);
  await expect(settings.getByTestId("mobile-pairing-code")).toHaveCount(0);
  await expect(settings.getByTestId("desktop-identity-fingerprint")).toHaveCount(0);
  await expect(settings.getByRole("textbox")).toHaveCount(0);
  expect(relayRequests).toBe(1);
  expect(localRequests).toBe(0);
  await page.screenshot({ path: testInfo.outputPath("phone-pairing-unavailable.png") });

  await settings.getByRole("button", { name: "解除配对", exact: true }).click();
  await expect(settings.getByText(/Work 会保持登录，你可以继续使用本地文件和资产/)).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("phone-unpair-confirm.png") });
  await settings.getByRole("button", { name: "确认解除配对" }).click();
  await expect(settings.getByText("已解除配对", { exact: true })).toBeVisible();
  await expect(settings.getByTestId("mobile-pairing-account")).toContainText("p***@example.com");
  await expect(page.getByTestId("login-wall")).toHaveCount(0);
});

test("wall active + signed out → the login surface is the only door", async ({ page }) => {
  Object.assign(WALL_STATE, {
    enabled: true,
    signed_in: false,
    email: "",
    user_id: "",
    access_expired: false,
  });
  await page.goto("/");
  const wall = page.getByTestId("login-wall");
  await expect(wall).toBeVisible();
  await expect(wall.getByTestId("wall-signin")).toHaveCount(0);
  await expect(wall.getByTestId("auth-entry-login")).toBeVisible();
  await wall.getByTestId("auth-entry-signup").click();
  const dialog = wall.getByRole("dialog");
  await expect(dialog.getByTestId("auth-email")).toBeFocused();
  await expect(dialog.getByTestId("auth-otp-code")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(wall.getByTestId("auth-entry-signup")).toBeFocused();
  // No app chrome leaks through: the composer/sidebar are not reachable.
  await expect(page.getByTestId("composer-wrap").getByRole("textbox")).toHaveCount(0);
});

test("signing in clears the wall and enters the app", async ({ page }) => {
  Object.assign(WALL_STATE, {
    enabled: true,
    signed_in: false,
    email: "",
    user_id: "",
    access_expired: false,
  });
  await page.goto("/");
  await expect(page.getByTestId("login-wall")).toBeVisible();

  await page.route("**/v1/wall/password-login", async route => {
    expect(route.request().method()).toBe("POST");
    Object.assign(WALL_STATE, { signed_in: true, email: "rohit@example.com", user_id: "usr_e2e" });
    await route.fulfill({ json: { ok: true, status: { ...WALL_STATE, identity_state: "ACTIVATED_LOCAL", offline_permanent: true } } });
  });
  await page.getByTestId("auth-entry-login").click();
  const dialog = page.getByRole("dialog");
  await dialog.getByTestId("auth-login-identifier").fill("rohit@example.com");
  await dialog.getByTestId("auth-login-password").fill("SyntheticPassword123");
  await dialog.getByTestId("wall-signin").click();
  await expect(page.getByTestId("login-wall")).toHaveCount(0, { timeout: 10_000 });
  await expect(page.getByTestId("account-row")).toBeVisible();
  // The sidebar account row reflects the WALL session (the aiKDNA account is THE
  // account) — not the legacy cloud facade: email local-part, capitalized.
  await expect(page.getByTestId("account-row")).toContainText("Rohit");
});

test("the welcome and registration dialog fit a narrow window", async ({ page }, testInfo) => {
  Object.assign(WALL_STATE, { enabled: true, signed_in: false, email: "", user_id: "" });
  await page.setViewportSize({ width: 390, height: 700 });
  await page.emulateMedia({ colorScheme: "light", reducedMotion: "reduce" });
  await page.addInitScript(() => localStorage.setItem("openwork-theme", "light"));
  await page.goto("/");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  const wall = page.getByTestId("login-wall");
  await expect(wall.getByRole("heading", { level: 1 })).toBeVisible();
  await expect(wall.locator(".work-welcome-art")).toBeHidden();
  await page.screenshot({ path: testInfo.outputPath("welcome-narrow.png") });
  await wall.getByTestId("auth-entry-signup").click();
  const dialog = wall.getByRole("dialog");
  await expect(dialog.getByTestId("auth-email")).toBeFocused();
  const box = await dialog.boundingBox();
  expect(box?.width).toBeLessThan(390);
  expect(box?.height).toBeLessThan(700);
  await page.screenshot({ path: testInfo.outputPath("signup-narrow.png") });
});

test("signing out from the sidebar re-arms the wall (no reload)", async ({ page }) => {
  Object.assign(WALL_STATE, { enabled: true, signed_in: true, email: "rohit@example.com", user_id: "usr_e2e" });
  await page.goto("/");
  await expect(page.getByTestId("account-row")).toBeVisible();

  // Open the account menu and sign out: the fixture flips signed_in=false, the
  // announced wall change re-gates the app without any reload.
  await page.getByTestId("account-row").click();
  await page.getByTestId("account-menu").getByText(/退出登录|Sign out/).click();
  await expect(page.getByTestId("login-wall")).toBeVisible({ timeout: 10_000 });
});

test("signing out returns to the wall", async ({ page }) => {
  Object.assign(WALL_STATE, { enabled: true, signed_in: true });
  await page.goto("/");
  await expect(page.getByTestId("account-row")).toBeVisible();

  // Sign out through the wall API: the fixture flips WALL_STATE.signed_in=false.
  // A subsequent reload re-checks the gate and shows the wall again.
  Object.assign(WALL_STATE, { signed_in: false, email: "", user_id: "" });
  await page.reload();
  await expect(page.getByTestId("login-wall")).toBeVisible({ timeout: 10_000 });
});

test("wall OFF (default) → the app enters untouched (regression guard)", async ({ page }) => {
  // WALL_STATE defaults to enabled:false + signed_in:true; nothing to flip.
  await page.goto("/");
  await expect(page.getByTestId("login-wall")).toHaveCount(0);
  await expect(page.getByTestId("account-row")).toBeVisible();
});
