import { test, expect } from "./fixtures";

test("app loads with the persona nav and composer", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("kdna work").first()).toBeVisible();
  // New task + Search are the rail's fixed top row (step 3, 2026-09-16).
  await expect(page.getByRole("button", { name: /New task/i })).toBeVisible();
  await expect(page.getByTestId("rail-top-search")).toBeVisible();
  // The persona groups render from /v1/personas.
  await expect(page.getByText("Ops", { exact: true })).toBeVisible();
});
