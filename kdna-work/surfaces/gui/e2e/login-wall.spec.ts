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
import { test } from "./fixtures";
import { WALL_STATE } from "./fixtures";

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
