import { expect, test } from "./fixtures";
import type { Page } from "@playwright/test";

async function openPersonas(page: Page) {
  await page.addInitScript(() => localStorage.setItem("ocw.flag.personas", "1"));
  await page.goto("/");
  await page.getByTestId("account-row").click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByRole("button", { name: "Personas", exact: true }).click();
  await expect(page.getByTestId("gallery-link")).toBeVisible();
}

async function openGallery(page: Page) {
  await page.getByTestId("gallery-link").click();
  await expect(page.getByTestId("gallery-modal")).toBeVisible();
}

test("the gallery shows loading while its installed-persona list is pending", async ({ page }) => {
  await openPersonas(page);
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/v1/personas", async (route) => {
    await pending;
    await route.fulfill({ json: { personas: [] } });
  });
  await openGallery(page);
  try {
    await expect(page.getByTestId("gallery-loading")).toHaveAttribute("aria-busy", "true");
  } finally {
    release();
  }
  await expect(page.getByTestId("gallery-cards")).toContainText("The hosted gallery is unavailable in this build.");
  await expect(page.getByTestId("gallery-loading")).toHaveCount(0);
});

test("the unavailable gallery explains local installation without requesting sign-in", async ({ page }) => {
  await openPersonas(page);
  let cloudRequests = 0;
  await page.route("**/v1/cloud/gallery**", async (route) => {
    cloudRequests++;
    await route.fulfill({ status: 503 });
  });
  await openGallery(page);
  const modal = page.getByTestId("gallery-modal");
  await expect(modal).toContainText("You can install personas from a local folder or Git repository.");
  await expect(modal.getByRole("button", { name: "Sign in", exact: true })).toHaveCount(0);
  expect(cloudRequests).toBe(0);
});

test("Escape closes the gallery and preserves the local install form", async ({ page }) => {
  await openPersonas(page);
  await page.getByRole("combobox", { name: "Source" }).selectOption("dir");
  const path = page.getByPlaceholder("/path/to/personas");
  await path.fill("/synthetic/persona-folder");
  await openGallery(page);
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("gallery-modal")).toHaveCount(0);
  await expect(path).toHaveValue("/synthetic/persona-folder");
  await expect(page.getByRole("button", { name: "Install", exact: true })).toBeEnabled();
});

test("a failed local persona install preserves the folder for retry", async ({ page }) => {
  await openPersonas(page);
  const folder = "/synthetic/persona-folder";
  await page.route("**/v1/personas/install", async (route) => {
    expect(route.request().postDataJSON()).toEqual({ dir: folder });
    await route.fulfill({ json: { ok: false, error: "No persona manifest found" } });
  });
  await page.getByRole("combobox", { name: "Source" }).selectOption("dir");
  const path = page.getByPlaceholder("/path/to/personas");
  await path.fill(folder);
  await page.getByRole("button", { name: "Install", exact: true }).click();
  await expect(page.getByText("No persona manifest found", { exact: true })).toBeVisible();
  await expect(path).toHaveValue(folder);
});

test("only third-party personas can be deleted, after confirmation", async ({ page }) => {
  await openPersonas(page);
  await expect(page.getByTestId("persona-delete-cowork")).toHaveCount(0);
  await expect(page.getByText("Acme Notes")).toBeVisible();
  await page.getByTestId("persona-delete-acme-notes").click();
  await page.getByTestId("persona-delete-confirm-acme-notes").click();
  await expect(page.getByText("Acme Notes")).not.toBeVisible();
});
