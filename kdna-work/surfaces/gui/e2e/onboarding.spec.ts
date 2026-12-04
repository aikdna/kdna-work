import { expect, test } from "./fixtures";
import type { Page } from "@playwright/test";

async function openOnboarding(page: Page) {
  await page.goto("/");
  await page.getByTestId("account-row").click();
  await page.getByTestId("account-menu").getByRole("button", { name: "Settings" }).click();
  await page.getByRole("button", { name: "Run setup again" }).click();
  await expect(page.getByTestId("ob-step-model")).toBeVisible();
}

async function openCloudProviders(page: Page) {
  await openOnboarding(page);
  await page.getByTestId("ob-cloud-run").click();
  await expect(page.getByTestId("ob-provider-list")).toBeVisible();
}

test("onboarding shows which cloud providers are configured and can proceed to a workspace", async ({ page }) => {
  await openCloudProviders(page);
  await expect(page.getByTestId("ob-provider-openai")).toContainText("Ready");
  await expect(page.getByTestId("ob-provider-anthropic")).toContainText("Ready");
  await expect(page.getByTestId("ob-provider-zai")).not.toContainText("Ready");
  await expect(page.getByTestId("ob-provider-ollama")).toHaveCount(0);
  await page.getByTestId("ob-continue").click();
  await expect(page.getByTestId("ob-step-workspace")).toBeVisible();
});

test("a cloud key can be verified and saved from the onboarding form", async ({ page }) => {
  await openCloudProviders(page);
  await page.getByTestId("ob-provider-zai").click();
  await expect(page.getByTestId("ob-provider-config")).toBeVisible();
  await expect(page.getByTestId("ob-field-base_url")).toHaveCount(0);
  await page.getByTestId("ob-endpoint-link").click();
  await expect(page.getByTestId("ob-field-base_url")).toHaveValue(/api\.z\.ai/);

  const key = page.getByTestId("ob-field-api_key");
  await key.fill("fixture-bad-key");
  await page.getByTestId("ob-test").click();
  await expect(page.getByRole("alert")).toContainText("Invalid API key.");

  await key.fill("fixture-valid-key");
  await page.getByTestId("ob-test").click();
  await expect(page.getByTestId("ob-provider-zai")).toContainText("Ready");
});

test("onboarding masks stored keys, keeps an unsaved provider draft and can verify it on Continue", async ({ page }) => {
  await openCloudProviders(page);
  await page.getByTestId("ob-provider-openai").click();
  await expect(page.getByTestId("ob-field-api_key")).toHaveValue("");
  await expect(page.getByTestId("ob-field-api_key")).toHaveAttribute("placeholder", /^•{8,}$/);

  await page.getByTestId("ob-back").click();
  await page.getByTestId("ob-provider-zai").click();
  await page.getByTestId("ob-field-api_key").fill("fixture-provider-draft");
  await page.getByTestId("ob-back").click();
  await page.getByTestId("ob-provider-openai").click();
  await expect(page.getByTestId("ob-field-api_key")).toHaveValue("");
  await page.getByTestId("ob-back").click();
  await page.getByTestId("ob-provider-zai").click();
  await expect(page.getByTestId("ob-field-api_key")).toHaveValue("fixture-provider-draft");
  await page.getByTestId("ob-continue").click();
  await expect(page.getByTestId("ob-step-workspace")).toBeVisible();
});

test("workspace setup shows the selected folder and submits it", async ({ page }) => {
  await openCloudProviders(page);
  await page.getByTestId("ob-continue").click();
  const folder = page.getByTestId("ob-pick-folder");
  await folder.click();
  await expect(folder.locator(".ob-workspace-path")).toHaveAttribute("title", "/tmp/picked-folder");
  const [request] = await Promise.all([
    page.waitForRequest((r) => r.url().endsWith("/v1/workspaces/open") && r.method() === "POST"),
    page.getByTestId("ob-start").click(),
  ]);
  expect(request.postDataJSON().path).toBe("/tmp/picked-folder");
  await expect(page.getByTestId("onboarding")).toHaveCount(0);
});

test("completing setup opens the Super Assistant in the selected workspace", async ({ page }) => {
  const sessionId = "setup-assistant-conversation";
  const workspace = "/synthetic/picked-workspace";
  const identity = {id:"sa-"+"1".repeat(32),name:"Test Assistant",created_at:1,updated_at:1};
  await page.route("**/v1/super-assistant", route => route.fulfill({json:{
    ok:true,authenticated:true,identity,context:"synthetic-onboarding-context",capabilities:{conversation:true},
  }}));
  await page.route("**/v1/super-assistant/sessions", route => route.fulfill({json:{
    ok:true,sessions:[{session_id:sessionId,assistant_id:identity.id,workspace,title:identity.name,agent:"cowork",messages:0}],
  }}));
  await page.route("**/v1/super-assistant/conversation", route => route.fulfill({
    json:{ok:true,session_id:sessionId,workspace},
  }));
  await openOnboarding(page);
  await page.getByTestId("ob-continue").click();
  await expect(page.getByTestId("ob-step-workspace")).toBeVisible();
  await page.getByTestId("ob-start").click();
  await expect(page.getByTestId("onboarding")).toHaveCount(0);
  await expect(page.getByTestId("app-root")).toHaveAttribute("data-session", sessionId);
  await expect(page.getByTestId("composer-wrap").getByRole("textbox")).toBeVisible();
  await expect(page.getByRole("heading", {name:identity.name,exact:true})).toBeVisible();
});
