import { test, expect, openWorkTool } from "./fixtures";
import type { Page } from "@playwright/test";
import path from "node:path";
import fs from "node:fs/promises";

const out = process.env.KDNA_RAIL_CAPTURE || path.resolve(process.cwd(), "test-results/rail-mode-stability");
const identity = {id:"sa-" + "a".repeat(32),name:"向北 · 合成验收",created_at:1,updated_at:1};
const session = {session_id:"synthetic-assistant",title:"合成助手会话",workspace:"",agent:"cowork",model:"synthetic",mode:"interactive",messages:2,updated_at:null,assistant_id:identity.id};
async function setup(page: Page, theme: string) {
  await page.addInitScript(theme => {
    localStorage.setItem("openwork-language","zh");localStorage.setItem("openwork-theme",theme);
  },theme);
  await page.route("**/v1/super-assistant",route => route.fulfill({json:{ok:true,authenticated:true,identity,context:"synthetic-layout-context",capabilities:{conversation:true,memory:false,judgment:false,learning:false}}}));
  await page.route("**/v1/super-assistant/sessions",route => route.fulfill({json:{ok:true,sessions:[session]}}));
  await page.route(`**/v1/sessions/${session.session_id}/messages`,route => route.fulfill({
    json:{messages:[{role:"user",content:"合成对话请求"},{role:"assistant",content:"合成对话结果"}]},
  }));
  await page.route("**/v1/super-assistant/conversation",route => route.fulfill({json:{ok:true,session_id:session.session_id,workspace:""}}));
  await page.route("**/v1/super-assistant/workspace",route => route.fulfill({json:{ok:true,entries:[]}}));
  await page.route("**/v1/sessions",route => route.fulfill({json:{sessions:[{...session,attention:2},{...session,session_id:"assistant-old-pinned",title:"助手旧置顶",pinned:true},{...session,session_id:"ordinary-control",assistant_id:null,title:"普通工作讨论",messages:2,updated_at:"2026-12-04T01:00:00Z"}]}}));
  await page.goto("/");
  await expect(page.locator(".sidebar").getByText("合成助手会话",{exact:true})).toHaveCount(0);
  await expect(page.locator(".sidebar").getByText("助手旧置顶",{exact:true})).toHaveCount(0);
  await expect(page.locator(".sidebar").getByText("普通工作讨论",{exact:true})).toBeVisible();
  // Hidden assistant rows must still contribute to the global attention indicator.
  await expect(page.getByTestId("rail-top-notify").locator("span[aria-hidden]")).toHaveCount(1);
  const assistant = page.getByTestId("nav-super-assistant");
  await expect(page.locator('[data-testid="nav-more-tools"][open]')).toHaveCount(0);
  await expect(assistant).toBeVisible();
  await expect(assistant).toContainText(identity.name);
  await assistant.click();
  await expect(assistant).toHaveAttribute("aria-current","page");
  await expect(page.locator('[data-testid="nav-more-tools"][open]')).toHaveCount(0);
  await expect(page.getByTestId("nav-more-tools-dot")).toHaveCount(0);
  await expect(page.getByTestId("assistant-card-toggle")).toBeVisible();
  await expect(page.getByTestId("app-root")).toHaveAttribute("data-session", session.session_id);
}
async function metrics(page: Page) {
  await page.mouse.move(600,600);
  return page.evaluate(() => {
    const read=(selector:string) => {
      const el=document.querySelector(selector)!;
      const b=el.getBoundingClientRect(),c=getComputedStyle(el);
      return {x:b.x,y:b.y,width:b.width,height:b.height,background:c.backgroundColor,shadow:c.boxShadow,fontSize:c.fontSize,fontWeight:c.fontWeight};
    };
    return {
      tools:read('[data-testid="rail-top-tools"]'), switcher:read('[data-testid="rail-mode-switch"]'),
      account:read('[data-testid="account-row"]'),
    };
  });
}
for (const theme of ["dark","light"]) test(`fixed chrome stays stable across assistant Work and KDNA (${theme})`, async ({page}) => {
  await page.setViewportSize({width:1200,height:810});
  await setup(page,theme);
  await expect(page.getByTestId("assistant-conversation-identity")).toHaveCount(0);
  const work=await metrics(page);
  await expect(page.getByTestId("rail-new-task")).toHaveCSS("background-color","rgba(0, 0, 0, 0)");
  await page.screenshot({path:path.join(out,`work-${theme}.png`),animations:"disabled"});
  await page.getByTestId("rail-mode-kdna").click();
  await expect(page.getByTestId("kdna-real-library-section")).toBeVisible();
  await expect(page.getByTestId("nav-more-tools")).toHaveCount(0);
  await expect(page.getByTestId("nav-super-assistant")).toHaveCount(0);
  await expect(page.getByTestId("nav-kdna-library")).toHaveAttribute("aria-current","page");
  const kdna=await metrics(page);
  expect(kdna).toEqual(work);
  await page.screenshot({path:path.join(out,`kdna-${theme}.png`),animations:"disabled"});
  // In a narrower window, the same fixed coordinates remain stable too.
  await page.setViewportSize({width:740,height:700});
  const narrowKdna=await metrics(page);
  await page.getByTestId("rail-mode-work").click();
  const narrowWork=await metrics(page);
  expect(narrowWork).toEqual(narrowKdna);
  await page.getByTestId("nav-super-assistant").click();
  await expect(page.getByTestId("assistant-card-toggle")).toBeVisible();
  await expect(page.getByTestId("app-root")).toHaveAttribute("data-session", session.session_id);
  await expect(page.locator('[data-testid="nav-more-tools"][open]')).toHaveCount(0);
  await page.getByTestId("assistant-more").click();
  await expect(page.locator(".assistant-panel-heading h2")).toHaveText("偏好设置");
  await page.locator(".assistant-panel-heading").getByRole("button",{name:"关闭",exact:true}).click();
  await expect(page.getByTestId("assistant-card-toggle")).toBeVisible();
  await expect(page.getByTestId("assistant-conversation-identity")).toHaveCount(0);
  await expect(page.locator('.sidebar [aria-current="page"]')).toHaveCount(1);
  await expect(page.getByTestId("nav-super-assistant")).toHaveAttribute("aria-current","page");
  await page.locator(".sidebar").getByText("普通工作讨论",{exact:true}).click();
  await expect(page.getByTestId("nav-super-assistant")).not.toHaveAttribute("aria-current","page");
  await expect(page.locator('.sidebar [aria-current="page"]')).toContainText("普通工作讨论");
  await openWorkTool(page, "nav-employees");
  await expect(page.locator('.sidebar [aria-current="page"]')).toHaveCount(0);
  await page.mouse.move(650,650);
  await expect(page.getByTestId("rail-new-task")).toHaveCSS("background-color","rgba(0, 0, 0, 0)");
  await page.getByTestId("rail-new-task").click();
  await expect(page.getByTestId("rail-new-task")).toHaveAttribute("aria-current","page");
  await expect(page.getByTestId("nav-super-assistant")).not.toHaveAttribute("aria-current","page");
  await expect(page.locator('.sidebar [aria-current="page"]')).toHaveCount(1);
  if (await page.getByTestId("nav-more-tools").getAttribute("open") !== null) await page.getByTestId("nav-more-tools-summary").click();
  await expect(page.getByTestId("nav-audit")).toBeHidden();
  await page.getByTestId("nav-more-tools-summary").click();
  await expect(page.getByTestId("nav-audit")).toBeVisible();
  await fs.mkdir(out,{recursive:true});
  await fs.writeFile(path.join(out,`geometry-${theme}.json`),JSON.stringify({work,kdna,narrowWork,narrowKdna},null,2));
});
