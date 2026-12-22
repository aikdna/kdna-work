import { test, expect, mockCompanionReady } from "./fixtures";
import { assertSubpageChrome } from "./subpage-contract";
import { installRealLibraryMock } from "./real-library-mock";
import type { Page } from "@playwright/test";

const sample = {
  asset_id:"asset:reading-room-fixture", version:"1.0.0", title:"Reading room rules",
  judgments:[{id:"judgment:due",question:"When is a loan due?",statement:"A loan due on a closed day may be returned on the next open day."}],
};
const library = (page:Page) => page.getByTestId("kdna-real-library-section");
const row = (page:Page,title = sample.title) => library(page).getByTestId("kdna-real-asset-row").filter({hasText:title});
const reader = (page:Page) => page.getByTestId("kdna-real-reader");

async function setup(page:Page, theme = "dark") {
  await page.setViewportSize({width:1168,height:810});
  await page.addInitScript(value => {
    localStorage.setItem("openwork-language","zh");
    localStorage.setItem("openwork-theme",value);
  },theme);
  await mockCompanionReady(page);
  return installRealLibraryMock(page);
}

async function enterLibrary(page:Page) {
  await page.getByTestId("rail-mode-kdna").click();
  await expect(library(page)).toBeVisible();
}

async function openInterviewEntry(page:Page) {
  if (await page.getByTestId("kdna-step1-next").isVisible().catch(()=>false)) {
    await page.getByTestId("kdna-step1-next").click();
  }
  await expect(page.getByTestId("kdna-create-step2")).toBeVisible();
}

async function readJudgment(page:Page, question:string, statement:string) {
  await reader(page).getByTestId("kdna-reader-entry-judgment").click();
  await reader(page).getByRole("option",{name:new RegExp(question.replace(/[？?]/g,""))}).click();
  await expect(reader(page)).toContainText(statement);
}

for (const theme of ["dark","light"]) test(`Judgment Library, its sidebar and empty state fit wide and narrow windows (${theme})`, async ({page},info) => {
  await setup(page,theme);
  await page.goto("/");
  await enterLibrary(page);
  const sidebar = page.locator(".sidebar");
  await expect(sidebar.getByTestId("nav-kdna-library")).toHaveAttribute("aria-current","page");
  for (const id of ["nav-kdna-create","nav-kdna-notes","nav-kdna-insights","rail-top-phone"]) {
    await expect(sidebar.getByTestId(id)).toBeVisible();
  }
  for (const id of ["nav-goals","nav-automations","nav-connectors","nav-employees","nav-super-assistant"]) {
    await expect(sidebar.getByTestId(id)).toHaveCount(0);
  }
  await expect(library(page).getByTestId("kdna-real-empty")).toBeVisible();
  await expect(library(page).getByTestId("kdna-library-hero-shelf")).toBeVisible();
  await expect(page.getByTestId("kdna-journey")).toHaveCount(0);
  for (const width of [1168,740]) {
    await page.setViewportSize({width,height:810});
    await assertSubpageChrome(page,`Judgment Library ${theme} ${width}`,"absent","library");
    const controls = library(page).locator(".kdna-real-actions button");
    await expect(controls).toHaveCount(2);
    for (const control of await controls.all()) {
      await expect(control).toBeInViewport();
      await control.click({trial:true});
    }
    await page.screenshot({path:info.outputPath(`library-${theme}-${width}.png`),animations:"disabled"});
  }
  await page.getByTestId("nav-kdna-create").click();
  await expect(page.getByTestId("kdna-creation")).toBeVisible();
  await page.keyboard.press("Meta+b");
  await expect(page.locator(".app")).toHaveClass(/nav-collapsed/);
});

test("search, registered reading and unsent Work and creation input survive navigation", async ({page}) => {
  const model = await setup(page);
  model.put(sample);
  await page.goto("/");
  const work = page.getByTestId("composer-wrap").getByRole("textbox");
  await work.fill("保留这份还未发送的工作草稿");
  await enterLibrary(page);
  const query = library(page).getByTestId("kdna-library-search");
  await query.fill("找不到");
  await expect(library(page).getByTestId("kdna-library-no-matches")).toBeVisible();
  await query.fill("reading room");
  await row(page).click();
  await readJudgment(page,sample.judgments[0].question,sample.judgments[0].statement);
  await page.getByTestId("nav-kdna-create").click();
  await openInterviewEntry(page);
  const opening = page.getByTestId("kdna-entry-opening-input");
  await opening.fill("保留尚未提交的创作方向");
  await page.getByTestId("rail-mode-work").click();
  await expect(work).toHaveValue("保留这份还未发送的工作草稿");
  await page.getByTestId("rail-mode-kdna").click();
  await page.getByTestId("nav-kdna-create").click();
  await openInterviewEntry(page);
  await expect(opening).toHaveValue("保留尚未提交的创作方向");
  const recent = page.getByTestId("kdna-navigation").getByRole("button",{name:sample.title,exact:true});
  await recent.click();
  await expect(reader(page)).toBeVisible();
  expect(model.rawReads).toContainEqual({asset_id:sample.asset_id,version:sample.version});
});

test("encrypted and open assets stay distinct and catalogue examples do not enter Recent on sight", async ({page}) => {
  const model = await setup(page);
  model.put(sample);
  model.put({...sample,asset_id:"asset:work:encrypted",title:"合成加密资产",label:"合成加密资产",
    source:"work-protected",protected:true,requires_decryption:true,visibility:"hidden"});
  await page.goto("/");
  await enterLibrary(page);
  await expect(library(page).getByTestId("kdna-real-asset-row")).toHaveCount(2);
  await library(page).getByTestId("kdna-library-filter-encrypted").click();
  await expect(row(page,"合成加密资产")).toBeVisible();
  await expect(row(page)).toHaveCount(0);
  await expect(page.getByTestId("kdna-navigation").getByRole("button",{name:"合成加密资产",exact:true})).toHaveCount(0);
  await row(page,"合成加密资产").click();
  await expect(reader(page).getByTestId("kdna-personal-unlock")).toBeVisible();
  expect(model.rawReads).toHaveLength(0);
});

test("failed registry and document reads are visible and recover at the same coordinate", async ({page}) => {
  const model = await setup(page);
  model.put(sample);
  let registryUnavailable = true;
  let readUnavailable = true;
  await page.route(/\/v1\/library\/assets(?:\?.*)?$/, route => registryUnavailable
    ? route.fulfill({status:503,json:{ok:false,error:"synthetic unavailable"}}) : route.fallback());
  await page.route("**/v1/library/assets/*/*/raw-bytes", route => readUnavailable
    ? route.fulfill({status:503,json:{ok:false,code:"KDNA_READ_UNAVAILABLE"}}) : route.fallback());
  await page.goto("/");
  await enterLibrary(page);
  await expect(library(page).getByTestId("kdna-real-unreadable")).toBeVisible();
  await expect(library(page).getByTestId("kdna-real-empty")).toHaveCount(0);
  registryUnavailable = false;
  await library(page).getByTestId("kdna-real-refresh").click();
  await row(page).click();
  await expect(reader(page).getByTestId("kdna-reader-error")).toBeVisible();
  readUnavailable = false;
  await reader(page).getByTestId("kdna-reader-retry").click();
  await readJudgment(page,sample.judgments[0].question,sample.judgments[0].statement);
});

test("account transition clears previous reading, recent titles and unsent creation input", async ({page}) => {
  const model = await setup(page);
  model.put(sample);
  await page.goto("/");
  await enterLibrary(page);
  await row(page).click();
  await expect(reader(page)).toBeVisible();
  await page.getByTestId("nav-kdna-create").click();
  await openInterviewEntry(page);
  await page.getByTestId("kdna-entry-opening-input").fill("账户甲的创作意图");
  await page.evaluate(() => window.dispatchEvent(new Event("coworker:wall-changed")));
  await expect(page.getByTestId("app-root")).not.toHaveAttribute("aria-busy","true");
  await enterLibrary(page);
  await expect(page.getByTestId("kdna-navigation")).not.toContainText(sample.title);
  await page.getByTestId("nav-kdna-create").click();
  await openInterviewEntry(page);
  await expect(page.getByTestId("kdna-entry-opening-input")).toHaveValue("");
  await expect(reader(page)).toHaveCount(0);
});

test("registered versions filter and reopen by exact asset coordinates", async ({page}) => {
  const model = await setup(page);
  for (let i = 0; i < 31; i++) model.put({...sample,asset_id:`asset:work:registered-${i}`,title:`登记判断 ${i}`});
  model.put({...sample,asset_id:"asset:work:registered-30",title:"登记判断 30",version:"1.0.1"});
  await page.goto("/");
  await enterLibrary(page);
  await library(page).getByTestId("kdna-library-search").fill("登记判断 30");
  await expect(library(page).getByTestId("kdna-real-asset-row")).toHaveCount(1);
  await library(page).getByTestId("kdna-real-version-select").selectOption("1.0.0");
  await row(page,"登记判断 30").click();
  await readJudgment(page,sample.judgments[0].question,sample.judgments[0].statement);
  // The recent title comes from the bytes. The exact registry coordinate is kept separately.
  const assetReaderTitle = sample.title;
  await page.getByTestId("nav-kdna-create").click();
  await page.getByTestId("kdna-navigation").getByRole("button",{name:assetReaderTitle,exact:true}).click();
  await expect(reader(page)).toBeVisible();
  expect(model.rawReads).toContainEqual({asset_id:"asset:work:registered-30",version:"1.0.0"});
  expect(model.rawReads.every(read => read.asset_id === "asset:work:registered-30" && read.version === "1.0.0")).toBe(true);
});
