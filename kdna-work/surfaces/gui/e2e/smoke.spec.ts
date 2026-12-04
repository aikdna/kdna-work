import { test, expect } from "./fixtures";

test("app loads with the persona nav and composer", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("kdna work").first()).toBeVisible();
  await expect(page.getByTestId("rail-new-task")).toBeVisible();
  await expect(page.getByTestId("composer-wrap").getByRole("textbox")).toBeVisible();
  await page.getByTestId("account-row").click();
  await page.getByTestId("account-menu").getByRole("button", {name:"Search",exact:true}).click();
  await expect(page.getByPlaceholder("Search chats")).toBeFocused();
  await page.keyboard.press("Escape");
  // The persona groups render from /v1/personas.
  await expect(page.getByText("Ops", { exact: true })).toBeVisible();
});
