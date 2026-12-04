import {test, expect} from "./fixtures";
import type {Page} from "@playwright/test";
const identity = {id:"sa-" + "e".repeat(32),name:"保存验收助手",created_at:1,updated_at:1};
const previewKey = "kdnawork:kdna-exploration-preview:" + identity.id;
const journey = (page: Page) => page.getByTestId("kdna-journey");
const previewButton = (page: Page) => page.getByTestId("kdna-personal-preview");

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
  await expect(page.getByTestId("kdna-real-library-section")).toBeVisible();
}

async function createGift(page: Page) {
  await page.getByTestId("kdna-journey-resume").click();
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
  const message = page.getByTestId("kdna-journey-unreadable");
  await expect(message).toHaveText("已有预览暂时无法读取，原记录没有被覆盖。");
  await expect(journey(page)).toHaveCount(0);
  await expect(page.getByTestId("kdna-journey-resume")).toHaveCount(0);
  await expect(page.getByTestId("kdna-personal-preview")).toHaveCount(0);
  expect(await page.evaluate(key => localStorage.getItem(key), previewKey)).toBe(malformed);
  await page.getByTestId("rail-mode-work").click();
  await page.getByTestId("rail-mode-kdna").click();
  await expect(message).toHaveText("已有预览暂时无法读取，原记录没有被覆盖。");
  await expect(journey(page)).toHaveCount(0);
  expect(await page.evaluate(key => localStorage.getItem(key), previewKey)).toBe(malformed);
});

test("a failed encrypted save preserves the local preview and retries the same asset coordinate", async ({page}) => {
  await setup(page);
  const creates: Array<{ asset_id: string; label: string; draft: { version: string } }> = [];
  await page.route("**/v1/library/protected-create", async route => {
    const request = route.request().postDataJSON();
    creates.push(request);
    if (creates.length === 1) {
      await route.fulfill({json:{ok:false,code:"KDNA_CLI_UNAVAILABLE"}});
      return;
    }
    await route.fulfill({json:{
      ok:true,asset_id:request.asset_id,version:request.draft.version,recovery_code:"ABCD-EFGH-IJKL-MNOP",
      slots:[{index:1,slot:"recovery"}],
    }});
  });
  await page.route("**/v1/library/protected-read", route => route.fulfill({json:{ok:true}}));
  await createGift(page);
  const initialRecord = await page.evaluate(key => localStorage.getItem(key), previewKey);
  expect(initialRecord).not.toBeNull();
  await journey(page).getByTestId("journey-save-personal").click();
  const panel = page.getByTestId("kdna-personal-save-panel");
  const title = "我的课堂判断 · 保存重试";
  await panel.getByTestId("kdna-personal-label").fill(title);
  await panel.getByTestId("kdna-personal-submit").click();
  await expect(panel.getByRole("alert")).toHaveAttribute("data-code", "KDNA_CLI_UNAVAILABLE");
  await expect(panel.getByTestId("kdna-personal-save-receipt")).toHaveCount(0);
  await expect(panel.getByTestId("kdna-personal-label")).toHaveValue(title);
  expect(await page.evaluate(key => localStorage.getItem(key), previewKey)).toBe(initialRecord);
  expect(creates).toHaveLength(1);

  await panel.getByTestId("kdna-personal-submit").click();
  await expect(page.getByTestId("kdna-recovery-verify")).toHaveAttribute("data-state", "ok");
  await page.getByTestId("kdna-recovery-saved").check();
  await page.getByTestId("kdna-recovery-confirm").click();
  await expect(panel.getByTestId("kdna-personal-save-receipt")).toBeVisible();
  expect(creates).toHaveLength(2);
  expect(creates[1]).toEqual(creates[0]);
  await panel.getByTestId("kdna-personal-close").click();
  await journey(page).getByTestId("journey-later").click();
  await previewButton(page).click();
  await expect(page.getByTestId("kdna-reader-view")).toHaveAttribute("data-version", "0.1");
  const current = await page.evaluate(key => JSON.parse(localStorage.getItem(key)!), previewKey);
  const { personalSave, ...preview } = current.state.documents[0];
  expect(preview).toEqual(JSON.parse(initialRecord!).state.documents[0]);
  expect(personalSave).toMatchObject({asset_id:creates[0].asset_id,version:creates[0].draft.version});
});
