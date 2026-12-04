import {test, expect, openKdnaPreviewTab} from "./fixtures";
import {assertSubpageChrome} from "./subpage-contract";
import type {Locator, Page} from "@playwright/test";

async function setup(page:Page, theme:"light"|"dark"="dark") {
  await page.setViewportSize({width:1200,height:810});
  await page.addInitScript(value=>{localStorage.setItem("openwork-language","zh");localStorage.setItem("openwork-theme",value);},theme);
  const writes:string[]=[];
  const domains:Record<string,unknown>[]=[];
  await page.route("**/v1/kdna/**",async route=>{
    if(route.request().method()!=="GET") writes.push(route.request().method());
    await route.fulfill({json:{assets:[],subagents:[],active:null}});
  });
  await page.route("**/v1/kdna/domains**",async route=>{
    const method=route.request().method().toUpperCase();
    const pathname=new URL(route.request().url()).pathname;
    if(method==="GET" && pathname.endsWith("/v1/kdna/domains")) {
      await route.fulfill({json:{ok:true,domains:[...domains]}});
      return;
    }
    if(method==="POST" && pathname.endsWith("/v1/kdna/domains")) {
      const body=(route.request().postDataJSON()||{}) as Record<string,unknown>;
      const created={...body,id:typeof body.id==="string"&&body.id?body.id:`domain-e2e-${domains.length+1}`};
      domains.push(created);
      await route.fulfill({json:{ok:true,domain:created,domains:[...domains]}});
      return;
    }
    const assetsMatch=pathname.match(/\/v1\/kdna\/domains\/([^/]+)\/assets$/);
    if(method==="POST" && assetsMatch) {
      const id=decodeURIComponent(assetsMatch[1]);
      const body=(route.request().postDataJSON()||{}) as {asset_ids?:string[];replace?:boolean};
      const idx=domains.findIndex(d=>d.id===id);
      if(idx>=0) {
        const existing=Array.isArray(domains[idx].assetIds)?(domains[idx].assetIds as string[]):[];
        const nextIds=body.replace?[...(body.asset_ids||[])]:Array.from(new Set([...existing,...(body.asset_ids||[])]));
        domains[idx]={...domains[idx],assetIds:nextIds};
      }
      await route.fulfill({json:{ok:true,domain:domains[idx],domains:[...domains]}});
      return;
    }
    const idMatch=pathname.match(/\/v1\/kdna\/domains\/([^/]+)$/);
    if(idMatch) {
      const id=decodeURIComponent(idMatch[1]);
      const idx=domains.findIndex(d=>d.id===id);
      if(method==="PUT") {
        const body=(route.request().postDataJSON()||{}) as Record<string,unknown>;
        if(idx>=0) domains[idx]={...domains[idx],...body,id};
        await route.fulfill({json:{ok:true,domain:domains[idx],domains:[...domains]}});
        return;
      }
      if(method==="DELETE") {
        if(idx>=0) domains.splice(idx,1);
        await route.fulfill({json:{ok:true,deleted_id:id,domains:[...domains]}});
        return;
      }
    }
    await route.fulfill({json:{ok:true,domains:[...domains]}});
  });
  await page.goto("/"); await page.getByTestId("rail-mode-kdna").click();
  return writes;
}

test("judgment insights review existing candidates without interrupting Work or saving changes", async ({page}) => {
  const writes = await setup(page);
  await page.route("**/v1/soul/**", route => {
    if (route.request().method() !== "GET") writes.push(route.request().method());
    return route.fulfill({json:{ok:true,initialized:true,candidates:[{
      id:"soul-test-candidate",status:"pending",proposed_question:"如何处理未经证实的说法？",
      proposed_statement:"证据还不足时，明确写下哪些地方需要核对。",source_quote:"把待核实的地方写出来。",
    }]}});
  });
  await page.route("**/v1/kdna/feedback/proposals?status=draft_proposal", route => route.fulfill({json:{ok:true,proposals:[{
    proposal_id:"review-test-draft",status:"draft_proposal",mode:"revise_existing",language:"zh",
    k14_requires_user_confirmation:true,persisted_to_kdna:false,
    target:{asset_id:"writing-test",asset_title:"写作规范",base_version:"1.0.0",target_version:"1.0.1",judgment_id:"opening",protected:false},
    provenance:{task_id:"writing-task",turn_id:"writing-turn",recorded_at:"2026-12-04T00:00:00Z",feedback_text:"课程开头先放一个练习。"},
    draft:{title:"写作规范",version:"1.0.1",question:"课程如何开场？",judgment:"课程开头先放一个练习。",form:"rule",answer_kind:"guidance"},
    diff:[],conflicts:[],
  }]}}));

  await page.getByTestId("nav-kdna-insights").click();
  const insights = page.getByTestId("kdna-judgment-insights");
  await expect(page.getByRole("heading",{level:1,name:"判断洞察"})).toBeVisible();
  await expect(insights.getByText("如何处理未经证实的说法？",{exact:true})).toBeVisible();
  await expect(insights.getByText(/把待核实的地方写出来。/)).toBeVisible();
  await insights.getByRole("button",{name:"判断文件",exact:true}).click();
  await insights.getByRole("button",{name:/课程如何开场.*写作规范/}).click();
  const review = page.getByTestId("kdna-feedback-sheet");
  await expect(review.getByTestId("kdna-feedback-provenance")).toContainText("课程开头先放一个练习。");
  await review.getByTestId("kdna-feedback-close").click();
  await page.getByTestId("rail-mode-work").click();
  await expect(page.getByTestId("nav-kdna-insights")).toHaveCount(0);
  await expect(page.getByText(/发现.*灵魂候选议题/)).toHaveCount(0);
  expect(writes).toEqual([]);
});

for(const theme of ["light","dark"] as const) test(`KDNA menu owns its page and retains creation input (${theme})`,async({page},info)=>{
  const writes=await setup(page,theme);
  await page.getByTestId("nav-kdna-create").click();
  await page.getByTestId("kdna-start-personal").click();
  await page.getByTestId("kdna-intent-composer").getByRole("textbox").fill("保留这段尚未提交的判断方向");
  for(const [id,title] of [["domains","领域管理"],["insights","助手洞察"],["library","KDNA 库"]] as const) {
    await page.getByTestId(`nav-kdna-${id}`).click();
    if(id==="library") await openKdnaPreviewTab(page);
    await expect(page.getByRole("heading",{level:1,name:title,exact:true})).toBeVisible();
    await expect(page.locator('.sidebar [aria-current="page"]')).toHaveCount(1);
    await expect(page.getByTestId(`nav-kdna-${id}`)).toHaveAttribute("aria-current","page");
    await assertSubpageChrome(page,`KDNA ${id} ${theme}`,"required");
    await page.screenshot({path:info.outputPath(`kdna-${id}-${theme}.png`),animations:"disabled"});
  }
  await page.getByTestId("nav-kdna-create").click();
  await page.getByTestId("kdna-start-personal").click();
  await expect(page.getByTestId("kdna-intent-composer").getByRole("textbox")).toHaveValue("保留这段尚未提交的判断方向");
  await page.setViewportSize({width:740,height:680});
  const introStyles:unknown[]=[];
  for(const id of ["create","domains","insights","library"] as const){
    await page.getByTestId(`nav-kdna-${id}`).click();
    if(id==="library") await openKdnaPreviewTab(page);
    await expect(page.getByTestId(`nav-kdna-${id}`)).toHaveAttribute("aria-current","page");
    await expect(page.getByRole("heading",{level:1,name: id === "create" ? "创建 KDNA" : id === "domains" ? "领域管理" : id === "insights" ? "助手洞察" : "KDNA 库",exact:true})).toBeVisible();
    await assertSubpageChrome(page,`KDNA ${id} narrow ${theme}`,"required");
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    introStyles.push(await page.locator('.kdna-page-intro:visible').evaluate(element => {
      const title=getComputedStyle(element.querySelector('.kdna-page-intro-title')!);
      const body=getComputedStyle(element.querySelector('.kdna-page-intro-description')!);
      const image=element.querySelector('.kdna-page-intro-illustration')!.getBoundingClientRect();
      return {title:[title.fontSize,title.fontWeight,title.lineHeight],body:[body.fontSize,body.lineHeight],image:[image.width,image.height]};
    }));
    await page.screenshot({path:info.outputPath(`kdna-${id}-narrow-${theme}.png`),animations:"disabled"});
  }
  expect(introStyles.slice(1),"all four narrow introductions share the creation page typography and illustration scale").toEqual([introStyles[0],introStyles[0],introStyles[0]]);
  await page.keyboard.press("Meta+b");
  await expect(page.locator(".app")).toHaveClass(/nav-collapsed/);
  await page.mouse.move(650,600);
  await assertSubpageChrome(page,`KDNA library collapsed ${theme}`,"required");
  await page.getByRole("button",{name:"返回 KDNA 首页",exact:true}).click();
  await expect(page.getByTestId("kdna-welcome")).toBeVisible();
  await page.keyboard.press("Meta+b");
  await expect(page.locator(".app")).not.toHaveClass(/nav-collapsed/);
  expect(writes).toEqual([]);
});

test("insight edits survive navigation and produce only an explicit example draft",async({page})=>{
  const writes=await setup(page);
  await page.getByTestId("nav-kdna-create").click();
  await page.getByTestId("kdna-start-personal").click();
  const composer=page.getByTestId("kdna-intent-composer");
  await composer.getByRole("textbox").fill("真实空白草稿：我的学习方向");
  await composer.getByRole("button",{name:"发送",exact:true}).click();
  await page.getByTestId("nav-kdna-insights").click();
  await expect(page.getByTestId("insights-intro")).toBeVisible();
  await page.getByTestId("insights-generate").click();
  await expect(page.getByTestId("insights-setup")).toBeVisible();
  await assertSubpageChrome(page,"Insight generation setup owns its return path","required");
  await expect(page.getByTestId("insights-run-generation")).toBeDisabled();
  await page.getByTestId("insights-show-examples").click();
  const record=page.getByTestId("insight-handoff");
  await record.getByTestId("insight-toggle-handoff").click();
  await record.getByRole("button",{name:"修改这段理解",exact:true}).click();
  const field=record.locator('textarea[name="judgment"]');
  const judgment="先说明需要决定的问题，同时保留会影响决定的背景。";
  await field.fill(judgment);
  await page.getByTestId("nav-kdna-library").click();
  await page.getByTestId("nav-kdna-insights").click();
  await expect(field).toHaveValue(judgment);
  await record.getByRole("button",{name:"保留这次编辑",exact:true}).click();
  await record.getByRole("button",{name:"整理成示例草稿",exact:true}).click();
  await expect(record.locator('select[name="draft-destination"] option')).toHaveCount(1);
  await record.getByRole("button",{name:"打开示例草稿",exact:true}).click();
  await expect(page.locator('[data-testid="kdna-studio"]:visible')).toContainText(judgment);
  await page.getByTestId("nav-kdna-library").click();
  await openKdnaPreviewTab(page);
  const original=page.getByTestId("kdna-library-item").filter({hasText:"真实空白草稿：我的学习方向"});
  await expect(original).toContainText("0 条内容");
  expect(writes).toEqual([]);
});

test("domain sources feed creation and removing a domain preserves its document",async({page})=>{
  const writes=await setup(page);
  await page.getByTestId("nav-kdna-domains").click();
  await page.getByRole("button",{name:"新建领域",exact:true}).click();
  await page.locator('input[name="domain-name"]').fill("清楚表达");
  await page.locator('textarea[name="domain-focus"]').fill("给初学者解释复杂问题");
  await page.getByRole("button",{name:/补充资料和已有 KDNA/}).click();
  await page.getByRole("button",{name:"添加资料位置",exact:true}).click();
  await page.getByLabel("资料名称",{exact:true}).fill("示例写作笔记");
  await page.getByLabel("位置",{exact:true}).fill("/synthetic/writing-notes");
  await page.getByTestId("nav-kdna-insights").click();
  await page.getByTestId("nav-kdna-domains").click();
  await expect(page.locator('input[name="domain-name"]')).toHaveValue("清楚表达");
  await page.getByRole("button",{name:"保存领域",exact:true}).click();
  await assertSubpageChrome(page,"domain detail retains its navigation owner","required");
  await page.getByRole("button",{name:"从这个问题创建 KDNA",exact:true}).click();
  await expect(page.getByTestId("kdna-creation-domain")).toContainText("清楚表达");
  await expect(page.getByTestId("kdna-intent-composer").getByRole("textbox")).toHaveValue("给初学者解释复杂问题");
  await page.getByTestId("kdna-intent-composer").getByRole("textbox").fill("我的未发送输入");
  await page.getByTestId("nav-kdna-domains").click();
  await page.getByRole("button",{name:"从这个问题创建 KDNA",exact:true}).click();
  await expect(page.getByTestId("kdna-intent-composer").getByRole("textbox")).toHaveValue("我的未发送输入");
  await page.getByText("可参考的资料位置",{exact:false}).click();
  await page.getByRole("checkbox",{name:/示例写作笔记/}).check();
  const composer=page.getByTestId("kdna-intent-composer");
  await composer.getByRole("textbox").fill("表达原则草稿");
  await composer.getByRole("button",{name:"发送",exact:true}).click();
  await page.getByTestId("nav-kdna-domains").click();
  await expect(page.getByTestId("kdna-domains-view")).toContainText("表达原则草稿");
  await page.getByRole("button",{name:"移除领域",exact:true}).click();
  await page.locator(".kdna-domains-confirmation").getByRole("button",{name:"移除领域",exact:true}).click();
  await page.getByTestId("nav-kdna-library").click();
  await openKdnaPreviewTab(page);
  await expect(page.getByTestId("kdna-library-item").filter({hasText:"表达原则草稿"})).toBeVisible();
  expect(writes).toEqual([]);
});

async function assertMinimalComposerGeometry(composer:Locator, context:string) {
  const field=composer.getByRole("textbox");
  await composer.scrollIntoViewIfNeeded();
  await expect(field,context).toBeVisible();
  // The entry section once inherited a legacy form border/resize/margin, while
  // local height/padding overrides also pulled the minimal composer's controls apart.
  await expect.poll(()=>field.evaluate(element=>{
    const style=getComputedStyle(element);
    return {
      border:[style.borderTopWidth,style.borderRightWidth,style.borderBottomWidth,style.borderLeftWidth],
      resize:style.resize,marginBottom:style.marginBottom,outline:style.outlineStyle,
      minHeight:style.minHeight,paddingTop:style.paddingTop,paddingBottom:style.paddingBottom,
    };
  }),{message:`${context}: one input surface in both resting and focused states`}).toEqual({
    border:["0px","0px","0px","0px"],resize:"none",marginBottom:"0px",outline:"none",
    minHeight:"40px",paddingTop:"8px",paddingBottom:"8px",
  });
  const geometry=await composer.locator(".composer").evaluate(card=>{
    const field=card.querySelector<HTMLTextAreaElement>("textarea")!;
    const plus=card.querySelector<HTMLButtonElement>('button[aria-label="添加附件"]')!;
    const send=card.querySelector<HTMLButtonElement>('button[aria-label="发送"]')!;
    const outer=card.getBoundingClientRect(),text=field.getBoundingClientRect();
    const left=plus.getBoundingClientRect(),right=send.getBoundingClientRect();
    const inside=(rect:DOMRect)=>rect.left>=outer.left-1&&rect.right<=outer.right+1&&rect.top>=outer.top-1&&rect.bottom<=outer.bottom+1;
    return {
      sameContainer:[field,plus,send].every(element=>element.closest(".composer")===card),
      inside:inside(text)&&inside(left)&&inside(right),
      separated:left.right<=text.left+1&&text.right<=right.left+1,
      centerDifference:Math.abs((left.top+left.height/2)-(right.top+right.height/2)),
      plus:[left.width,left.height],send:[right.width,right.height],
    };
  });
  expect(geometry.sameContainer,`${context}: input and actions share their card`).toBe(true);
  expect(geometry.inside,`${context}: controls stay inside the card`).toBe(true);
  expect(geometry.separated,`${context}: controls do not overlap the writing area`).toBe(true);
  // At most one pixel allows browser rounding, not the former vertical displacement.
  expect(geometry.centerDifference,`${context}: round controls share a vertical center`).toBeLessThanOrEqual(1);
  for(const size of geometry.plus) expect(Math.abs(size-40),`${context}: attachment control is 40px`).toBeLessThanOrEqual(1);
  for(const size of geometry.send) expect(Math.abs(size-36),`${context}: send control is 36px`).toBeLessThanOrEqual(1);
}

for(const theme of ["light","dark"] as const) test(`creation and example composers keep minimal geometry through focus and attachments (${theme})`,async({page},info)=>{
  const writes=await setup(page,theme);
  for(const entry of ["materials","personal","interview","research"]){
    await page.getByTestId("nav-kdna-create").click();
    await expect(page.getByTestId("kdna-creation").getByRole("textbox")).toHaveCount(0);
    await page.getByTestId(`kdna-start-${entry}`).click();
    const composer=page.getByTestId("kdna-intent-composer"),field=composer.getByRole("textbox");
    await expect(field).toHaveValue("");
    await field.blur();
    await expect(field).not.toBeFocused();
    await assertSubpageChrome(page,`${entry} resting input ${theme}`,"required");
    await assertMinimalComposerGeometry(composer,`${entry} empty ${theme}`);
    if(entry==="materials") await page.screenshot({path:info.outputPath(`creation-composer-empty-${theme}.png`),animations:"disabled"});
    await field.focus();
    await expect(field).toBeFocused();
    await assertMinimalComposerGeometry(composer,`${entry} focused ${theme}`);
    if(entry==="materials") await page.screenshot({path:info.outputPath(`creation-composer-focused-${theme}.png`),animations:"disabled"});
    await page.getByTestId("kdna-back-creation-home").click();
  }

  await page.setViewportSize({width:740,height:680});
  await page.getByTestId("kdna-start-materials").click();
  const composer=page.getByTestId("kdna-intent-composer"),field=composer.getByRole("textbox");
  const draft="先比较两份材料中的判断。\n保留各自的依据和适用条件。\n指出暂时不能确认的地方。\n整理成可以继续修改的草稿。";
  const attachment="synthetic-composer-material.txt";
  await field.fill(draft);
  await composer.locator('input[type="file"]').setInputFiles({
    name:attachment,mimeType:"text/plain",buffer:Buffer.from("合成测试材料：同一条建议在不同情境下需要不同条件。"),
  });
  await expect(composer.locator(".attach-chip")).toContainText(attachment);
  await page.getByTestId("kdna-back-creation-home").click();
  await page.getByTestId("kdna-start-materials").click();
  await expect(field).toHaveValue(draft);
  await expect(composer.getByText(attachment,{exact:true})).toBeVisible();
  await field.focus();
  await assertMinimalComposerGeometry(composer,`materials multiline attachment narrow ${theme}`);
  const plus=composer.getByRole("button",{name:"添加附件",exact:true});
  const send=composer.getByRole("button",{name:"发送",exact:true});
  const remove=composer.getByRole("button",{name:`移除附件 ${attachment}`,exact:true});
  await expect(plus).toBeInViewport(); await expect(send).toBeInViewport(); await expect(remove).toBeInViewport();
  await plus.click({trial:true}); await send.click({trial:true}); await remove.click({trial:true});
  await expect(field).toHaveValue(draft);
  await assertSubpageChrome(page,`materials multiline attachment narrow ${theme}`,"required");
  await page.screenshot({path:info.outputPath(`creation-composer-multiline-attachment-narrow-${theme}.png`),animations:"disabled"});

  await page.getByTestId("kdna-back-creation-home").click();
  await page.getByTestId("kdna-example-start").click();
  const studio=page.locator('[data-testid="kdna-studio"]:visible');
  await expect(studio.getByTestId("kdna-interview")).toBeVisible();
  const studioComposer=studio.locator('.kdna-studio-composer-dock [data-testid="composer-wrap"]');
  const studioField=studioComposer.getByRole("textbox");
  await expect(studioField).toHaveValue("");
  await studioField.blur();
  await assertMinimalComposerGeometry(studioComposer,`example studio empty narrow ${theme}`);
  await assertSubpageChrome(page,`example studio composer narrow ${theme}`,"required");
  await page.screenshot({path:info.outputPath(`studio-composer-empty-narrow-${theme}.png`),animations:"disabled"});
  await studioField.focus();
  await expect(studioField).toBeFocused();
  await assertMinimalComposerGeometry(studioComposer,`example studio focused narrow ${theme}`);
  await page.screenshot({path:info.outputPath(`studio-composer-focused-narrow-${theme}.png`),animations:"disabled"});
  await studioField.fill("补充这次取舍的理由。\n保留与材料不同的想法。\n暂时只记录，不提交。");
  await assertMinimalComposerGeometry(studioComposer,`example studio multiline narrow ${theme}`);
  await studioComposer.getByRole("button",{name:"添加附件",exact:true}).click({trial:true});
  await studioComposer.getByRole("button",{name:"发送",exact:true}).click({trial:true});
  await page.screenshot({path:info.outputPath(`studio-composer-multiline-narrow-${theme}.png`),animations:"disabled"});
  expect(writes).toEqual([]);
});
