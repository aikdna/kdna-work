import { test, expect, openKdnaPreviewTab } from "./fixtures";
import {assertSubpageChrome} from "./subpage-contract";
import type { Page } from "@playwright/test";

// Each run owns its Playwright artifacts. The September evidence remains frozen.
const ASSET = {path:"/ws/content-review.kdna",name:"内容审核判断.kdna",relative:"content-review.kdna",size_bytes:2400};
async function setup(page: Page, opts = { assets: [ASSET], failed: false }, theme = "dark") {
  await page.addInitScript(theme => { localStorage.setItem("openwork-language","zh"); localStorage.setItem("openwork-theme",theme); },theme);
  const calls: string[] = [];
  await page.route("**/v1/kdna/**", async route => {
    const key = new URL(route.request().url()).pathname;
    calls.push(`${route.request().method()} ${key}`);
    if (key.endsWith("/assets") && opts.failed) return route.fulfill({status:503,json:{error:"unavailable"}});
    const data: Record<string, unknown> = {
      "/v1/kdna/status":{workspace:"/ws",cli:{kdna:{available:true}}},
      "/v1/kdna/assets":{assets:opts.assets},
      "/v1/kdna/lineage":{ok:true,title:"内容审核判断",summary:"发布前审视观点、证据与读者处境，帮助判断哪些内容值得保留、哪些地方还需要说明。",version:"1.0.0",creator:{name:"示例作者"}},
    };
    await route.fulfill({json:data[key] ?? {ok:false}});
  });
  await page.route("**/v1/library/**", route => route.fulfill({json:{ok:true,assets:[],facet_data:{},to_clean:[]}}));
  await page.goto("/");
  return calls;
}

const files = (page: Page) => page.getByTestId("kdna-file-collection");
async function openFiles(page: Page) {
  await page.getByTestId("kdna-home-library").click();
  await openKdnaPreviewTab(page);
  await page.getByTestId("kdna-library-view").getByRole("button", {name:"浏览本机 KDNA",exact:true}).click();
  await expect(files(page)).toBeVisible();
  await assertSubpageChrome(page, "Real file collection retains the shared page chrome", "required");
}

for (const theme of ["dark", "light"]) test(`welcome, rail order and manager examples fit wide and narrow (${theme})`, async ({ page }, info) => {
  await page.setViewportSize({width:1168,height:810});
  await setup(page,{assets:[],failed:false},theme);
  await page.getByTestId("rail-mode-kdna").click();
  await expect(page.getByTestId("kdna-welcome")).toBeVisible();
  await expect(page.getByTestId("kdna-welcome").getByRole("textbox")).toHaveCount(0);
  await expect(page.getByTestId("kdna-home-library")).toBeVisible();
  await expect(page.getByTestId("kdna-home-create")).toBeVisible();
  for (const id of ["nav-goals","nav-automations","nav-connectors","nav-employees","nav-more-tools"]) await expect(page.getByTestId(id)).toHaveCount(0);
  await expect(page.getByTestId("kdna-more-tools")).not.toHaveAttribute("open", "");
  for (const id of ["nav-super-assistant","nav-kdna-domains","nav-kdna-insights"]) await expect(page.getByTestId(id)).toBeVisible();
  const create = await page.getByTestId("nav-kdna-create").boundingBox();
  const library = await page.getByTestId("nav-kdna-library").boundingBox();
  const recent = await page.getByTestId("kdna-navigation").getByText("最近",{exact:true}).boundingBox();
  const account = await page.getByTestId("account-row").boundingBox();
  expect(create!.y).toBeLessThan(library!.y);
  expect(library!.y).toBeLessThan(recent!.y);
  expect(account!.y + account!.height).toBeGreaterThan(770);
  await page.screenshot({path:info.outputPath(`welcome-${theme}.png`),animations:"disabled"});
  await openFiles(page);
  await expect(files(page).getByRole("searchbox")).toHaveCount(0);
  await expect(files(page).getByRole("button",{name:"筛选",exact:true})).toHaveCount(0);
  await page.screenshot({path:info.outputPath(`files-empty-${theme}.png`),animations:"disabled"});
  await files(page).getByTestId("kdna-toggle-examples").click();
  await expect(files(page).getByTestId("kdna-asset-row")).toHaveCount(5);
  await assertSubpageChrome(page, `File examples ${theme}`, "required");
  const phone = await page.getByTestId("rail-top-phone").boundingBox();
  const refresh = page.getByRole("button", {name:"刷新",exact:true});
  const action = await refresh.boundingBox();
  expect(Math.abs(action!.y + action!.height / 2 - phone!.y - phone!.height / 2)).toBeLessThanOrEqual(1);
  expect(action!.y).toBeLessThan(48);
  await page.locator(".page-scroll:visible").evaluate(el => { el.scrollTop = 300; });
  expect((await refresh.boundingBox())!.y).toBe(action!.y);
  await page.locator(".page-scroll:visible").evaluate(el => { el.scrollTop = 0; });
  await page.screenshot({path:info.outputPath(`management-${theme}.png`),animations:"disabled"});
  await page.setViewportSize({width:740,height:810});
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await assertSubpageChrome(page, `File examples narrow ${theme}`, "required");
  await page.screenshot({path:info.outputPath(`management-narrow-${theme}.png`),animations:"disabled"});
  await page.getByTestId("nav-kdna-create").click();
  await expect(page.getByTestId("kdna-creation")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.keyboard.press("Meta+b");
  await expect(page.locator(".app")).toHaveClass(/nav-collapsed/);
  await expect(page.locator(".nav-reveal-btn")).toBeVisible();
});

test("real asset detail, search, recent and both drafts survive mode changes without integration writes", async ({page}, info) => {
  await page.setViewportSize({width:1168,height:810});
  const calls = await setup(page);
  const composer = page.getByTestId("composer-wrap").getByRole("textbox");
  await composer.fill("保留这份还未发送的工作草稿");
  await page.getByTestId("rail-mode-kdna").click();
  await openFiles(page);
  await expect(files(page).getByTestId("kdna-asset-row")).toHaveCount(1);
  await files(page).getByRole("searchbox").fill("找不到");
  await expect(files(page).getByTestId("kdna-asset-row")).toHaveCount(0);
  await files(page).getByRole("searchbox").fill("审核");
  await files(page).getByTestId("kdna-asset-row").getByRole("button").first().click();
  await page.getByTestId("kdna-asset-overview").locator(".kdna-file-information > summary").click();
  await expect(page.getByTestId("kdna-asset-overview").getByText("示例作者",{exact:true})).toBeVisible();
  await expect(page.getByTestId("kdna-asset-overview")).toContainText("待识别");
  await assertSubpageChrome(page, "Real file overview", "required");
  await page.screenshot({path:info.outputPath("asset-detail.png"),animations:"disabled"});
  await page.getByTestId("rail-mode-work").click();
  await expect(composer).toHaveValue("保留这份还未发送的工作草稿");
  await page.getByTestId("rail-mode-kdna").click();
  await expect(page.getByTestId("kdna-asset-overview")).toContainText("内容审核判断");
  await page.getByRole("button",{name:"返回文件列表"}).click();
  await expect(files(page).getByRole("searchbox")).toHaveValue("审核");
  await page.getByTestId("nav-kdna-create").click();
  await page.getByTestId("kdna-start-personal").click();
  const creationComposer = page.getByTestId("kdna-intent-composer");
  const intent = creationComposer.getByRole("textbox");
  await intent.fill("整理什么时候必须保留解释的判断标准");
  await page.getByTestId("kdna-manage").click();
  await page.getByTestId("rail-mode-work").click();
  await expect(composer).toHaveValue("保留这份还未发送的工作草稿");
  await page.getByTestId("rail-mode-kdna").click();
  await page.getByTestId("nav-kdna-create").click();
  await page.getByTestId("kdna-start-personal").click();
  await expect(intent).toHaveValue("整理什么时候必须保留解释的判断标准");
  await creationComposer.getByRole("button", {name:"发送",exact:true}).click();
  const studio = page.locator('[data-testid="kdna-studio"]:visible');
  await expect(studio.getByTestId("kdna-pending-research")).toBeVisible();
  await expect(studio).toContainText("整理什么时候必须保留解释的判断标准");
  await expect(studio.getByTestId("kdna-current-issue")).toHaveCount(0);
  await assertSubpageChrome(page, "A retained creation stays pending without a model", "required");
  await page.screenshot({path:info.outputPath("creation.png"),animations:"disabled"});
  await page.getByTestId("kdna-manage").click();
  await page.getByTestId("kdna-library-filter-draft").click();
  await page.getByRole("button", {name:"阅读 整理什么时候必须保留解释的判断标准",exact:true}).click();
  await expect(studio.getByTestId("kdna-pending-research")).toBeVisible();
  await expect(studio).toContainText("整理什么时候必须保留解释的判断标准");
  await page.getByTestId("kdna-navigation").getByRole("button",{name:"内容审核判断",exact:true}).click();
  await expect(page.getByTestId("kdna-asset-overview")).toBeVisible();
  expect(calls.filter(k => ! ["GET /v1/kdna/assets","GET /v1/kdna/status","POST /v1/kdna/lineage","GET /v1/kdna/activation","GET /v1/kdna/subagents","GET /v1/kdna/domains"].includes(k))).toEqual([]);
  await expect(page.locator(".kdna-workspace-host .page-drag-strip")).toHaveCount(1);
});

test("location and access are independent; fictitious examples never enter Recent or authorize", async ({page}) => {
  const calls = await setup(page);
  await page.getByTestId("rail-mode-kdna").click();
  await openFiles(page);
  await files(page).getByTestId("kdna-toggle-examples").click();
  await files(page).getByRole("button",{name:"筛选",exact:true}).click();
  await files(page).getByLabel("访问方式",{exact:true}).selectOption("public");
  await expect(files(page).getByTestId("kdna-asset-row")).toHaveCount(2);
  await files(page).getByRole("button",{name:"远程授权"}).click();
  await expect(files(page).getByTestId("kdna-asset-row")).toHaveCount(1);
  await files(page).getByLabel("访问方式",{exact:true}).selectOption("all");
  await files(page).getByLabel("领域",{exact:true}).selectOption("design");
  await expect(files(page).getByTestId("kdna-asset-row")).toHaveCount(1);
  await files(page).getByTestId("kdna-asset-row").getByRole("button").first().click();
  await expect(page.getByTestId("kdna-detail")).toContainText("界面示例");
  await expect(page.getByTestId("kdna-navigation")).toContainText("打开的 KDNA 会出现在这里");
  await expect(page.locator('input[type="password"]')).toHaveCount(0);
  await page.getByRole("button", {name:"返回文件列表",exact:true}).click();
  await files(page).getByTestId("kdna-toggle-examples").click();
  await expect(files(page).getByTestId("kdna-design-notice")).toHaveCount(0);
  await expect(files(page).getByTestId("kdna-asset-row")).toHaveCount(1);
  await files(page).getByRole("button",{name:"筛选",exact:true}).click();
  await files(page).getByRole("button",{name:"远程授权"}).click();
  await expect(page.getByTestId("kdna-manager-empty")).toContainText("尚未连接远程服务");
  expect(calls.filter(k => ! ["GET /v1/kdna/assets","GET /v1/kdna/status","GET /v1/kdna/activation","GET /v1/kdna/subagents","GET /v1/kdna/domains"].includes(k))).toEqual([]);
});

test("failed and partial reads are not an empty library; retry recovers", async ({page}) => {
  const opts = {assets:[ASSET],failed:true};
  await setup(page,opts);
  await page.getByTestId("rail-mode-kdna").click();
  await openFiles(page);
  await expect(page.getByTestId("kdna-collection-error")).toBeVisible();
  await expect(page.getByTestId("kdna-manager-empty")).toHaveCount(0);
  opts.failed=false;
  await page.route("**/v1/library/**",route => route.fulfill({status:503,json:{error:"unavailable"}}));
  await page.getByTestId("kdna-collection-error-retry").click();
  await expect(files(page).getByTestId("kdna-asset-row")).toHaveCount(1);
  await expect(page.getByTestId("kdna-collection-error")).toContainText("已登记资产");
  await files(page).getByRole("button",{name:"筛选",exact:true}).click();
  await files(page).getByLabel("领域",{exact:true}).selectOption("research");
  await files(page).getByRole("button",{name:/^筛选/}).click();
  await expect(files(page).getByTestId("kdna-asset-row")).toHaveCount(0);
  await files(page).getByRole("button",{name:"清除筛选",exact:true}).click();
  await expect(files(page).getByTestId("kdna-asset-row")).toHaveCount(1);
});

test("account transition clears current asset, creation input and Recent", async ({page}) => {
  await setup(page);
  await page.getByTestId("rail-mode-kdna").click();
  await openFiles(page);
  await files(page).getByTestId("kdna-asset-row").getByRole("button").first().click();
  await expect(page.getByTestId("kdna-navigation")).toContainText("内容审核判断");
  await page.getByTestId("nav-kdna-create").click();
  await page.getByTestId("kdna-start-personal").click();
  await page.getByTestId("kdna-intent-composer").getByRole("textbox").fill("账户甲的创作意图");
  await page.evaluate(() => window.dispatchEvent(new Event("coworker:wall-changed")));
  await page.getByTestId("rail-mode-kdna").click();
  await expect(page.getByTestId("kdna-welcome")).toBeVisible();
  await expect(page.getByTestId("kdna-navigation")).not.toContainText("内容审核判断");
  await page.getByTestId("nav-kdna-create").click();
  await page.getByTestId("kdna-start-personal").click();
  await expect(page.getByTestId("kdna-intent-composer").getByRole("textbox")).toHaveValue("");
  await expect(page.getByTestId("kdna-asset-overview")).toHaveCount(0);
});

test("registered assets page locally, open by catalog identity and reopen without treating IDs as paths", async ({page}) => {
  const calls = await setup(page,{assets:[],failed:false});
  await page.route("**/v1/library/**",route => route.fulfill({json:{ok:true,assets:Array.from({length:31},(_,i) => ({asset_id:`asset-${i}`,version:"1.0.0",title:`登记判断 ${i}`,summary:"合成登记记录",domain:"research"}))}}));
  await page.getByTestId("rail-mode-kdna").click();
  await openFiles(page);
  await expect(files(page).getByTestId("kdna-asset-row")).toHaveCount(30);
  await files(page).getByRole("button",{name:"下一页",exact:true}).click();
  await expect(files(page).getByTestId("kdna-asset-row")).toHaveCount(1);
  await files(page).getByTestId("kdna-asset-row").getByRole("button").first().click();
  await expect(page.getByRole("heading", {name:"登记判断 30",level:1,exact:true})).toBeVisible();
  await assertSubpageChrome(page,"Registered asset keeps its identity in the title bar","required");
  await page.getByTestId("nav-kdna-create").click();
  await page.getByTestId("kdna-navigation").getByRole("button",{name:"登记判断 30",exact:true}).click();
  await expect(page.getByRole("heading", {name:"登记判断 30",level:1,exact:true})).toBeVisible();
  await assertSubpageChrome(page,"Registered asset keeps its identity in the title bar","required");
  expect(calls.filter(k => k.startsWith("POST"))).toEqual([]);
});
