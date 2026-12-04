// Model-layer roadmap item 3 (2026-07-22): the model picker stays actionable for the
// session's whole life (supersedes the 2026-07-04 lock that hid it after the first turn).
// A mid-session switch drops a persisted info marker into the transcript, and later
// messages ride the new model.
import { expect } from "@playwright/test";
import { test } from "./fixtures";
import {assertSubpageChrome} from "./subpage-contract";

for (const width of [1120, 620]) {
  test(`the model picker leads to data-use information at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 760 });
    await page.goto("/");
    await page.getByTestId("rail-new-task").click();
    const composer = page.getByTestId("composer-wrap");
    await composer.getByRole("button", { name: "Claude Opus 4.8" }).click();
    const menu = composer.getByRole("menu");
    await expect(menu).toHaveAttribute("role", "menu");
    await expect(composer.getByTestId("model-manage-providers")).toBeInViewport();
    if (process.env.UI_SHOTS_DIR) await page.screenshot({ path: `${process.env.UI_SHOTS_DIR}/model-menu-${width}.png` });
    await menu.getByRole("menuitem", { name: "GPT-5.5" }).click();
    const model = composer.getByRole("button", { name: "GPT-5.5" });
    await expect(model).toBeVisible();
    await model.click();
    await composer.getByTestId("model-manage-providers").click();
    const info = page.getByText(/task text, attachments and selected judgment content/);
    await expect(info).toContainText("use the selected model’s service");
    await expect(info).toBeInViewport();
    await assertSubpageChrome(page, `Model data use at ${width}px`, "required");
  });
}

test("mid-session model switch shows the marker and later turns use the new model", async ({
  page,
}) => {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("hello there");
  await box.press("Enter");
  await expect(page.getByText("Echo: hello there", { exact: false }).first()).toBeVisible();

  // The picker is still in the composer after the first turn (the old lock hid it).
  const picker = page.locator(".dd").filter({ hasText: "Claude Opus 4.8" });
  await expect(picker).toBeVisible();
  await picker.locator(".pill").click();
  await page.locator(".dd-item").filter({ hasText: "GPT-5.5" }).click();

  // The switch marker lands in the transcript…
  await expect(page.getByText(/Model switched to gpt-5.5/).first()).toBeVisible();

  // …and the next message carries the new model (the fixture echoes it back).
  await box.fill("after the switch");
  await box.press("Enter");
  await expect(
    page.getByText("Echo: after the switch [model=gpt-5.5]", { exact: false }).first(),
  ).toBeVisible();
});
