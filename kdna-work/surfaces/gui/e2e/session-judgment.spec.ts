// The completed turn's sources show the judgment the turn actually had injected.
//
// The fact is the backend's own per-turn attribution (`turn_start.kdna`, coworker/engine.py:322
// fed by coworker/agent.py:567) — the identity the ENGINE was built with, not the activation
// ledger. The scripted agent in fixtures.ts emits it for a turn whose message says so, and omits
// it otherwise, exactly like the real server. That gives both cases in ONE conversation:
//   · the judging turn's answer wears the chip (name + version, a real button);
//   · the quiet turn's answer wears nothing — no "无判断" placeholder, no inherited claim;
//   · the chip opens the judgment version from that turn.
import { expect } from "@playwright/test";
import { openTurnSources, test } from "./fixtures";
import fs from "node:fs";
import path from "node:path";

const SHOTS = process.env.UI_SHOTS_DIR;

async function shot(page: import("@playwright/test").Page, name: string) {
  if (!SHOTS) return; // CI stays clean; the owner run sets UI_SHOTS_DIR.
  fs.mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: path.join(SHOTS, name) });
}

test("the answer states the judgment ITS turn carried — and the quiet turn states nothing", async ({
  page,
}) => {
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();

  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("hello with a judgment");
  await box.press("Enter");

  const judged = page.getByTestId("assistant-answer").last();
  await expect(judged).toContainText("Echo: hello with a judgment", { timeout: 10_000 });

  const turn = page.getByTestId("completed-turn").last();
  await expect(turn.getByTestId("message-kdna")).toHaveCount(0);
  const sources = await openTurnSources(turn);
  const chip = sources.getByTestId("message-kdna");
  await expect(chip).toBeVisible();
  // Name AND version: the turn was built with THIS identity, not "some" judgment.
  await expect(chip).toContainText("契约评审私规");
  await expect(chip).toContainText("v1.2.0");
  // The row is a named button, not a decorative string.
  await expect(chip).toHaveAttribute("aria-label", /契约评审私规/);
  await expect(chip).toHaveAttribute("title", /1\.2\.0/);
  await shot(page, "judged-turn.png");

  // Second turn, same conversation, NOTHING injected (the field is absent, like the real
  // server on a turn whose engine carried no capsule).
  await box.fill("hello plain");
  await box.press("Enter");
  await expect(page.getByTestId("assistant-answer")).toHaveCount(2, { timeout: 10_000 });

  const turns = page.getByTestId("completed-turn");
  await expect(turns.nth(0).getByTestId("message-kdna")).toHaveCount(1);
  await expect(turns.nth(1).getByTestId("message-kdna")).toHaveCount(0);
  // The latest answer keeps its measured timing, without a repeated author label.
  await expect(turns.nth(1).getByTestId("message-completed")).toBeVisible();
  await shot(page, "quiet-turn.png");
});

test("an older turn never opens a different version of its judgment asset", async ({
  page,
}) => {
  await page.route("**/v1/library/assets?*", route => route.fulfill({ json: {
    ok: true,
    assets: [{
      asset_id: "kdna:example:content-review",
      title: "契约评审私规",
      version: "2.0.0",
      path: "/ws/review-newer.kdna",
    }],
  } }));
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();

  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("hello with a judgment");
  await box.press("Enter");

  const sources = await openTurnSources(page.getByTestId("completed-turn").last());
  const chip = sources.getByTestId("message-kdna");
  await expect(chip).toBeVisible({ timeout: 10_000 });
  await chip.click();
  await expect(page.getByTestId("kdna-reader-jump-unavailable")).toBeVisible();
  await shot(page, "judgment-door.png");
});

// Step 7 (D7 ①, second half): the chip also answers "…and what does that judgment say it IS?".
// The words come from the asset's own capsule (`context.judgment_role`), reached through the two
// existing endpoints, so the spec drives the REAL path: the ledger names the asset, the load
// returns the declaration, and hovering the chip reveals it.
async function mockJudgmentAsset(
  page: import("@playwright/test").Page,
  mode: "declared" | "silent" | "broken",
) {
  // Registered AFTER the shared fixture's catch-all, so this one answers first.
  await page.route("**/v1/kdna/**", async (route) => {
    const p = new URL(route.request().url()).pathname;
    const json = (body: unknown) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
    const record = {
      path: "/ws/kdna-samples/judgment.kdna",
      name: "契约评审私规",
      asset_id: "kdna:example:content-review",
      version: "1.2.0",
      digest: null,
      profile: "compact",
      state: "active",
      activated_at: "2026-09-16T00:00:00Z",
      plan_summary: {},
      capsule_summary: {},
    };
    if (p.endsWith("/v1/kdna/activation")) {
      return json({
        workspace: "/ws",
        store_file: "/ws/.coworker/kdna-activation.json",
        active: record.path,
        active_record: record,
        assets: [record],
      });
    }
    if (p.endsWith("/v1/kdna/load")) {
      if (mode === "broken") return json({ ok: false, engine: "cli", exit_code: 2, stderr: "File not found" });
      return json({
        ok: true,
        engine: "python-core",
        capsule: {
          asset: { asset_id: "kdna:example:content-review", version: "1.2.0" },
          context: {
            judgment_role:
              mode === "declared"
                ? {
                    acts_as: "资深合同审阅人，先诊断风险条款再看措辞",
                    does_not_act_as: "不出具法律意见，也不代签",
                    responsibility: "对风险条款负责",
                  }
                : null,
          },
        },
      });
    }
    return json({});
  });
}

for (const mode of ["declared", "silent", "broken"] as const) {
  test(`the chip reveals the scope the asset declares about itself — ${mode}`, async ({ page }) => {
    await mockJudgmentAsset(page, mode);
    await page.goto("/");
    await page.getByText("Draft the launch note").first().click();

    const box = page.getByTestId("composer-wrap").getByRole("textbox");
    await box.fill("hello with a judgment");
    await box.press("Enter");

    const sources = await openTurnSources(page.getByTestId("completed-turn").last());
    const chip = sources.getByTestId("message-kdna");
    await expect(chip).toBeVisible({ timeout: 10_000 });
    const scope = sources.getByTestId("message-kdna-scope");

    if (mode === "declared") {
      // Wait for the declaration to land BEFORE touching the chip: it arrives one round-trip
      // after the chip mounts, and hovering a node that is about to be re-rendered is how a
      // green suite turns into a "element was detached" flake.
      await expect(scope).toHaveCount(1);
      // At rest the declaration is NOT on screen — the chip keeps its own length.
      await expect(scope).toBeHidden();
      await chip.hover();
      await expect(scope).toBeVisible();
      await expect(scope).toContainText("资深合同审阅人，先诊断风险条款再看措辞");
      await expect(scope).toContainText("不出具法律意见，也不代签");
      await expect(scope).toContainText("对风险条款负责");
      // It says WHOSE declaration this is, and it is the chip's accessible description.
      // (This suite is pinned to en — see fixtures.ts — so the framing is asserted in en.)
      await expect(scope).toContainText("declares about itself");
      await expect(scope).toContainText("the judgment asset's own declaration");
      await expect(chip).toHaveAttribute("aria-describedby", /.+/);
    } else {
      // Give the (already resolved, mocked) read a bounded window to land, so "nothing" is a
      // statement about the finished state rather than about a fetch that had not happened yet.
      await page.waitForTimeout(400);
      // No declaration, or an unreadable asset: the entry does not exist. Not a placeholder,
      // not "无声明", not an empty box — and the chip still stands.
      await chip.hover();
      await expect(scope).toHaveCount(0);
      await expect(chip).toBeVisible();
      await expect(chip).not.toHaveAttribute("aria-describedby", /.+/);
      await expect(sources).not.toContainText("declares about itself");
    }
  });
}

// The negative control that keeps the feature honest: a turn whose engine carried NO judgment
// may not borrow a declaration from anywhere — not from the ledger (which here IS naming an
// active asset) and not from the previous turn (which DID carry one).
test("a turn that carried no judgment shows no attribution and no declared scope", async ({ page }) => {
  await mockJudgmentAsset(page, "declared");
  await page.goto("/");
  await page.getByText("Draft the launch note").first().click();

  const box = page.getByTestId("composer-wrap").getByRole("textbox");
  await box.fill("hello with a judgment");
  await box.press("Enter");
  const sources = await openTurnSources(page.getByTestId("completed-turn").last());
  await expect(sources.getByTestId("message-kdna")).toBeVisible({ timeout: 10_000 });

  await box.fill("hello plain");
  await box.press("Enter");
  await expect(page.getByTestId("assistant-answer")).toHaveCount(2, { timeout: 10_000 });

  const quiet = page.getByTestId("completed-turn").nth(1);
  await quiet.hover();
  await expect(quiet.getByTestId("message-kdna")).toHaveCount(0);
  await expect(quiet.getByTestId("message-kdna-scope")).toHaveCount(0);
  await expect(quiet).not.toContainText("资深合同审阅人");
});

// The owner reads screenshots, not assertions. This block produces the pictures of the one page
// that matters for D7 ① — the conversation, in both themes, at 1440×900 — and it is skipped
// entirely (no file writes) unless UI_SHOTS_DIR is set.
test.describe("owner screenshots: the conversation page wears the judgment (both themes)", () => {
  test.use({ viewport: { width: 1440, height: 900 } });
  for (const theme of ["light", "dark"] as const) {
    test(`${theme}`, async ({ page }) => {
      await page.context().addInitScript((t) => localStorage.setItem("openwork-theme", t), theme);
      await page.goto("/");
      await page.getByText("Draft the launch note").first().click();

      const box = page.getByTestId("composer-wrap").getByRole("textbox");
      await box.fill("把这三份材料整理成一份可继续编辑的培训筹备说明 with a judgment");
      await box.press("Enter");
      const judged = page.getByTestId("completed-turn").last();
      const sources = await openTurnSources(judged);
      await expect(sources.getByTestId("message-kdna")).toBeVisible({ timeout: 10_000 });
      await expect(judged).toContainText("Echo:", { timeout: 10_000 });
      await shot(page, `judgment-${theme}-1-conversation.png`);

      await box.fill("随口一问");
      await box.press("Enter");
      await expect(page.getByTestId("assistant-answer")).toHaveCount(2, { timeout: 10_000 });
      await shot(page, `judgment-${theme}-2-quiet-turn.png`);

      await page.getByTestId("completed-turn").nth(0).getByTestId("message-kdna").click();
      await expect(page.getByTestId("kdna-manager")).toBeVisible();
      await shot(page, `judgment-${theme}-3-door.png`);
    });
  }
});

// Step 7's own picture: the same conversation with the asset's declared scope revealed. This is
// the one the owner judges — it needs the declaration to actually come from a capsule, so the
// ledger + load are mocked here too.
test.describe("owner screenshots: the scope the asset declares about itself (both themes)", () => {
  test.use({ viewport: { width: 1440, height: 900 } });
  for (const theme of ["light", "dark"] as const) {
    test(`${theme}`, async ({ page }) => {
      await mockJudgmentAsset(page, "declared");
      await page.context().addInitScript((t) => localStorage.setItem("openwork-theme", t), theme);
      await page.goto("/");
      await page.getByText("Draft the launch note").first().click();

      const box = page.getByTestId("composer-wrap").getByRole("textbox");
      await box.fill("按这份判断审一下合同 with a judgment");
      await box.press("Enter");
      const answer = page.getByTestId("completed-turn").last();
      const sources = await openTurnSources(answer);
      await expect(sources.getByTestId("message-kdna")).toBeVisible({ timeout: 10_000 });
      await expect(answer).toContainText("Echo:", { timeout: 10_000 });

      const chip = sources.getByTestId("message-kdna");
      const scope = sources.getByTestId("message-kdna-scope");
      await expect(scope).toHaveCount(1);
      await chip.hover();
      await expect(scope).toBeVisible();
      // The panel fades in (90ms). Wait for the fade to land, or the picture catches it
      // half-transparent and the answer text reads through it.
      await expect(scope).toHaveCSS("opacity", "1");
      await shot(page, `scope-${theme}-1-declared.png`);
    });
  }
});

// ── Step 7 gate: axe over the REVEALED declaration panel ────────────────────────────────────
// The three standalone harnesses (gui_visual_check / gui_journey_check / gui_axe_audit) audit
// the resting chrome; none of them can reach this panel, because it only exists once a turn's
// answer carries a judgment. So the accessibility gate for it lives here, where the panel is
// actually on screen — injected axe-core, both themes, P0/P1 must be zero. A panel that only
// appears on hover is exactly the kind of surface that otherwise ships unaudited.
const AXE_SOURCE = fs.readFileSync(
  // playwright test runs with cwd = this package (CI does the same), which is where the
  // bundled axe-core lives — same file the standalone a11y harness injects.
  path.resolve("node_modules", "axe-core", "axe.min.js"),
  "utf8",
);

for (const theme of ["light", "dark"] as const) {
  test(`the revealed declaration panel has no accessibility violations — ${theme}`, async ({ page }) => {
    await mockJudgmentAsset(page, "declared");
    await page.context().addInitScript((t) => localStorage.setItem("openwork-theme", t), theme);
    await page.goto("/");
    await page.getByText("Draft the launch note").first().click();

    const box = page.getByTestId("composer-wrap").getByRole("textbox");
    await box.fill("hello with a judgment");
    await box.press("Enter");

    const sources = await openTurnSources(page.getByTestId("completed-turn").last());
    const chip = sources.getByTestId("message-kdna");
    await expect(chip).toBeVisible({ timeout: 10_000 });
    const scope = sources.getByTestId("message-kdna-scope");
    // Same reason as the assertion test above: let the async declaration land, then hover a
    // node that is no longer being re-rendered.
    await expect(scope).toHaveCount(1);
    await chip.hover();
    await expect(scope).toBeVisible();
    await expect(scope).toHaveCSS("opacity", "1");

    await page.addScriptTag({ content: AXE_SOURCE });
    const result = await page.evaluate(async () => {
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      const axe = (window as any).axe;
      const r = await axe.run(document, { resultTypes: ["violations"] });
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      return r.violations.map((v: any) => ({
        id: v.id, impact: v.impact,
        nodes: v.nodes.map((node: any) => ({ target: node.target, summary: node.failureSummary })),
      }));
    });
    const p0 = result.filter((v: { impact: string }) => v.impact === "critical" || v.impact === "serious");
    expect(p0, `P0 violations over the revealed panel: ${JSON.stringify(p0)}`).toEqual([]);
    // Nothing at all, not even advisory: the panel is a definition-ish list of short phrases.
    expect(result, `any violation: ${JSON.stringify(result)}`).toEqual([]);
    // …and the panel really was on screen while axe looked (a hidden panel is not an audit).
    await expect(scope).toHaveCSS("visibility", "visible");
  });
}
