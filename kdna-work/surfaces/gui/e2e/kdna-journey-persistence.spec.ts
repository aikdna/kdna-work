import {test, expect} from "./fixtures";
import type {Page} from "@playwright/test";
import {installRealLibraryMock} from "./real-library-mock";

test.use({firstKdnaVisit:true});

const identity = {id:"sa-" + "e".repeat(32),name:"保存验收助手",created_at:1,updated_at:1};
const previewKey = "kdnawork:kdna-exploration-preview:" + identity.id;
const journey = (page: Page) => page.getByTestId("kdna-journey");
const studio = (page: Page) => page.locator('[data-testid="kdna-studio"]:visible');

async function setup(page: Page, badRecord?: string) {
  await page.setViewportSize({width:1200,height:810});
  await page.addInitScript(({key, malformed}) => {
    localStorage.setItem("openwork-language", "zh");
    localStorage.setItem("openwork-theme", "dark");
    if (malformed !== undefined) localStorage.setItem(key, malformed);
  }, {key:previewKey,malformed:badRecord});
  await page.route("**/v1/super-assistant", route => route.fulfill({json:{
    ok:true,authenticated:true,identity,context:"synthetic-journey-persistence",capabilities:{conversation:false},
  }}));
  await page.route("**/v1/kdna/**", async route => {
    const replies: Record<string, unknown> = {
      "/v1/kdna/assets":{assets:[]},
      "/v1/kdna/status":{workspace:"/synthetic/journey",cli:{kdna:{available:true}}},
      "/v1/kdna/activation":{active:null},
      "/v1/kdna/subagents":{subagents:[]},
    };
    await route.fulfill({json:replies[new URL(route.request().url()).pathname] ?? {ok:false}});
  });
  await page.route("**/v1/library/**", route => route.fulfill({json:{ok:true,assets:[],facet_data:{},to_clean:[]}}));
  await page.goto("/");
  await page.getByTestId("rail-mode-kdna").click();
}

async function createGift(page: Page) {
  const choices = ["writing", "evidence", "sample", null, "comparison", "example", "hurry"];
  for (const [index, choice] of choices.entries()) {
    await expect(journey(page)).toHaveAttribute("data-step", String(index + 1));
    if (choice) await journey(page).getByTestId(`journey-choice-${choice}`).click();
    else await journey(page).getByRole("button", {name:"3",exact:true}).click();
    await journey(page).getByTestId("journey-next").click();
  }
  await expect(journey(page)).toHaveAttribute("data-step", "8");
  await journey(page).getByTestId("journey-input-principle").fill("向新手解释时，先举一个具体例子，再给定义。");
  await journey(page).getByTestId("journey-next").click();
  await expect(journey(page)).toHaveAttribute("data-step", "9");
  await expect(journey(page)).toContainText("这份预览已保存在本机的当前账号中");
}

test("a malformed account preview remains untouched and is not treated as a first visit", async ({page}) => {
  const malformed = '{"schema":1,"ownerId":"unfinished-synthetic-record"';
  await setup(page, malformed);
  const home = page.getByTestId("kdna-welcome");
  await expect(home.getByRole("status")).toHaveText("已有预览暂时无法读取，原记录没有被覆盖。");
  await expect(journey(page)).toHaveCount(0);
  await expect(page.getByTestId("kdna-journey-resume")).toHaveCount(0);
  await expect(page.getByTestId("kdna-personal-preview")).toHaveCount(0);
  expect(await page.evaluate(key => localStorage.getItem(key), previewKey)).toBe(malformed);
  await page.getByTestId("rail-mode-work").click();
  await page.getByTestId("rail-mode-kdna").click();
  await expect(home.getByRole("status")).toHaveText("已有预览暂时无法读取，原记录没有被覆盖。");
  await expect(journey(page)).toHaveCount(0);
  expect(await page.evaluate(key => localStorage.getItem(key), previewKey)).toBe(malformed);
});

test("a failed Studio save preserves the gift and retries the same real coordinate after the backend recovers", async ({page}) => {
  await setup(page);
  const mocked = await installRealLibraryMock(page);
  await createGift(page);
  const firstTitle = await journey(page).getByRole("heading", {level:2}).innerText();
  const initialRecord = await page.evaluate(key => localStorage.getItem(key), previewKey);
  expect(initialRecord).not.toBeNull();
  await journey(page).getByTestId("journey-open-gift").click();
  const reader = page.getByTestId("kdna-reader-view");
  await reader.getByRole("button", {name:"继续修改",exact:true}).click();
  await studio(page).getByTestId("kdna-edit-issue").click();
  const revised = "为新手准备课程时，第一版先给一个能动手的小练习，再说明依据。";
  const editor = studio(page).getByTestId("kdna-issue-editor");
  await editor.getByLabel("你怎么看，或倾向怎么做", {exact:true}).fill(revised);
  await editor.getByRole("button", {name:"保留修改",exact:true}).click();
  await page.getByTestId("kdna-save-open").click();
  const save = studio(page).getByTestId("kdna-save-panel");
  const title = "我的课堂判断 · 保存重试";
  await save.getByLabel("作品名称", {exact:true}).fill(title);
  if (!await save.getByLabel("版本", {exact:true}).isVisible()) await save.locator(".kdna-studio-save-options > summary").click();
  await save.getByLabel("版本", {exact:true}).fill("1.0");
  await save.getByLabel("版本说明", {exact:true}).fill("补充适用于新手课程的第一版要求。");

  mocked.setFail(true);
  await save.getByTestId("kdna-save-confirm").click();
  await expect(save.getByRole("alert")).toHaveText("原生 CLI 不可用或版本不符，未生成文件。草稿仍保留。");
  await expect(save.getByTestId("kdna-read-saved")).toHaveCount(0);
  await expect(save.getByLabel("作品名称", {exact:true})).toHaveValue(title);
  await expect(save.getByLabel("版本", {exact:true})).toHaveValue("1.0");
  await expect(page.getByTestId("kdna-personal-preview")).toContainText(firstTitle);
  expect(await page.evaluate(key => localStorage.getItem(key), previewKey)).toBe(initialRecord);
  expect(mocked.creates).toHaveLength(1);
  expect(mocked.assets).toHaveLength(0);

  // No field changes: the retry must keep the same real coordinate, not reserve a second asset.
  mocked.setFail(false);
  await save.getByTestId("kdna-save-confirm").click();
  await expect(save.getByTestId("kdna-real-save-receipt")).toBeVisible();
  await expect(save.getByTestId("kdna-real-save-version")).toHaveText("1.0.0");
  expect(mocked.creates).toHaveLength(2);
  expect(mocked.creates[1].asset_id).toBe(mocked.creates[0].asset_id);
  expect(mocked.assets).toHaveLength(1);
  expect(mocked.creates.every(call => call.title === title && call.version === "1.0")).toBe(true);

  await save.getByTestId("kdna-read-saved").click();
  const realReader = page.getByTestId("kdna-real-reader");
  await expect(realReader).toBeVisible();
  await realReader.getByTestId("kdna-real-catalog-row").first().click();
  await expect(realReader.getByTestId("kdna-real-result")).toContainText(revised);
  await page.getByTestId("kdna-real-back").click();
  await page.getByTestId("kdna-personal-preview").click();
  await expect(reader).toHaveAttribute("data-version", "0.1");
  await expect(reader.getByTestId("kdna-library-issue").first()).not.toContainText(revised);
  expect(await page.evaluate(key => localStorage.getItem(key), previewKey)).toBe(initialRecord);
});
