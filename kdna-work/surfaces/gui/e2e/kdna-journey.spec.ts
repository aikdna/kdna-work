import {test, expect, openKdnaPreviewTab} from "./fixtures";
import type {Page, TestInfo} from "@playwright/test";
import {installRealLibraryMock} from "./real-library-mock";

test.use({firstKdnaVisit:true});

const previewPrefix = "kdnawork:kdna-exploration-preview:";
const identity = {id:"sa-" + "d".repeat(32),name:"探索验收助手",created_at:1,updated_at:1};
const principle = "给第一次接触课程的新手解释时，先举一个具体例子，再给定义。";
const journey = (page: Page) => page.getByTestId("kdna-journey");
const studio = (page: Page) => page.locator('[data-testid="kdna-studio"]:visible');

async function setup(page: Page, account = false, theme: "dark" | "light" = "dark") {
  await page.setViewportSize({width:1200,height:810});
  await page.addInitScript(value => {
    localStorage.setItem("openwork-language", "zh");
    localStorage.setItem("openwork-theme", value);
  }, theme);
  // Persistence is bound to the assistant identity, not a fabricated wall user.
  await page.route("**/v1/super-assistant", route => route.fulfill({json:{
    ok:true,authenticated:account,identity:account ? identity : null,
    context:account ? "synthetic-journey-context" : null,capabilities:{conversation:false},
  }}));
  const writes: string[] = [];
  await page.route("**/v1/kdna/**", async route => {
    const request = route.request(), pathname = new URL(request.url()).pathname;
    if (request.method() !== "GET") writes.push(`${request.method()} ${pathname}`);
    const replies: Record<string, unknown> = {
      "/v1/kdna/assets":{assets:[]},
      "/v1/kdna/status":{workspace:"/synthetic/journey",cli:{kdna:{available:true}}},
      "/v1/kdna/activation":{active:null},
      "/v1/kdna/subagents":{subagents:[]},
    };
    await route.fulfill({json:replies[pathname] ?? {ok:false}});
  });
  await page.route("**/v1/library/**", async route => {
    if (route.request().method() !== "GET") writes.push(`${route.request().method()} ${new URL(route.request().url()).pathname}`);
    await route.fulfill({json:{ok:true,assets:[],facet_data:{},to_clean:[]}});
  });
  await page.goto("/");
  await page.getByTestId("rail-mode-kdna").click();
  await atStep(page, 1);
  return writes;
}

async function atStep(page: Page, step: number) {
  await expect(journey(page)).toHaveAttribute("data-step", String(step));
  await expect(journey(page)).toHaveAttribute("role", "region");
  await expect(journey(page).getByRole("heading", {level:1})).toBeVisible();
  await expect(journey(page).locator(".kdna-journey-illustration")).toBeVisible();
}

async function choose(page: Page, step: number, id: string) {
  await atStep(page, step);
  await journey(page).getByTestId(`journey-choice-${id}`).click();
  await expect(journey(page).getByTestId(`journey-choice-${id}`)).toHaveAttribute("aria-pressed", "true");
  await journey(page).getByTestId("journey-next").click();
  await atStep(page, step + 1);
}

async function firstThree(page: Page) {
  await choose(page, 1, "writing");
  await choose(page, 2, "evidence");
  await choose(page, 3, "sample");
}

async function finishFromSlider(page: Page) {
  await atStep(page, 4);
  await journey(page).getByRole("slider").press("End");
  await expect(journey(page).getByRole("slider")).toHaveValue("3");
  await journey(page).getByTestId("journey-next").click();
  await choose(page, 5, "comparison");
  await choose(page, 6, "example");
  await choose(page, 7, "hurry");
  await journey(page).getByTestId("journey-input-principle").fill(principle);
  await journey(page).getByTestId("journey-next").click();
  await atStep(page, 9);
}

test("the nine-page journey opens a gift directly from explicit answers", async ({page}) => {
  const writes = await setup(page);
  await firstThree(page);
  await finishFromSlider(page);
  await expect(journey(page)).toContainText("6 条判断");
  await expect(journey(page)).toContainText("这份预览保留在当前窗口");
  await expect(journey(page).getByRole("button", {name:/确认|审阅/})).toHaveCount(0);
  await expect(journey(page).getByTestId("journey-next")).toHaveCount(0);
  await journey(page).getByTestId("journey-open-gift").click();
  const reader = page.getByTestId("kdna-reader-view");
  await expect(reader).toHaveAttribute("data-version", "0.1");
  await expect(reader.getByTestId("kdna-library-issue")).toHaveCount(6);
  await expect(reader).toContainText(principle);
  const directions = reader.getByTestId("kdna-library-issue").filter({hasText:"方向未定时，先探索多少种可能？"});
  await expect(directions).toContainText("先给 3 个有实质差异的方向");
  await expect(directions).toContainText("时间紧时，先给推荐方案与关键理由");
  await directions.locator("summary").click();
  await expect(directions).toContainText("引导第 4 步 · 明确选择先比较 3 个方向");
  await expect(page.getByTestId("kdna-navigation").getByRole("button").first()).toHaveAttribute("data-testid", "kdna-personal-preview");
  expect(writes).toEqual([]);
});

test("unanswered and incomplete custom choices remain blank when skipped", async ({page}) => {
  await setup(page);
  for (let step = 1; step <= 7; step++) {
    await atStep(page, step);
    await expect(journey(page).getByTestId("journey-next")).toBeDisabled();
    if ([1, 5, 7].includes(step)) {
      await journey(page).getByTestId("journey-choice-other").click();
      await expect(journey(page).getByTestId("journey-next")).toBeDisabled();
    }
    if (step === 4) {
      // A thumb drawn at two is not an answer until the user changes it.
      await expect(journey(page).getByRole("slider")).toHaveValue("2");
      await expect(journey(page).locator('.kdna-journey-range-stops [aria-pressed="true"]')).toHaveCount(0);
    }
    await journey(page).getByRole("button", {name:"暂时跳过",exact:true}).click();
  }
  await atStep(page, 8);
  await expect(journey(page).getByTestId("journey-next")).toBeDisabled();
  await journey(page).getByTestId("journey-input-principle").fill(principle);
  await journey(page).getByTestId("journey-next").click();
  await atStep(page, 9);
  await expect(journey(page)).toContainText("1 条判断");
  await journey(page).getByTestId("journey-open-gift").click();
  const reader = page.getByTestId("kdna-reader-view");
  await expect(reader.getByTestId("kdna-library-issue")).toHaveCount(1);
  await expect(reader).toContainText(principle);
  await expect(reader).toContainText("具体工作范围尚未选择");
  await expect(reader).not.toContainText("先给 2 个");
  await expect(reader).not.toContainText("先呈现关键依据与分歧");
});

test("anonymous users can postpone, switch modes and resume their actual choices", async ({page}) => {
  await setup(page);
  await journey(page).getByTestId("journey-choice-other").click();
  await journey(page).getByTestId("journey-input-customScope").fill("面向新手的课程设计");
  await journey(page).getByTestId("journey-next").click();
  await journey(page).getByTestId("journey-choice-evidence").click();
  // Exploring never hides or disables the Work/KDNA sidebar switches.
  await expect(page.locator(".sidebar")).toBeVisible();
  await page.getByTestId("rail-mode-work").click();
  await expect(journey(page)).toHaveCount(0);
  await page.getByTestId("rail-mode-kdna").click();
  await atStep(page, 2);
  await expect(journey(page).getByTestId("journey-choice-evidence")).toHaveAttribute("aria-pressed", "true");
  await journey(page).getByTestId("journey-later").click();
  await expect(journey(page)).toHaveCount(0);
  await expect(page.getByTestId("rail-mode-kdna")).toBeFocused();
  await page.getByTestId("rail-mode-work").click();
  await page.getByTestId("rail-mode-kdna").click();
  await expect(page.getByTestId("kdna-welcome")).toBeVisible();
  await page.getByTestId("kdna-journey-resume").click();
  await atStep(page, 2);
  await expect(journey(page).getByTestId("journey-choice-evidence")).toHaveAttribute("aria-pressed", "true");
  await journey(page).getByRole("button", {name:"上一步",exact:true}).click();
  await expect(journey(page).getByTestId("journey-input-customScope")).toHaveValue("面向新手的课程设计");
  await journey(page).getByTestId("journey-later").click();
  await expect(page.getByTestId("kdna-journey-resume")).toBeFocused();
  expect(await page.evaluate(prefix => Object.keys(localStorage).filter(key => key.startsWith(prefix)), previewPrefix)).toEqual([]);
});

test("a valid account resumes its saved progress after reload without seeded preview data", async ({page}) => {
  await setup(page, true);
  await choose(page, 1, "design");
  await choose(page, 2, "discovery");
  await choose(page, 3, "questions");
  await journey(page).getByRole("button", {name:"2",exact:true}).click();
  await journey(page).getByTestId("journey-next").click();
  await journey(page).getByTestId("journey-choice-other").click();
  await journey(page).getByTestId("journey-input-ownPresentation").fill("先看一页小样，再讨论需要保留的结构。");
  await journey(page).getByTestId("journey-later").click();
  await expect(page.getByTestId("rail-mode-kdna")).toBeFocused();
  await page.reload();
  await page.getByTestId("rail-mode-kdna").click();
  await page.getByTestId("kdna-journey-resume").click();
  await atStep(page, 5);
  await expect(journey(page).getByTestId("journey-choice-other")).toHaveAttribute("aria-pressed", "true");
  await expect(journey(page).getByTestId("journey-input-ownPresentation")).toHaveValue("先看一页小样，再讨论需要保留的结构。");
  await journey(page).getByRole("button", {name:"上一步",exact:true}).click();
  await expect(journey(page).getByRole("button", {name:"2",exact:true})).toHaveAttribute("aria-pressed", "true");
  expect(await page.evaluate(prefix => Object.keys(localStorage).filter(key => key.startsWith(prefix)), previewPrefix)).toEqual([previewPrefix + identity.id]);
});

test("a gift can be revised into a separate real asset without replacing its first preview version", async ({page}) => {
  const writes = await setup(page, true);
  const mocked = await installRealLibraryMock(page);
  await firstThree(page);
  await finishFromSlider(page);
  await expect(journey(page)).toContainText("这份预览已保存在本机的当前账号中");
  const firstTitle = await journey(page).getByRole("heading", {level:2}).innerText();
  await journey(page).getByTestId("journey-open-gift").click();
  const reader = page.getByTestId("kdna-reader-view");
  const documentId = await reader.getAttribute("data-document-id");
  const firstIssue = await reader.getByTestId("kdna-library-issue").first().innerText();
  await reader.getByRole("button", {name:"继续修改",exact:true}).click();
  await studio(page).getByTestId("kdna-edit-issue").click();
  const editor = studio(page).getByTestId("kdna-issue-editor");
  const revised = "给新手设计课程时，先呈现一个可操作的小练习，再解释设计依据。";
  await editor.getByLabel("你怎么看，或倾向怎么做", {exact:true}).fill(revised);
  await editor.getByRole("button", {name:"保留修改",exact:true}).click();
  await page.getByTestId("kdna-save-open").click();
  const save = studio(page).getByTestId("kdna-save-panel");
  await save.getByLabel("作品名称", {exact:true}).fill("我的课堂判断");
  if (!await save.getByLabel("版本", {exact:true}).isVisible()) await save.locator(".kdna-studio-save-options > summary").click();
  await save.getByLabel("版本", {exact:true}).fill("1.0");
  await save.getByLabel("版本说明", {exact:true}).fill("把第一条判断细化为具体课程场景。");
  await save.getByTestId("kdna-save-confirm").click();
  await expect(save.getByTestId("kdna-real-save-receipt")).toBeVisible();
  await expect(save.getByTestId("kdna-real-save-version")).toHaveText("1.0.0");
  await save.getByTestId("kdna-read-saved").click();
  const realReader = page.getByTestId("kdna-real-reader");
  await expect(realReader).toBeVisible();
  await realReader.getByTestId("kdna-real-catalog-row").first().click();
  await expect(realReader.getByTestId("kdna-real-result")).toContainText(revised);

  // The journey preview's first version is untouched in the sidebar.
  const firstEntry = page.getByTestId("kdna-navigation").getByRole("button").first();
  await expect(firstEntry).toHaveAttribute("data-testid", "kdna-personal-preview");
  await expect(firstEntry).toContainText(firstTitle);
  await firstEntry.click();
  await expect(reader).toHaveAttribute("data-document-id", documentId!);
  await expect(reader).toHaveAttribute("data-version", "0.1");
  await expect(reader.getByTestId("kdna-library-issue").first()).toHaveText(firstIssue, {useInnerText:true});
  await expect(reader).not.toContainText(revised);

  // The separate real asset survives a cold reload and remains readable.
  await page.reload();
  await page.getByTestId("rail-mode-kdna").click();
  await expect(journey(page)).toHaveCount(0);
  await expect(page.getByTestId("kdna-personal-preview")).toContainText(firstTitle);
  await page.getByTestId("kdna-home-library").click();
  const row = page.getByTestId("kdna-real-asset-row").filter({hasText:"我的课堂判断"});
  await expect(row).toBeVisible();
  await row.click();
  await expect(page.getByTestId("kdna-real-reader")).toBeVisible();
  await page.getByTestId("kdna-real-catalog-row").first().click();
  await expect(page.getByTestId("kdna-real-result")).toContainText(revised);
  expect(mocked.creates).toEqual([{asset_id:expect.any(String), title:"我的课堂判断", version:"1.0"}]);
  expect(writes).toEqual([]);
});

test("hiding the personal foundation preserves its content and can be reversed after reload", async ({page}) => {
  const writes = await setup(page, true);
  await firstThree(page);
  await finishFromSlider(page);
  const title = await journey(page).getByRole("heading", {level:2}).innerText();
  const key = previewPrefix + identity.id;
  const original = await page.evaluate(storageKey => JSON.parse(localStorage.getItem(storageKey)!).state, key);
  await journey(page).getByTestId("journey-later").click();
  await expect(page.getByTestId("rail-mode-kdna")).toBeFocused();
  await expect(page.getByTestId("kdna-personal-preview")).toContainText(title);
  await page.getByTestId("kdna-personal-preview").focus();
  await page.keyboard.press("Tab");
  await expect(page.getByTestId("kdna-personal-more")).toBeFocused();
  await page.keyboard.press("Enter");
  await page.getByRole("menuitem", {name:"从侧栏移除",exact:true}).click();
  await expect(page.getByTestId("kdna-personal-preview")).toHaveCount(0);
  await expect(page.getByTestId("kdna-personal-more")).toHaveCount(0);
  await page.getByTestId("kdna-home-library").click();
  await openKdnaPreviewTab(page);
  const personal = page.locator(`[data-testid="kdna-asset-row"][data-document-id="${original.documentId}"]`);
  await expect(personal).toHaveCount(1);
  await expect(personal).toHaveAttribute("data-version", "0.1");
  await expect(personal.getByText("个人基础", {exact:true})).toBeVisible();
  await expect(personal.getByTestId("kdna-personal-restore")).toHaveText("显示在侧栏");
  const hidden = await page.evaluate(storageKey => JSON.parse(localStorage.getItem(storageKey)!).state, key);
  expect(hidden.sidebarHidden).toBe(true);
  expect(hidden.documentId).toBe(original.documentId);
  expect(hidden.documents).toEqual(original.documents);

  await page.reload();
  await page.getByTestId("rail-mode-kdna").click();
  await expect(page.getByTestId("kdna-personal-preview")).toHaveCount(0);
  await expect(journey(page)).toHaveCount(0);
  await page.getByTestId("kdna-home-library").click();
  await openKdnaPreviewTab(page);
  await expect(personal).toHaveAttribute("data-version", "0.1");
  await expect(personal.getByText("个人基础", {exact:true})).toBeVisible();
  await personal.getByTestId("kdna-personal-restore").click();
  const firstEntry = page.getByTestId("kdna-navigation").getByRole("button").first();
  await expect(firstEntry).toHaveAttribute("data-testid", "kdna-personal-preview");
  await expect(firstEntry).toContainText(title);
  const restored = await page.evaluate(storageKey => JSON.parse(localStorage.getItem(storageKey)!).state, key);
  expect(restored.sidebarHidden ?? false).toBe(false);
  expect(restored.documentId).toBe(original.documentId);
  expect(restored.documents).toEqual(original.documents);
  await firstEntry.click();
  const reader = page.getByTestId("kdna-reader-view");
  await expect(reader).toHaveAttribute("data-document-id", original.documentId);
  await expect(reader).toHaveAttribute("data-version", "0.1");
  await expect(reader.getByTestId("kdna-library-issue")).toHaveCount(6);
  await expect(reader).toContainText(principle);
  expect(writes).toEqual([]);
});

async function capture(page: Page, info: TestInfo, name: string) {
  await page.evaluate(() => document.fonts.ready);
  await expect(page.locator(".sidebar")).toBeVisible();
  await expect(page.getByTestId("rail-mode-work")).toBeEnabled();
  await expect.poll(() => journey(page).evaluate(region => {
    const problems: string[] = [];
    const box = region.getBoundingClientRect();
    const sidebar = document.querySelector<HTMLElement>(".sidebar");
    if (!sidebar || box.left < sidebar.getBoundingClientRect().right - 1) problems.push("journey occupies the sidebar");
    if (box.right > innerWidth + 1 || box.bottom > innerHeight + 1) problems.push("journey outside viewport");
    if (document.documentElement.scrollWidth > innerWidth + 1) problems.push("document horizontal overflow");
    const body = region.querySelector<HTMLElement>(".kdna-journey-body");
    if (body && body.scrollWidth > body.clientWidth + 1) problems.push("journey horizontal overflow");
    for (const button of region.querySelectorAll<HTMLButtonElement>(".kdna-journey-header button, .kdna-journey-footer button")) {
      const rect = button.getBoundingClientRect();
      if (!rect.width || !rect.height) continue;
      if (rect.left < box.left - 1 || rect.y < -1 || rect.right > innerWidth + 1 || rect.bottom > innerHeight + 1) problems.push("navigation outside content area");
      if (rect.height < 44) problems.push("navigation target too short");
      const hit = document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2);
      if (!hit || !button.contains(hit)) problems.push("navigation occluded");
    }
    return [...new Set(problems)];
  })).toEqual([]);
  await page.screenshot({path:info.outputPath(`${name}.png`),animations:"disabled"});
}

for (const view of [
  {name:"wide-dark",theme:"dark" as const,width:1200,height:810},
  {name:"narrow-light",theme:"light" as const,width:740,height:810},
]) {
  test(`first page, slider and gift remain operable in ${view.name}`, async ({page}, info) => {
    await setup(page, false, view.theme);
    await page.setViewportSize({width:view.width,height:view.height});
    await page.emulateMedia({reducedMotion:"reduce"});
    await capture(page, info, `journey-${view.name}-first`);
    await firstThree(page);
    await journey(page).getByRole("slider").scrollIntoViewIfNeeded();
    await capture(page, info, `journey-${view.name}-slider`);
    await finishFromSlider(page);
    await journey(page).locator(".kdna-journey-gift").scrollIntoViewIfNeeded();
    await capture(page, info, `journey-${view.name}-gift`);
    await expect(page.getByTestId("kdna-navigation").getByRole("button").first()).toHaveAttribute("data-testid", "kdna-personal-preview");
    await journey(page).getByTestId("journey-later").click();
    await expect(journey(page)).toHaveCount(0);
    await expect(page.getByTestId("rail-mode-kdna")).toBeFocused();
  });
}
