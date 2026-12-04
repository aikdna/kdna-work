// Token usage (OPE-42), relocated by step 5 (D16): after a turn reports usage, the "更多" item
// in the composer carries the session total, and opening it shows the per-model breakdown with
// the context-window fill. It used to be a standing chip in the composer's bottom row; the
// owner's read was that a live counter beside Send is noise. The fake agent attaches fixed usage
// to every echo turn
// (input 1k / output 200 / cache_read 8k / cache_write 800 — 10k per turn), and the
// settings fixture maps the default model to a 200k context window.
import { expect } from "@playwright/test";
import { test } from "./fixtures";

// The 更多 button is the only door to usage now: open it, then act on the row inside.
const openMore = (page: import("@playwright/test").Page) => page.getByTestId("composer-more").click();
const usageRow = (page: import("@playwright/test").Page) => page.getByTestId("usage-chip");

test("usage appears under 更多 after a turn, and opens the breakdown", async ({ page }) => {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();

  // Fresh session: no usage yet — the row is not there at all.
  await openMore(page);
  await expect(usageRow(page)).toHaveCount(0);
  await page.keyboard.press("Escape");
  await page.mouse.click(10, 10);

  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("hello");
  await box.press("Enter");
  await expect(page.getByText("Echo: hello", { exact: false }).first()).toBeVisible({
    timeout: 10_000,
  });

  // Default: no bar (owner ask 2026-07-30) — the row states the session total
  // (1k + 200 + 8k + 800 = 10k). The bar itself is opt-in via Settings.
  await openMore(page);
  await expect(usageRow(page)).toContainText("10k");
  await usageRow(page).click();

  // Popover: context fill (9.8k prompt-side of 200k = 5%) + per-model breakdown.
  const pop = page.getByTestId("usage-popover");
  await expect(pop).toBeVisible();
  await expect(pop).toContainText("Context window");
  await expect(pop).toContainText("9.8k of 200k · 5%");
  await expect(pop).toContainText("Session totals");
  await expect(pop).toContainText("Claude Opus 4.8 · Anthropic");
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
  await openMore(page);
  await expect(usageRow(page)).toContainText("20k");
});

test("usage resets on a new session", async ({ page }) => {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("hello");
  await box.press("Enter");
  await openMore(page);
  await expect(usageRow(page)).toContainText("10k", { timeout: 10_000 });

  // "New task" wipes the transcript — and the usage accumulation with it.
  await page.mouse.click(10, 10);
  await page.getByTestId("rail-new-task").click();
  await openMore(page);
  await expect(usageRow(page)).toHaveCount(0);
});

test("Settings toggle turns the context bar on; default is the session total", async ({ page }) => {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("hello");
  await box.press("Enter");
  await openMore(page);
  await expect(usageRow(page)).toContainText("10k", { timeout: 10_000 }); // default: total
  await usageRow(page).click();
  // …and inside the breakdown there is no FILL, only the numbers (the bar is opt-in).
  await expect(page.getByTestId("usage-popover")).toContainText("9.8k of 200k · 5%");
  await page.mouse.click(10, 10);

  // Turn the bar ON in Settings -> General.
  await page.getByTestId("account-row").click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await expect(page.getByTestId("context-bar-toggle")).not.toBeChecked();
  const [req] = await Promise.all([
    page.waitForRequest(
      (r) => r.url().endsWith("/v1/settings/context-bar") && r.method() === "POST",
    ),
    page.getByTestId("context-bar-toggle").check(),
  ]);
  expect(req.postDataJSON()).toEqual({ context_bar: true });

  // Reload so the app re-reads settings: the row now carries the context-window fill, and its
  // title states how full the window is.
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  await page.getByTestId("composer-wrap").getByRole("textbox").fill("hello");
  await page.getByTestId("composer-wrap").getByRole("textbox").press("Enter");
  await openMore(page);
  const bar = usageRow(page);
  await expect(bar).toContainText("10k", { timeout: 10_000 });
  await expect(bar).toHaveAttribute("title", /Context window 5% full/);
  await bar.click();
  await expect(page.getByTestId("usage-popover").locator("div.bg-accent")).toHaveCount(1);
});
