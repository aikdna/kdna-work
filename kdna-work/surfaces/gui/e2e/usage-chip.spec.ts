// A fake agent reports 10k total tokens per turn and a 9.8k prompt in a 200k context window.
import { expect } from "@playwright/test";
import { test } from "./fixtures";

const usageMeter = (page: import("@playwright/test").Page) => page.getByTestId("usage-chip");

test("usage appears after the first turn and opens its cumulative breakdown", async ({ page }) => {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();

  await expect(usageMeter(page)).toHaveCount(0);

  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("hello");
  await box.press("Enter");
  await expect(page.getByText("Echo: hello", { exact: false }).first()).toBeVisible({
    timeout: 10_000,
  });

  await expect(usageMeter(page)).toHaveAttribute("title", /Context 5%/);
  await usageMeter(page).click();

  // Popover: context fill (9.8k prompt-side of 200k = 5%) + per-model breakdown.
  const pop = page.getByTestId("usage-popover");
  await expect(pop).toBeVisible();
  await expect(pop).toContainText("Context window");
  await expect(pop).toContainText("9.8k of 200k · 5%");
  await expect(pop).toContainText("Session totals");
  await expect(pop).toContainText("Claude Opus 4.8");
  // Cache split present → the input rows read as components of Total input.
  await expect(pop).toContainText("Uncached input");
  await expect(pop).toContainText("Cache reads");
  await expect(pop).toContainText("Cache writes");
  // Total input = fresh 1k + cache_read 8k + cache_write 800 (cumulative billed input).
  await expect(pop).toContainText("Total input");
  await expect(pop).toContainText("9.8k");
  await expect(pop).toContainText("10k tokens");

  // Second turn accumulates (totals double), and the scrim click closes the popover.
  await page.mouse.click(10, 10);
  await expect(pop).toHaveCount(0);
  await box.fill("again");
  await box.press("Enter");
  await expect(page.getByText("Echo: again", { exact: false }).first()).toBeVisible({
    timeout: 10_000,
  });
  await usageMeter(page).click();
  await expect(pop).toContainText("20k tokens");
});

test("usage resets on a new session", async ({ page }) => {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("hello");
  await box.press("Enter");
  await expect(usageMeter(page)).toBeVisible({ timeout: 10_000 });

  // "New task" wipes the transcript — and the usage accumulation with it.
  await page.mouse.click(10, 10);
  await page.getByTestId("rail-new-task").click();
  await expect(usageMeter(page)).toHaveCount(0);
});

test("the detailed context bar is opt-in through General settings", async ({ page }) => {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("hello");
  await box.press("Enter");
  await usageMeter(page).click();
  // …and inside the breakdown there is no FILL, only the numbers (the bar is opt-in).
  await expect(page.getByTestId("usage-popover")).toContainText("9.8k of 200k · 5%");
  await expect(page.getByTestId("usage-popover").locator("div.bg-accent")).toHaveCount(0);
  await page.mouse.click(10, 10);

  // Turn the bar ON in Settings -> General.
  await page.getByTestId("account-row").click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByRole("button", {name:"General",exact:true}).click();
  await page.getByText("Advanced & developer options", {exact:true}).click();
  await expect(page.getByTestId("context-bar-toggle")).not.toBeChecked();
  const [req] = await Promise.all([
    page.waitForRequest(
      (r) => r.url().endsWith("/v1/settings/context-bar") && r.method() === "POST",
    ),
    page.getByTestId("context-bar-toggle").click(),
  ]);
  expect(req.postDataJSON()).toEqual({ context_bar: true });
  await expect(page.getByTestId("context-bar-toggle")).toBeChecked();

  // Reload so the app re-reads settings and applies the bar inside the breakdown.
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  await page.getByTestId("composer-wrap").getByRole("textbox").fill("hello");
  await page.getByTestId("composer-wrap").getByRole("textbox").press("Enter");
  const bar = usageMeter(page);
  await expect(bar).toHaveAttribute("title", /Context 5%/);
  await bar.click();
  await expect(page.getByTestId("usage-popover").locator("div.bg-accent")).toHaveCount(1);
});
