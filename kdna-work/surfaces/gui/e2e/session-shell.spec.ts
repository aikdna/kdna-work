// Session-screen cleanup (§22): the contextual top-left cluster ([sidebar][+][phone], rendered
// ONLY while the sidebar is collapsed), the centered facts subtitle (persona · model — fixed
// facts replacing the locked-model pill and the topbar About-persona button), and the model
// picker's fresh-session-only placement.
import { expect } from "@playwright/test";
import { test, mockCompanionReady } from "./fixtures";

test("top-left cluster renders only while the sidebar is collapsed", async ({ page }) => {
  await mockCompanionReady(page);
  await page.goto("/");

  // Expanded sidebar owns those actions — no duplicate cluster.
  await expect(page.locator(".sidebar")).toBeVisible();
  await expect(page.getByTestId("topbar-cluster")).toHaveCount(0);

  // Collapse → the cluster appears with all three actions; the floating reveal button does NOT
  // double up on the session surface (the cluster's sidebar button replaces it).
  await page.keyboard.press("Meta+b");
  const cluster = page.getByTestId("topbar-cluster");
  await expect(cluster).toBeVisible();
  await expect(cluster.getByRole("button", { name: "Show sidebar" })).toBeVisible();
  await expect(cluster.getByRole("button", { name: "New task" })).toBeVisible();
  await expect(cluster.getByRole("button", { name: "Phone & channels" })).toBeVisible();
  await expect(page.locator(".nav-reveal-btn")).toHaveCount(0);

  // The collapsed phone tool opens the same remote hub as the expanded sidebar.
  await cluster.getByRole("button", { name: "Phone & channels" }).click();
  await expect(page.getByTestId("tasks-surface")).toBeVisible();
  await page.keyboard.press(`${process.platform === "darwin" ? "Meta" : "Control"}+n`);
  await page.keyboard.press("Escape");

  // The cluster's sidebar button docks the nav back — and the cluster leaves with it.
  await cluster.getByRole("button", { name: "Show sidebar" }).click();
  await expect(page.locator(".app")).not.toHaveClass(/nav-collapsed/);
  await expect(page.getByTestId("topbar-cluster")).toHaveCount(0);
});

// Step 13 (D24, owner direction 2026-09-17): the header is ONE line — the session name — so it
// carries no facts subtitle in ANY state. The facts it used to state still have standing homes:
// the model in the composer's picker and every answer's action row, the folder in the composer's
// 空间 chip. This test flipped from "absent → model-only" to "absent, always", and keeps the
// picker assertions that prove the model is still reachable and still live.
test("facts subtitle: gone in every state; the model stays a live picker in the composer", async ({
  page,
}) => {
  await page.goto("/");

  // Fresh-ish (boot-resumed, no rendered history): no subtitle, no old About-persona button —
  // and the model is a live PICKER in the composer (fresh sessions choose; nothing is locked yet).
  await expect(page.getByTestId("session-subtitle")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "About this persona" })).toHaveCount(0);
  await expect(page.locator(".dd").filter({ hasText: "Claude Opus 4.8" })).toBeVisible();

  // First turn → the head appears (D18 keeps it off an empty conversation) but stays one line;
  // the picker remains actionable (§17 rev 2026-07-22: mid-session model switching shipped).
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("hello");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText(/Echo: hello/)).toBeVisible();

  await expect(page.getByTestId("session-head")).toBeVisible();
  await expect(page.getByTestId("session-subtitle")).toHaveCount(0);
  await expect(page.locator(".session-sub")).toHaveCount(0);
  // The model keeps a standing home in the composer's picker (the control that changes it, on
  // screen in every state of a conversation), so removing the header line cost the user nothing.
  await expect(page.locator(".dd").filter({ hasText: "Claude Opus 4.8" })).toBeVisible();
});

test("composer is three controls (+ attach · Mode · send); folder and branch chips are gone", async ({
  page,
}) => {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();

  await expect(page.getByRole("button", { name: "Attach" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Mode", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Send" })).toBeVisible();
  // The folder/roots popover trigger and the standalone Inbox control left the composer (§22).
  await expect(page.getByTitle(/director(y|ies) the agent can use/)).toHaveCount(0);
  await expect(page.getByTitle("Inbox routing")).toHaveCount(0);
  await expect(page.locator(".wschip")).toHaveCount(0);
  await expect(page.locator(".wsbranch")).toHaveCount(0);
});
