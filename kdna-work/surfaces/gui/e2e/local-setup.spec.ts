// B1c — first-run "run locally" journey: onboarding step 1 offers the local-run
// branch; the wizard detects Ollama, pulls the digest-pinned default model,
// activates the official judgment pack and shows one visible "judgment is working"
// demo turn. Hermetic backend (fixtures.ts) — the recommendation list, digests and
// param profile are served exactly as the real /v1/local-setup/* routes shape them.
import { expect } from "@playwright/test";
import { test } from "./fixtures";

async function openOnboarding(page) {
  // Pin the locale: the app default went zh-first (d4f0d81) and this spec asserts
  // English copy — deterministic either way.
  await page.addInitScript(() => localStorage.setItem("openwork-language", "en"));
  await page.goto("/");
  await page.getByTestId("account-row").click();
  await page.getByTestId("account-menu").getByRole("button", { name: "Settings" }).click();
  await page.getByRole("button", { name: "Run setup again" }).click();
  await expect(page.getByTestId("ob-step-model")).toBeVisible();
}

async function openLocalWizard(page) {
  await page.getByTestId("ob-local-run").click();
  await page.getByTestId("ob-local-wizard-open").click();
  await expect(page.getByTestId("local-setup")).toBeVisible();
}

test("onboarding offers the local-run branch", async ({ page }) => {
  await openOnboarding(page);
  const entry = page.getByTestId("ob-local-run");
  await expect(entry).toBeVisible();
  await expect(entry).toContainText("Run locally");
});

test("the workspace card contains long folder text and keeps Change usable", async ({ page }) => {
  const folder = `/private/tmp/work-rehearsal/${"旧项目与新材料".repeat(8)}/${"a".repeat(92)}`;
  await page.addInitScript(() => localStorage.setItem("openwork-language", "zh"));
  await page.route("**/v1/local-setup/status", route => route.fulfill({ json: {
    ok: true, binary: true, server_alive: true, models: [{ name: "test-model", recommended: true }],
  } }));
  await page.route("**/v1/workspaces/pick", route => route.fulfill({ json: { ok: true, path: folder } }));
  await page.goto("/");
  await expect(page.getByTestId("account-row")).toBeVisible();
  await page.evaluate(() => window.dispatchEvent(new CustomEvent("coworker:open-onboarding")));
  await page.getByTestId("ob-local-run").click();
  await page.getByTestId("ob-local-model-test-model").click();
  await page.getByTestId("ob-local-use").click();
  const card = page.getByTestId("ob-pick-folder");
  await card.click();
  await expect(card.locator(".ob-workspace-path")).toHaveAttribute("title", folder);
  for (const width of [900, 640, 360]) {
    await page.setViewportSize({ width, height: 680 });
    const fits = await card.evaluate(button => {
      const bounds = button.getBoundingClientRect();
      const body = button.querySelector(".ob-choice-body")!;
      const action = button.querySelector(".ob-list-row-meta")!;
      return bounds.right <= innerWidth &&
        body.getBoundingClientRect().right < action.getBoundingClientRect().left &&
        [...body.children].every(child => child.scrollWidth <= child.clientWidth + 1) &&
        action.getBoundingClientRect().right < bounds.right;
    });
    expect(fits, `workspace card at ${width}px`).toBe(true);
    await card.click();
    await expect(card.locator(".ob-workspace-path")).toHaveAttribute("title", folder);
  }
  await expect(page.getByTestId("ob-start")).toBeEnabled();
});

test("local-run journey: pull → digest pin → activate → judgment working", async ({ page }) => {
  await openOnboarding(page);
  await openLocalWizard(page);
  await expect(page.getByTestId("local-setup")).toBeVisible();

  // Ollama answers → straight to the measured recommendation list (default preselected).
  await expect(page.getByTestId("local-model-pane")).toBeVisible();
  await expect(page.getByTestId("local-model-qwen3.5:4b")).toBeVisible();
  await expect(page.getByTestId("local-model-llama3.2:3b")).toBeVisible();
  await expect(page.getByText(/B1 J-Bench/)).toBeVisible();

  // Pull the default: progress bar → digest verified against the pinned baseline.
  await page.getByTestId("local-pull").click();
  await expect(page.getByTestId("local-pull-progress")).toBeVisible();
  await expect(page.getByTestId("local-digest")).toBeVisible({ timeout: 10_000 });
  await expect(page.getByTestId("local-digest")).toContainText("digest");

  // Activate the official pack (the click carries confirmed:true — never silent).
  await page.getByTestId("local-finish").click();
  await expect(page.getByTestId("local-demo-pane")).toBeVisible();

  // One demo turn: the reply cites the injected judgment — judgment visibly at work.
  await page.getByTestId("local-demo-run").click();
  await expect(page.getByTestId("local-demo-reply")).toBeVisible({ timeout: 10_000 });
  await expect(page.getByTestId("local-demo-reply")).toContainText("选事实");
  await expect(page.getByText(/判断在工作|Judgment is working/)).toBeVisible();

  await page.getByTestId("local-done").click();
  await expect(page.getByTestId("ob-step-workspace")).toBeVisible();
});

test("back returns from the wizard to local model setup", async ({ page }) => {
  await openOnboarding(page);
  await openLocalWizard(page);
  await expect(page.getByTestId("local-setup")).toBeVisible();
  await page.getByTestId("local-back").click();
  await expect(page.getByTestId("ob-local-panel")).toBeVisible();
});

// 17q — the local tier is an offer made *about this machine*. These two specs pin the two
// states a user can land in: "it fits, here is what it will take" and "it does not fit, and
// we say so instead of filling your disk".
test("the offer names this machine's readings and what the download takes", async ({ page }) => {
  await openOnboarding(page);
  await openLocalWizard(page);
  const machine = page.getByTestId("local-hardware");
  await expect(machine).toBeVisible();
  await expect(page.getByTestId("local-hw-ram")).toHaveAttribute("data-gb", "16");
  await expect(page.getByTestId("local-hw-gpu")).toHaveAttribute("data-gpu", "Apple M1");
  // the reading is checkable: the command that produced it is printed beside it
  await expect(page.getByTestId("local-hw-ram-cmd")).toContainText("sysctl");
  // "will use X GB" is on screen before the download button is offered
  const estimate = page.getByTestId("local-estimate");
  await expect(estimate).toHaveAttribute("data-size-gb", "3.2");
  await expect(estimate).toHaveAttribute("data-headroom-gb", "4");
  // license + source, read from the registry rather than typed into the bundle
  const prov = page.getByTestId("local-provenance");
  await expect(prov).toHaveAttribute("data-verified", "true");
  await expect(prov).toHaveAttribute("data-license", "Apache-2.0");
  await expect(page.getByTestId("local-source-link")).toHaveAttribute(
    "href",
    "https://ollama.com/library/qwen3.5:4b",
  );
});

test("a machine that cannot take the model gets the honest path and no download button", async ({ page }) => {
  // The hermetic backend reports a machine with 0.9 GB free; the screen must not offer the
  // install at all — no download button exists in this state.
  await page.addInitScript(() => localStorage.setItem("openwork-local-setup-nofit", "1"));
  await openOnboarding(page);
  await openLocalWizard(page);
  await expect(page.getByTestId("local-no-fit")).toBeVisible();
  await expect(page.getByTestId("local-no-fit-detail")).toContainText("headroom");
  // the sentence a user reads is localized and carries the numbers (zh pinned? this spec runs
  // in en), so assert the numbers and the shape rather than one language's wording
  await expect(page.getByTestId("local-no-fit-sentence")).toContainText("5.9");
  await expect(page.getByTestId("local-pull")).toHaveCount(0);
  await page.getByTestId("local-honest-path").click();
  await expect(page.getByTestId("ob-local-panel")).toBeVisible();
});

test("installed model can be deleted, and the store measurement is reported", async ({ page }) => {
  await openOnboarding(page);
  await openLocalWizard(page);
  await page.getByTestId("local-pull").click();
  await expect(page.getByTestId("local-digest")).toBeVisible({ timeout: 10_000 });
  await page.getByTestId("local-finish").click();
  await expect(page.getByTestId("local-demo-pane")).toBeVisible();
  await page.getByTestId("local-back").click();
  await page.getByTestId("ob-local-wizard-open").click();
  await page.getByTestId("local-delete").click();
  await expect(page.getByTestId("local-delete-result")).toHaveAttribute("data-reclaimed-mb", "3390");
});

test("smoke: one sentence through the local model, with the measured numbers", async ({ page }) => {
  await openOnboarding(page);
  await openLocalWizard(page);
  await page.getByTestId("local-pull").click();
  await expect(page.getByTestId("local-digest")).toBeVisible({ timeout: 10_000 });
  await page.getByTestId("local-finish").click();
  await expect(page.getByTestId("local-demo-pane")).toBeVisible();
  await page.getByTestId("local-smoke-run").click();
  await expect(page.getByTestId("local-smoke-reply")).toContainText("读文件");
  const numbers = page.getByTestId("local-smoke-numbers");
  await expect(numbers).toHaveAttribute("data-latency-ms", "1512");
  await expect(numbers).toHaveAttribute("data-tokens-per-s", "17.2");
  // the judgment demo (a different claim) is still on offer
  await expect(page.getByTestId("local-demo-run")).toBeVisible();
});
