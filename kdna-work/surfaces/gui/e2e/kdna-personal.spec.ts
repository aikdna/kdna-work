import { test, expect } from "./fixtures";
import type { Page } from "@playwright/test";

test.use({ firstKdnaVisit: true, trace: "off" });

const identity = { id: "sa-" + "d".repeat(32), name: "个人加密验收", created_at: 1, updated_at: 1 };
const previewPrefix = "kdnawork:kdna-exploration-preview:";
const personalRecoveryPrefix = "kdnawork:kdna-personal-recovery:v1:";
const principle = "给第一次接触课程的新手解释时，先举一个具体例子，再给定义。";
const code = "ABCD-EFGH-IJKL-MNOP";

const journey = (page: Page) => page.getByTestId("kdna-journey");
const personal = (page: Page) => page.getByTestId("kdna-personal-section");

type Mock = {
  assets: Array<Record<string, any>>;
  writes: string[];
  consoleMessages: string[];
};

function personalEntry(assetId: string, version: string, label: string, question: string): Record<string, any> {
  const a = `sha256:${"a".repeat(64)}`;
  return {
    asset_id: assetId,
    version,
    title: "个人加密资产",
    summary: "加密保存的个人判断",
    domain: "",
    language: "zh",
    keywords: [],
    state: "enabled",
    source: "work-protected",
    protected: true,
    requires_decryption: true,
    visibility: "hidden",
    label,
    file: `assets/${assetId}@${version}.kdna`,
    asset_sha256: a,
    read_status: "catalog_only",
    protection: {
      kind: "password",
      slots: [
        { index: 0, slot: "device", kdf_profile: "scrypt-sha256" },
        { index: 1, slot: "recovery", kdf_profile: "scrypt-sha256" },
      ],
      has_recovery: true,
      recovery_slot_index: 1,
      key_ref: { account: "synthetic-device-account" },
      inspect: { A: a, at: "2026-10-20T00:00:00Z", source: "install_read" },
      last_read: { A: a, at: "2026-10-20T00:00:00Z", slot_index: 1, source: "protected_read", receipt_id: "receipt:one" },
    },
    _question: question,
  };
}

async function installMock(page: Page, theme: "dark" | "light"): Promise<Mock> {
  await page.setViewportSize({ width: 1200, height: 810 });
  await page.addInitScript(value => {
    localStorage.setItem("openwork-language", "zh");
    localStorage.setItem("openwork-theme", value);
  }, theme);
  await page.route("**/v1/super-assistant", route => route.fulfill({ json: {
    ok: true,
    authenticated: true,
    identity,
    context: "synthetic-personal-context",
    capabilities: { conversation: false },
  }}));

  const assets: Array<Record<string, any>> = [];
  const content = new Map<string, { question: string; judgment: string; title: string }>();
  const writes: string[] = [];
  const consoleMessages: string[] = [];
  page.on("console", message => consoleMessages.push(message.text()));

  await page.route("**/v1/kdna/**", async route => {
    const pathname = new URL(route.request().url()).pathname;
    const replies: Record<string, unknown> = {
      "/v1/kdna/assets": { assets: [] },
      "/v1/kdna/status": { workspace: "/synthetic/personal", cli: { kdna: { available: true } } },
      "/v1/kdna/activation": { active: null },
      "/v1/kdna/subagents": { subagents: [] },
    };
    await route.fulfill({ json: replies[pathname] ?? { ok: false } });
  });
  await page.route("**/v1/library/**", async route => {
    if (route.request().method() === "POST") writes.push(`POST ${new URL(route.request().url()).pathname}`);
    await route.fulfill({ json: { ok: true, assets, facet_data: {}, to_clean: [] } });
  });
  await page.route("**/v1/library/status", route => route.fulfill({ json: {
    ok: true,
    root: "/synthetic/library",
    index_health: "ok",
    schema_version: 2,
    asset_count: assets.length,
    assets_dir: "/synthetic/library/assets",
  }}));
  await page.route("**/v1/library/assets**", route => route.fulfill({ json: { ok: true, assets } }));
  await page.route("**/v1/library/tasks**", route => route.fulfill({ json: { ok: true, tasks: [] } }));

  await page.route("**/v1/library/protected-create", async route => {
    const body = route.request().postDataJSON() as {
      asset_id: string;
      label?: string;
      draft?: { version?: string; issues?: Array<{ question?: string; judgment?: string }> };
    };
    const assetId = body.asset_id;
    const version = String(body.draft?.version || "1.0.0");
    const label = String(body.label || "我的第一份判断");
    const issue = body.draft?.issues?.[0] || {};
    const entry = personalEntry(assetId, version, label, issue.question || "从哪开始？");
    assets.unshift(entry);
    content.set(`${assetId}@${version}`, {
      question: issue.question || "从哪开始？",
      judgment: issue.judgment || "先举一个具体例子，再给定义。",
      title: label,
    });
    writes.push("POST /v1/library/protected-create");
    await route.fulfill({ json: {
      ok: true,
      protected: true,
      target: "protected",
      asset_id: assetId,
      version,
      entry,
      slots: entry.protection.slots,
      recovery_code: code,
      last_read: entry.protection.last_read,
    }});
  });

  await page.route("**/v1/library/protected-read", async route => {
    const body = route.request().postDataJSON() as {
      asset_id: string;
      version: string;
      mode?: string;
      recovery_code?: string;
      selection?: { judgment_ids?: string[] };
    };
    if (body.recovery_code && body.recovery_code !== code) {
      await route.fulfill({ status: 400, json: {
        ok: false,
        code: "KDNA_PROTECTION_AUTHENTICATION_FAILED",
        error: "synthetic wrong code",
      }});
      return;
    }
    const asset = assets.find(item => item.asset_id === body.asset_id && item.version === body.version);
    if (!asset) {
      await route.fulfill({ status: 400, json: { ok: false, code: "KDNA_PROTECTION_FILE_MISSING", error: "synthetic missing" } });
      return;
    }
    const text = content.get(`${body.asset_id}@${body.version}`) || { question: "从哪开始？", judgment: "合成判断。", title: "个人加密资产" };
    const a = asset.asset_sha256 || `sha256:${"a".repeat(64)}`;
    const c = `sha256:${"c".repeat(64)}`;
    const e = `sha256:${"e".repeat(64)}`;
    const lastRead = { A: a, at: "2026-10-20T00:00:00Z", source: "protected_read", slot_index: 1, receipt_id: "receipt:read" };
    asset.protection.last_read = lastRead;
    const id = body.selection?.judgment_ids?.[0] || "opening";
    const tuple = {
      container: "0.6.0",
      payload_profile: "kdna.payload.judgment",
      payload_version: "0.5.1",
      read: "kdna.read/0.7.0-candidate",
    };
    const digests = { A: { observed: a }, C: { observed: c }, E: { observed: e } };
    const states = { basic_readability: "readable", interpretation: "valid", disclosure: "full" };
    const declarations = [
      {
        id: "node:asset",
        role: "asset_declaration",
        target: { kind: "asset", id: body.asset_id },
        owner: { kind: "asset", id: body.asset_id },
        value: {
          asset_id: body.asset_id,
          version: body.version,
          judgment_version: "0.5.1",
          title: text.title,
          summary: asset.summary || "加密保存的个人判断",
          languages: ["zh-CN"],
          scope: { statement: "个人加密判断资产" },
          declarations: { boundaries: { state: "none" } },
        },
      },
    ];
    const closure = [
      {
        id: `node:${id}`,
        role: "judgment",
        target: { kind: "judgment", id },
        owner: { kind: "asset", id: body.asset_id },
        value: {
          id,
          focus: text.question,
          form: "conclusion",
          answer_kind: "guidance",
          core_expression: { kind: "authored", statement: text.judgment },
          subject: { statement: text.title },
          scope: { statement: "" },
          method: { method: "criteria_comparison", components: [], bindings: [] },
          result: { value: { kind: "text", value: text.judgment } },
          boundaries: { state: "none" },
          exceptions: { state: "none" },
          misuse: { state: "none" },
        },
      },
      {
        role: "result",
        target: { kind: "judgment", id },
        owner_judgment_id: id,
        value: { value: { kind: "text", value: text.judgment } },
      },
      {
        role: "method_component",
        target: { kind: "method_component", id: `component:${id}` },
        owner_judgment_id: id,
        value: { role: "方法说明", statement: "先举例，再定义。" },
      },
    ];
    const catalog = [{ judgment_id: "opening", focus: text.question }];
    if (body.mode === "exact_selection") {
      await route.fulfill({ json: {
        ok: true,
        protected: true,
        channel: "protected",
        status: "ready",
        asset: { asset_id: body.asset_id, asset_version: body.version },
        snapshot_id: "snapshot:personal",
        selection: body.selection,
        digests,
        last_read: lastRead,
        entry: asset,
        envelope: {
          status: "ready",
          mode: "exact_selection",
          tuple,
          asset: { asset_id: body.asset_id, asset_version: body.version, judgment_version: "0.5.1" },
          digests,
          states,
          diagnostics: [],
          content: { selected: { judgment_ids: [id] }, catalog, declarations, closure },
        },
      }});
      return;
    }
    await route.fulfill({ json: {
      ok: true,
      protected: true,
      channel: "protected",
      status: "ready",
      asset: { asset_id: body.asset_id, asset_version: body.version },
      snapshot_id: "snapshot:personal",
      budget: { required_bytes: "10", actual_bytes: "10" },
      diagnostics: [],
      catalog,
      digests,
      last_read: lastRead,
      entry: asset,
      envelope: {
        status: "ready",
        mode: body.mode || "whole_asset",
        tuple,
        asset: { asset_id: body.asset_id, asset_version: body.version, judgment_version: "0.5.1" },
        digests,
        states,
        diagnostics: [],
        content: { catalog, declarations, closure },
      },
    }});
  });

  await page.route("**/v1/library/protected-revise", async route => {
    const body = route.request().postDataJSON() as {
      asset_id: string;
      base_version: string;
      recovery_code?: string;
      draft?: { version?: string; issues?: Array<{ question?: string; judgment?: string }> };
    };
    if (body.recovery_code !== code) {
      await route.fulfill({ status: 400, json: { ok: false, code: "KDNA_PROTECTION_RECOVERY_CODE_REQUIRED", error: "synthetic code required" } });
      return;
    }
    const base = assets.find(item => item.asset_id === body.asset_id && item.version === body.base_version);
    if (!base) {
      await route.fulfill({ status: 400, json: { ok: false, code: "KDNA_PROTECTION_FILE_MISSING", error: "synthetic base missing" } });
      return;
    }
    const version = String(body.draft?.version || "1.0.1");
    const issue = body.draft?.issues?.[0] || {};
    const entry = personalEntry(body.asset_id, version, base.label || "我的第一份判断", issue.question || "从哪开始？");
    assets.unshift(entry);
    content.set(`${body.asset_id}@${version}`, {
      question: issue.question || "从哪开始？",
      judgment: issue.judgment || "合成修订判断。",
      title: base.label || "我的第一份判断",
    });
    writes.push("POST /v1/library/protected-revise");
    await route.fulfill({ json: {
      ok: true,
      protected: true,
      target: "protected",
      asset_id: body.asset_id,
      base_version: body.base_version,
      version,
      entry,
      slots: entry.protection.slots,
    }});
  });

  await page.route("**/v1/library/visibility", async route => {
    const body = route.request().postDataJSON() as { asset_id: string; version: string; visibility: "visible" | "hidden" };
    const entry = assets.find(item => item.asset_id === body.asset_id && item.version === body.version);
    if (!entry) {
      await route.fulfill({ json: { ok: false, error: "synthetic missing" } });
      return;
    }
    entry.visibility = body.visibility;
    writes.push("POST /v1/library/visibility");
    await route.fulfill({ json: { ok: true, entry } });
  });

  await page.goto("/");
  await page.getByTestId("rail-mode-kdna").click();
  await page.getByTestId("kdna-journey").waitFor({ state: "visible", timeout: 10000 });
  return { assets, writes, consoleMessages };
}

async function atStep(page: Page, step: number) {
  await expect(journey(page)).toHaveAttribute("data-step", String(step));
  await expect(journey(page).getByRole("heading", { level: 1 })).toBeVisible();
}

async function choose(page: Page, step: number, id: string) {
  await atStep(page, step);
  await journey(page).getByTestId(`journey-choice-${id}`).click();
  await journey(page).getByTestId("journey-next").click();
}

async function finishJourney(page: Page) {
  await choose(page, 1, "writing");
  await choose(page, 2, "evidence");
  await choose(page, 3, "sample");
  await atStep(page, 4);
  await journey(page).getByRole("slider").press("End");
  await journey(page).getByTestId("journey-next").click();
  await choose(page, 5, "comparison");
  await choose(page, 6, "example");
  await choose(page, 7, "hurry");
  await journey(page).getByTestId("journey-input-principle").fill(principle);
  await journey(page).getByTestId("journey-next").click();
  await atStep(page, 9);
}

async function createFromGift(page: Page, info: import("@playwright/test").TestInfo, theme: string) {
  await expect(journey(page)).toContainText("体验预览 · 未加密");
  await expect(journey(page)).not.toContainText("保存在 KDNA 库中");
  await expect(journey(page).getByTestId("journey-save-personal")).toContainText("保存为个人加密资产");
  await journey(page).getByTestId("journey-save-personal").click();
  const panel = page.getByTestId("kdna-personal-save-panel");
  await expect(panel).toBeVisible();
  await expect(panel).toContainText("判断正文加密");
  await page.screenshot({ path: info.outputPath(`personal-save-boundary-${theme}.png`), animations: "disabled" });
  await panel.getByTestId("kdna-personal-submit").click();
  await expect(page.getByTestId("kdna-recovery-panel")).toBeVisible();
  await expect(page.getByTestId("kdna-recovery-verify")).toHaveAttribute("data-state", "ok");
  await page.getByTestId("kdna-recovery-saved").check();
  await page.getByTestId("kdna-recovery-confirm").click();
  await expect(page.getByTestId("kdna-personal-save-receipt")).toBeVisible();
  await expect(page.getByTestId("kdna-recovery-code")).toHaveCount(0);
}

async function assertNoCodePersisted(page: Page, mock: Mock) {
  const storage = await page.evaluate(() => {
    const rows: string[] = [];
    for (let index = 0; index < localStorage.length; index += 1) {
      const key = localStorage.key(index) || "";
      if (key.startsWith("kdnawork:kdna")) rows.push(`${key}=${localStorage.getItem(key) || ""}`);
    }
    return rows.join("\n");
  });
  expect(storage).not.toContain(code);
  expect(storage).not.toMatch(/recovery_code|wrapped_key|device_key|salt|kdf_params/i);
  expect(storage).toContain("kdnawork:kdna-personal-recovery:v1:");
  expect(storage).toContain("confirmed_at");
  expect(mock.consoleMessages.join("\n")).not.toContain(code);
  expect(mock.consoleMessages.join("\n")).not.toMatch(/recovery_code|wrapped_key|device_key|salt|kdf_params/i);
}

for (const theme of ["dark", "light"] as const) {
  test(`personal encrypted empty state (${theme})`, async ({ page }, info) => {
    await installMock(page, theme);
    await page.getByTestId("journey-later").click();
    await page.getByTestId("nav-kdna-library").click();
    await expect(page.getByTestId("kdna-personal-empty")).toBeVisible();
    await expect(page.getByRole("button", { name: "导入 .kdna 文件", exact: true })).toBeVisible();
    const protectedImport = personal(page).getByRole("button", { name: "导入加密资产", exact: true });
    await expect(protectedImport).toBeVisible();
    await page.screenshot({ path: info.outputPath(`personal-empty-${theme}.png`), animations: "disabled" });

    await protectedImport.click();
    const panel = page.getByTestId("kdna-personal-import-panel");
    await expect(panel).toHaveAttribute("data-state", "pick");
    await expect(panel.getByTestId("kdna-personal-import-pick")).toBeVisible();
    await expect(panel.getByTestId("kdna-personal-import-submit")).toHaveCount(0);
    await panel.getByTestId("kdna-personal-import-cancel").click();
    await expect(panel).toHaveCount(0);
    await expect(page.getByTestId("kdna-personal-empty")).toBeVisible();
  });

  test(`personal encrypted create/read/revise and visibility (${theme})`, async ({ page }, info) => {
    const mock = await installMock(page, theme);
    await finishJourney(page);
    await page.screenshot({ path: info.outputPath(`personal-gift-preview-${theme}.png`), animations: "disabled" });
    await createFromGift(page, info, theme);
    await page.screenshot({ path: info.outputPath(`personal-save-success-${theme}.png`), animations: "disabled" });
    await assertNoCodePersisted(page, mock);

    // The success panel must not be the only door; the linked Journey preview
    // remains a preview and now carries only a non-secret receipt.
    await page.getByTestId("kdna-personal-close").click();
    await expect(journey(page)).toBeVisible();
    await expect(journey(page)).toContainText("已另存为个人加密资产");
    await expect(journey(page).getByTestId("journey-save-personal")).toContainText("修订个人加密资产");
    const previewRaw = await page.evaluate(prefix => {
      const key = prefix + "sa-" + "d".repeat(32);
      return localStorage.getItem(key) || "";
    }, previewPrefix);
    expect(previewRaw).toContain("personalSave");
    expect(previewRaw).not.toContain(code);

    await page.getByTestId("nav-kdna-library").click();
    await expect(personal(page)).toBeVisible();
    await expect(personal(page).getByTestId("kdna-personal-row").first()).toBeVisible();
    await page.screenshot({ path: info.outputPath(`personal-section-${theme}.png`), animations: "disabled" });

    await personal(page).getByTestId("kdna-personal-open").first().click();
    await expect(page.getByTestId("kdna-personal-unlock")).toBeVisible();
    await page.screenshot({ path: info.outputPath(`personal-reader-locked-${theme}.png`), animations: "disabled" });
    await page.getByTestId("kdna-personal-device-unlock").click();
    await expect(page.getByTestId("kdna-reader-entry-judgment")).toBeVisible();
    await page.getByTestId("kdna-reader-entry-judgment").click();
    await expect(page.getByTestId("kdna-real-catalog-row").first()).toBeVisible();
    await page.getByTestId("kdna-real-catalog-row").first().click();
    await expect(page.getByTestId("kdna-real-result")).toBeVisible();
    await page.screenshot({ path: info.outputPath(`personal-reader-unlocked-${theme}.png`), animations: "disabled" });

    // Revision: the linked source draft supplies the base; the recovery code is
    // required for a two-slot asset and is never placed in storage.
    await page.getByTestId("kdna-reader-action-revise").click();
    const revisePanel = page.getByTestId("kdna-personal-save-panel");
    await expect(revisePanel).toContainText("修订个人加密资产");
    await revisePanel.getByTestId("kdna-personal-revise-code").fill(code);
    await revisePanel.getByTestId("kdna-personal-revise-submit").click();
    await expect(page.getByTestId("kdna-personal-save-receipt")).toBeVisible();
    await page.getByTestId("kdna-personal-close").click();
    await expect(page.getByTestId("kdna-real-detail")).toBeVisible();
    await assertNoCodePersisted(page, mock);

    await page.getByTestId("kdna-real-back").click();
    await expect(personal(page)).toBeVisible();
    // Latest version is shown first; the older version is retained.
    await expect(personal(page).getByTestId("kdna-personal-row").first()).toContainText("1.0.1");
    await expect(page.getByTestId("kdna-real-asset-row").filter({ hasText: "我的第一份判断" })).toHaveCount(0);
    await personal(page).getByTestId("kdna-personal-show").first().click();
    await expect(page.getByTestId("kdna-personal-visible-confirm")).toBeVisible();
    await page.getByTestId("kdna-personal-visible-confirm").click();
    await expect(personal(page).getByTestId("kdna-personal-hide").first()).toBeVisible();
    await expect(page.getByTestId("kdna-real-asset-row").filter({ hasText: "我的第一份判断" })).toBeVisible();
    await expect(mock.writes).toContain("POST /v1/library/visibility");
    await page.screenshot({ path: info.outputPath(`personal-section-visible-${theme}.png`), animations: "disabled" });
    await personal(page).getByTestId("kdna-personal-hide").first().click();
    await expect(page.getByTestId("kdna-real-asset-row").filter({ hasText: "我的第一份判断" })).toHaveCount(0);
  });
}
