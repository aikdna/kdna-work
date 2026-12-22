import {test, expect} from "./fixtures";
import {assertSubpageChrome} from "./subpage-contract";
import type {Page} from "@playwright/test";

const setCreateChannels = async (page:Page, desired:string[]) => {
  for (const channel of desired) {
    const button = page.getByTestId(`kdna-channel-${channel}`);
    if (await button.getAttribute("aria-pressed") !== "true") await button.click();
  }
  for (const channel of ["interview","ideas","materials","revise"]) {
    if (desired.includes(channel)) continue;
    const button = page.getByTestId(`kdna-channel-${channel}`);
    if (await button.getAttribute("aria-pressed") === "true") await button.click();
  }
};
const pathChannels: Record<string,{channels:string[]; research?:boolean}> = {
  interview:{channels:["interview"]},
  materials:{channels:["materials"]},
  data_interview:{channels:["interview","materials"]},
  research:{channels:["materials"], research:true},
};
const openCreatePath = async (page:Page, path="interview") => {
  await page.getByTestId("kdna-step1-next").click();
  await expect(page.getByTestId("kdna-create-step2")).toBeVisible();
  const plan = pathChannels[path] || pathChannels.interview;
  await setCreateChannels(page, plan.channels);
  if (plan.channels.includes("materials")) {
    await page.getByTestId(plan.research ? "kdna-entry-ownership-research" : "kdna-entry-ownership-works").click();
  }
};
const ensureInterviewEntry = async (page:Page) => {
  if (await page.getByTestId("kdna-step1-next").isVisible().catch(()=>false)) {
    await page.getByTestId("kdna-step1-next").click();
  }
  await expect(page.getByTestId("kdna-create-step2")).toBeVisible();
};

async function setup(page:Page, theme:"light"|"dark"="dark") {
  await page.setViewportSize({width:1200,height:810});
  await page.addInitScript(value=>{
    localStorage.setItem("openwork-language","zh");
    localStorage.setItem("openwork-theme",value);
  },theme);
  const writes:string[]=[];
  await page.route("**/v1/kdna/**", async route => {
    if (route.request().method() !== "GET") writes.push(route.request().method());
    await route.fulfill({json:{ok:true,sessions:[],assets:[],proposals:[]}});
  });
  await page.route(/\/v1\/notes(?:\?.*)?$/, route => route.fulfill({json:{ok:true,notes:[],domains:[]}}));
  await page.route("**/v1/soul/**", route => route.fulfill({json:{ok:true,candidates:[],topics:[],initialized:false}}));
  await page.goto("/");
  await page.getByTestId("rail-mode-kdna").click();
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

for (const theme of ["light","dark"] as const) test(`KDNA navigation keeps its active page and preserves creation input (${theme})`, async ({page},info) => {
  const writes = await setup(page,theme);
  const rail = page.locator(".sidebar");
  await rail.getByTestId("nav-kdna-create").click();
  await ensureInterviewEntry(page);
  await page.getByTestId("kdna-entry-opening-input").fill("保留这段尚未提交的判断方向");
  const destinations = [
    ["library","kdna-real-library-section","判断库"],
    ["notes","kdna-notes-view","碎片记录"],
    ["insights","kdna-judgment-insights","判断洞察"],
  ] as const;
  for (const width of [1200,740]) {
    await page.setViewportSize({width,height:730});
    for (const [id,content,heading] of destinations) {
      const trigger = rail.getByTestId(`nav-kdna-${id}`);
      await trigger.click();
      await expect(rail.locator('[aria-current="page"]')).toHaveCount(1);
      await expect(trigger).toHaveAttribute("aria-current","page");
      await expect(page.getByTestId(content)).toBeVisible();
      await expect(page.getByRole("heading",{name:heading,exact:true,level:1})).toBeVisible();
      expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
      await page.screenshot({path:info.outputPath(`kdna-${id}-${theme}-${width}.png`),animations:"disabled"});
    }
  }
  await rail.getByTestId("nav-kdna-create").click();
  await ensureInterviewEntry(page);
  await expect(page.getByTestId("kdna-entry-opening-input")).toHaveValue("保留这段尚未提交的判断方向");
  await assertSubpageChrome(page,"Creation input retains shared navigation","required");
  await page.keyboard.press("Meta+b");
  await expect(page.locator(".app")).toHaveClass(/nav-collapsed/);
  await page.getByTestId("kdna-back-creation-home").click();
  await expect(page.getByTestId("kdna-creation")).toBeVisible();
  expect(writes).toEqual([]);
});

test("unavailable judgment suggestions retry inside KDNA and do not create a draft", async ({page}) => {
  const writes = await setup(page);
  let available = false;
  await page.route("**/v1/kdna/feedback/proposals?status=draft_proposal", route => available
    ? route.fulfill({json:{ok:true,proposals:[]}})
    : route.fulfill({status:503,json:{ok:false,code:"synthetic_unavailable"}}));
  await page.getByTestId("nav-kdna-insights").click();
  const insights = page.getByTestId("kdna-judgment-insights");
  await insights.getByRole("button",{name:"判断文件",exact:true}).click();
  await expect(insights.getByRole("alert")).toBeVisible();
  available = true;
  await insights.getByRole("alert").getByRole("button").click();
  await expect(insights.getByRole("alert")).toHaveCount(0);
  await expect(insights.getByRole("status")).toHaveCount(0);
  await expect(page.getByTestId("kdna-studio")).toHaveCount(0);
  expect(writes).toEqual([]);
});

test("handing a domain note to Studio carries its original and does not publish", async ({page}) => {
  const writes = await setup(page);
  const note = {id:"synthetic-note",text:"给读者看例子，再解释术语。",original_text:"刚才我记下，讲术语应先给读者一个例子。",
    domain_id:"synthetic-domain",created_at:"2026-12-04T00:00:00Z",updated_at:"2026-12-04T00:00:00Z"};
  const domain = {id:"synthetic-domain",name:"清楚表达",note_count:1};
  await page.route(/\/v1\/notes(?:\?.*)?$/, route => route.fulfill({json:{ok:true,notes:[note],domains:[domain]}}));
  await page.route("**/v1/notes/domains", route => route.fulfill({json:{ok:true,domains:[domain]}}));
  let captured:Record<string,unknown> | undefined;
  await page.route("**/v1/kdna/studio/sessions", route => {
    if (route.request().method() === "GET") return route.fulfill({json:{ok:true,sessions:[]}});
    captured = route.request().postDataJSON();
    return route.fulfill({json:{ok:true,session:{
      draft_id:"notes-studio-draft",starting_path:"materials",epistemic_mode:"works",
      title:"清楚表达",domain:"清楚表达",materials:[],messages:[],judgments:[],
    }}});
  });
  await page.getByTestId("nav-kdna-notes").click();
  const notes = page.getByTestId("kdna-notes-view");
  await notes.getByTestId("notes-bucket-synthetic-domain").click();
  await expect(notes.getByTestId("kdna-note-item")).toContainText(note.text);
  await notes.getByTestId("notes-domain-to-studio").click();
  await expect(page.getByTestId("kdna-studio")).toHaveAttribute("data-starting-path","materials");
  expect(captured).toMatchObject({
    starting_path:"materials",domain:"清楚表达",
    note_items:[{id:note.id,text:note.text,originalText:note.original_text}],
  });
  expect(writes).toEqual([]);
});

for (const theme of ["light","dark"] as const) test(`creation forms keep material chips and actions within the page (${theme})`, async ({page},info) => {
  const writes = await setup(page,theme);
  await page.getByTestId("nav-kdna-create").click();
  for (const path of ["materials","data_interview","interview","research"]) {
    await openCreatePath(page, path);
    const field = page.getByTestId("kdna-entry-opening-input");
    await expect(field).toBeEditable();
    await field.focus();
    await expect(field).toBeFocused();
    await assertSubpageChrome(page,`${path} ${theme}`,"required");
    await page.getByTestId("kdna-back-creation-home").click();
  }
  await page.setViewportSize({width:740,height:680});
  await openCreatePath(page, "materials");
  const field = page.getByTestId("kdna-entry-opening-input");
  const draft = "先比较两份材料中的判断。\n保留各自的依据和适用条件。";
  const attachment = "synthetic-material.txt";
  await field.fill(draft);
  await page.getByTestId("kdna-entry-dropzone").locator('input[type="file"]').setInputFiles({
    name:attachment,mimeType:"text/plain",buffer:Buffer.from("合成材料，供测试文件选择。"),
  });
  await expect(page.getByTestId("kdna-entry-files")).toContainText(attachment);
  await page.getByTestId("kdna-back-creation-home").click();
  await openCreatePath(page, "materials");
  await expect(field).toHaveValue(draft);
  await expect(page.getByTestId("kdna-entry-files")).toContainText(attachment);
  const submit = page.getByTestId("kdna-create-submit");
  await submit.scrollIntoViewIfNeeded();
  await submit.click({trial:true});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth+1)).toBe(true);
  await page.screenshot({path:info.outputPath(`creation-material-${theme}.png`),animations:"disabled"});
  expect(writes).toEqual([]);
});
