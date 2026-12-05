// Model-layer roadmap item 4 (2026-07-22): reasoning traces. Live turn shows a quiet
// pulsing "Thinking…" disclosure that streams the trace; once the message finalizes the
// trace folds into the sources of the completed turn.
import { expect } from "@playwright/test";
import { openTurnSources, test } from "./fixtures";

test("thinking streams live, then persists inside the completed turn's process", async ({
  page,
}) => {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();
  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("think hard about this");
  await box.press("Enter");

  // Live phase: the Thinking… block is up while deltas tick in; expanding shows the trace.
  await expect(page.getByText("Thinking…").first()).toBeVisible({ timeout: 10_000 });
  await page.getByTestId("thinking-toggle").click();
  await expect(page.getByTestId("thinking-body")).toContainText("Weighing options.");

  // Finalized: the main reply is visible while the thought process is inside the sources.
  await expect(page.getByText("Decision made.").first()).toBeVisible({ timeout: 10_000 });
  await expect(page.getByText("Thinking…")).toHaveCount(0);
  await expect(page.getByTestId("thinking-toggle")).toHaveCount(0);
  await openTurnSources(page.getByTestId("completed-turn").last());
  const toggle = page.getByTestId("thinking-toggle");
  await expect(toggle).toHaveText(/Thought process/);
  await expect(page.getByTestId("thinking-body")).toHaveCount(0); // collapsed by default
  await toggle.click();
  await expect(page.getByTestId("thinking-body")).toContainText(
    "Weighing options. Comparing tradeoffs. Settling it.",
  );
});
