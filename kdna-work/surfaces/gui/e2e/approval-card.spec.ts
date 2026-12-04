// §35 (UX-018): approval cards speak the transcript's language. Routine workspace writes
// are a compact ROW (humanized title, inline args-preview, short "Always allow" with the
// full rule on hover); everything else is a full card — shell titles with the model's
// description, external actions wear the leaves-this-Mac note. No "PERMISSION REQUIRED"
// kicker, no raw args dump, no solid-fill buttons.
import { expect } from "@playwright/test";
import { test } from "./fixtures";

test("routine write → compact row: humanized title, inline preview, Allow resolves", async ({
  page,
}) => {
  await page.goto("/");
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("please write a file");
  await page.getByRole("button", { name: "Send" }).click();

  const row = page.getByTestId("approval-row");
  await expect(row).toContainText("Write fetch_data.py");
  await expect(row).not.toContainText(/permission required/i);
  await expect(row.getByRole("button", { name: "Always allow", exact: true })).toHaveAttribute(
    "title",
    /for this session/,
  );

  // Preview expands INLINE from the tool args — the file doesn't exist yet.
  await row.getByText("preview ▾").click();
  await expect(row).toContainText("import json");
  await row.getByText("show all 6 lines").click();
  await expect(row).toContainText("done = True");

  await page.screenshot({ path: "test-results/ux018-compact-row.png", fullPage: false });

  await row.getByRole("button", { name: "Allow", exact: true }).click();
  await expect(page.getByText(/Done via write_file/)).toBeVisible();
});

test("run_shell → full card: description title, command preview, stays-on-this-Mac note", async ({
  page,
}) => {
  await page.goto("/");
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("please run a tool");
  await page.getByRole("button", { name: "Send" }).click();

  // The mocked proposal has no description → plain "Run a command" title; the command is
  // the preview; the reason still renders; the scope note replaces the old badge.
  await expect(page.getByText("Run a command").last()).toBeVisible();
  await expect(page.getByText("stays on this computer").last()).toBeVisible();
  await expect(page.getByText("The coworker wants to run a command.").first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Always allow this command" }).last()).toBeVisible();
  await expect(page.getByText(/local action/)).toHaveCount(0);

  await page.screenshot({ path: "test-results/ux018-shell-card.png", fullPage: false });

  await page.getByRole("button", { name: "Allow once" }).last().click();
  await expect(page.getByText("The command ran; 1 file found.")).toBeVisible();
});

test("a one-paragraph digest send is clamped to a card, expandable in place", async ({
  page,
}) => {
  await page.goto("/");
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("post the long digest");
  await page.getByRole("button", { name: "Send" }).click();

  // The message rides in a clamped preview box — not an unbounded quote wall.
  const prev = page.locator(".approval-prev");
  await expect(prev).toBeVisible();
  await expect(prev).toContainText("aisuite — last 24 hours");
  const clampedHeight = (await prev.boundingBox())!.height;
  expect(clampedHeight).toBeLessThan(200);

  await page.screenshot({ path: "test-results/send-digest-clamped.png", fullPage: false });

  // Expands in place, and can collapse back.
 await prev.getByText("show the full message").click();
 expect((await prev.boundingBox())!.height).toBeGreaterThan(clampedHeight);
 await expect(prev.getByText("show less")).toBeVisible();
});

// 阶段 15B 交付 2c/2b — the two lines the owner asked for on the card: WHY the independent
// reviewer would not decide on its own, and WHERE the artifact came from (our records, not the
// model's word). The event below is the exact `permission_required` payload shape the engine
// emits; the spec drives it through the real App → item → ApprovalCard path.
test("a reviewer-escalated shell card shows the reviewer's reason and the script's source", async ({
  page,
}) => {
  await page.goto("/");
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("run the fresh script");
  await page.getByRole("button", { name: "Send" }).click();

  // 1. Why a person is being asked: the reviewer's own words, not a second copy of the copy.
  const review = page.getByTestId("approval-review");
  await expect(review).toBeVisible();
  await expect(review).toHaveAttribute("data-verdict", "ask");
  // The e2e suite pins the chrome to English (see fixtures.ts) — the Chinese wording is pinned
  // by the vitest cases, where the app runs in its zh-first default.
  await expect(review).toContainText("The independent reviewer is unsure");
  await expect(review).toContainText("this script was written a moment ago");

  // 2. Where the artifact came from: "this session wrote it, 3 steps ago, via write_file".
  const provenance = page.getByTestId("approval-provenance");
  await expect(provenance).toBeVisible();
  await expect(provenance).toContainText("run_it.py");
  await expect(provenance).toContainText("the Agent created it 3 steps ago in this session");
  await expect(provenance).toContainText("412 bytes");
  // …and the file body itself is nowhere on the card — only metadata travels.
  await expect(provenance).not.toContainText("print(");

  await page.screenshot({ path: "test-results/phase15b-review-provenance-card.png", fullPage: false });

  // The card still round-trips: the decision lands and the turn finishes.
  await page.getByRole("button", { name: "Allow once" }).last().click();
  await expect(page.getByText("The command ran; 1 file found.")).toBeVisible();
});
