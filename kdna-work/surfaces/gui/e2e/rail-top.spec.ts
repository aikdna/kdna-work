import { test, expect, mockCompanionReady, openWorkTool } from "./fixtures";

// Rail top (owner direction 2026-09-16, step 3).
//
// The left rail's top is the product's front door, and the owner's comparison with Codex /
// WorkBuddy found ours the heaviest: the primary action was the rail's ONLY color mass (a solid
// accent split button) while Search hid as a tiny icon inside the 「最近」 header. This spec pins
// the replacement: an identity row (brand mark + the two global tools), a row-style 新任务 that
// keeps the persona menu, KDNA naming its assets, and 连接器 as a first-class row into the
// EXISTING connectors panel.

test("mode capsule is the identity; phone and notifications stay in the top tools", async ({ page }) => {
  await mockCompanionReady(page);
  await page.goto("/");
  await expect(page.getByTestId("rail-brand")).toHaveCount(0);
  await expect(page.getByTestId("nav-tasks")).toHaveCount(0);
  await expect(page.getByTestId("rail-top-phone")).toBeVisible();
  await expect(page.getByTestId("rail-top-notify")).toBeVisible();
  await page.getByTestId("rail-top-phone").click();
  await expect(page.getByTestId("tasks-surface")).toBeVisible();
  await expect(page.getByTestId("tasks-input")).toHaveCount(0);
});

test("search remains available from the account menu", async ({ page }) => {
  await page.goto("/");
  await page.getByTestId("account-row").click();
  await page.getByTestId("account-menu").getByRole("button", {name:"Search", exact:true}).click();
  const box = page.getByPlaceholder("Search chats");
  await expect(box).toBeVisible(); await expect(box).toBeFocused();
  await page.keyboard.press("Escape"); await expect(box).toHaveCount(0);
});

test("the primary action is a nav row, not the retired accent button", async ({ page }) => {
  await page.goto("/");

  const newTask = page.getByTestId("rail-new-task");
  await expect(newTask).toContainText("New task");
  await expect(page.locator(".newsplit-primary")).toHaveCount(0);

  // The row still starts a session, and still offers "start as a specific persona" behind ▾.
  await expect(page.getByLabel("Start with a specific persona")).toBeVisible();
  await newTask.click();
  await expect(page.getByTestId("composer-wrap").getByRole("textbox")).toBeVisible();
});

test("the rail carries the KDNA | WORK mode switch, and the connectors row opens the existing panel", async ({ page }) => {
  await page.goto("/");

  // Step 10 (D20): the switch sits between the wordmark and the first navigation row, KDNA on the
  // left and WORK on the right, and WORK is what the app opens on. It replaced the 「KDNA 资产」
  // nav row, so that row must be gone — two doors into one surface is the duplication D12 forbids.
  const switcher = page.getByTestId("rail-mode-switch");
  await expect(switcher).toBeVisible();
  await expect(page.getByTestId("rail-mode-kdna")).toHaveText("KDNA");
  await expect(page.getByTestId("rail-mode-work")).toHaveText("WORK");
  await expect(page.getByTestId("rail-mode-work")).toHaveAttribute("aria-checked", "true");
  await expect(page.getByTestId("nav-kdna")).toHaveCount(0);

  const order = await page.evaluate(() => {
    const y = (s: string) => document.querySelector(s)?.getBoundingClientRect().y ?? -1;
    return { brand: y('[data-testid="rail-top-tools"]'), sw: y('[data-testid="rail-mode-switch"]'), row: y('[data-testid="rail-new-task"]') };
  });
  expect(order.brand).toBeLessThan(order.sw);
  expect(order.sw).toBeLessThan(order.row);

  await openWorkTool(page, "nav-connectors");
  // The EXISTING connectors surface: the same one the account menu opens, with both of its tabs.
  await expect(page.getByRole("navigation", { name: "Connectors" })).toBeVisible();
  await expect(page.getByText("MCP servers", { exact: true })).toBeVisible();
});
