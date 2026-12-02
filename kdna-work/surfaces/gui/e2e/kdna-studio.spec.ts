import {test, expect, openKdnaPreviewTab} from "./fixtures";
import {assertSubpageChrome} from "./subpage-contract";
import type {Page, TestInfo} from "@playwright/test";

// The shared fixture intercepts every API and socket. These additional responses
// make the real-file collection empty and record any accidental integration write.
async function setup(page: Page) {
  await page.setViewportSize({width:1200,height:810});
  await page.addInitScript(() => {
    localStorage.setItem("openwork-language", "zh");
    localStorage.setItem("openwork-theme", "dark");
  });
  const writes: string[] = [];
  const assets: Array<Record<string, any>> = [];
  const content = new Map<string, {title:string;question:string;judgment:string}>();
  await page.route("**/v1/kdna/**", async route => {
    const request = route.request();
    const pathname = new URL(request.url()).pathname;
    if (request.method() !== "GET") writes.push(`${request.method()} ${pathname}`);
    const replies: Record<string, unknown> = {
      "/v1/kdna/assets": {assets:[]},
      "/v1/kdna/status": {workspace:"/synthetic/studio",cli:{kdna:{available:true}}},
      "/v1/kdna/activation": {active:null},
      "/v1/kdna/subagents": {subagents:[]},
    };
    await route.fulfill({json:replies[pathname] ?? {ok:false}});
  });
  // Registered first so the specific real-library routes below win, while any
  // other write is still visible as an accidental integration.
  await page.route("**/v1/library/**", async route => {
    if (route.request().method() !== "GET") writes.push(`${route.request().method()} ${new URL(route.request().url()).pathname}`);
    await route.fulfill({json:{ok:true,assets,facet_data:{},to_clean:[]}});
  });
  await page.route("**/v1/library/status", async route => {
    await route.fulfill({json:{ok:true,root:"/synthetic/library",index_health:"ok",schema_version:2,asset_count:assets.length,assets_dir:"/synthetic/library/assets"}});
  });
  await page.route("**/v1/library/assets**", async route => {
    await route.fulfill({json:{ok:true,assets}});
  });
  await page.route("**/v1/library/author-create", async route => {
    const body = route.request().postDataJSON() as {asset_id:string; draft:any};
    const draft = body.draft || {};
    const issue = draft.issues?.[0] || {};
    const version = /^\d+\.\d+$/.test(String(draft.version || "")) ? `${draft.version}.0` : String(draft.version || "1.0.0");
    const entry = {
      asset_id: body.asset_id,
      version,
      title: draft.title || "未命名",
      summary: draft.summary || "",
      domain: draft.domain || "",
      language: "zh",
      keywords: [],
      state: "enabled",
      source: "work-authoring",
      file: `assets/${body.asset_id}@${version}.kdna`,
      asset_sha256: `sha256:${"a".repeat(64)}`,
      read_status: "catalog_only",
    };
    assets.unshift(entry);
    content.set(`${body.asset_id}@${version}`, {
      title: entry.title,
      question: issue.question || "问题",
      judgment: issue.judgment || "判断",
    });
    writes.push("POST /v1/library/author-create");
    await route.fulfill({json:{
      ok:true,
      asset_id:body.asset_id,
      version,
      entry,
      file:entry.file,
      library_root:"/synthetic/library",
      created:{status:"saved",bytes:1234,sha256:"a".repeat(64)},
    }});
  });
  await page.route("**/v1/library/author-revise", async route => {
    const body = route.request().postDataJSON() as {asset_id:string;base_version:string;draft:any;note?:string};
    const draft = body.draft || {};
    const issue = draft.issues?.[0] || {};
    const version = /^\d+\.\d+$/.test(String(draft.version || "")) ? `${draft.version}.0` : String(draft.version || "1.0.1");
    const base = assets.find(item => item.asset_id === body.asset_id && item.version === body.base_version);
    const entry = {
      asset_id: body.asset_id,
      version,
      title: draft.title || "未命名",
      summary: draft.summary || "",
      domain: draft.domain || "",
      language: "zh",
      keywords: [],
      state: "enabled",
      source: "work-revision",
      file: `assets/${body.asset_id}@${version}.kdna`,
      asset_sha256: `sha256:${"b".repeat(64)}`,
      read_status: "catalog_only",
    };
    assets.unshift(entry);
    content.set(`${body.asset_id}@${version}`, {
      title: entry.title,
      question: issue.question || "问题",
      judgment: issue.judgment || "判断",
    });
    writes.push("POST /v1/library/author-revise");
    await route.fulfill({json:{
      ok:true,
      asset_id:body.asset_id,
      base_version:body.base_version,
      version,
      entry,
      file:entry.file,
      library_root:"/synthetic/library",
      original:{file:base?.file,sha256:base?.asset_sha256,bytes:1234},
      created:{status:"saved",bytes:2345,sha256:"b".repeat(64)},
      mapping:{
        draft_id:draft.id,
        asset_id:body.asset_id,
        base_version:body.base_version,
        version,
        changed_judgment_ids:["opening"],
        added_judgment_ids:[],
        preserved_judgment_ids:[],
        asset_capability:"asserted_answers",
        content_changed:true,
        notes:["scope_preserved:opening"],
      },
    }});
  });
  await page.route("**/v1/library/native-read", async route => {
    const body = route.request().postDataJSON() as {asset_id:string;version:string;mode?:string;selection?:{judgment_ids?:string[]}};
    const asset = assets.find(item => item.asset_id === body.asset_id && item.version === body.version) || {};
    const text = content.get(`${body.asset_id}@${body.version}`) || {title:"未命名",question:"问题",judgment:"判断"};
    const snapshot = "section-snapshot:studio-e2e";
    if (body.mode === "exact_selection") {
      const id = body.selection?.judgment_ids?.[0] || "opening";
      await route.fulfill({json:{
        ok:true, channel:"read_envelope", status:"ready", snapshot_id:snapshot,
        selection:body.selection,
        envelope:{content:{closure:[
          {role:"judgment",target:{id},value:{focus:text.question,subject:{statement:text.title},scope:{statement:""},boundaries:{state:"none"},exceptions:{state:"none"},misuse:{state:"none"}}},
          {role:"result",target:{id},owner_judgment_id:id,value:{value:{kind:"text",value:text.judgment}}},
          {role:"method_component",target:{id:`component:${id}`},owner_judgment_id:id,value:{role:"方法说明",statement:"作者未在草稿中说明方法。"}},
        ]}},
      }});
      return;
    }
    await route.fulfill({json:{
      ok:true, channel:"read_envelope", status:"catalog_only",
      asset:{asset_id:body.asset_id,asset_version:body.version},
      snapshot_id:snapshot,
      catalog:[{judgment_id:"opening",focus:text.question}],
      envelope:{
        digests:{A:{observed:asset.asset_sha256 || `sha256:${"a".repeat(64)}`}},
        content:{catalog:[{judgment_id:"opening",focus:text.question}]},
      },
    }});
  });
  await page.goto("/");
  return writes;
}

const studio = (page: Page) => page.locator('[data-testid="kdna-studio"]:visible');

test("welcome entries preserve creation drafts and keep the real save separate from preview examples", async ({page}, info) => {
  const writes = await setup(page);
  await enterKDNA(page);
  const home = page.getByTestId("kdna-welcome");
  const intent = "草稿 B：先阅读我已有的表达判断，再讨论这次需要更新什么。";
  await expect(home.getByRole("navigation", {name:"进入 KDNA",exact:true}).getByRole("button")).toHaveCount(2);
  await expect(home.getByTestId("kdna-home-library")).toContainText("KDNA 库");
  await expect(home.getByTestId("kdna-home-create")).toContainText("创建 KDNA");
  await expect(home.getByRole("textbox")).toHaveCount(0);
  await expect(home.getByTestId("composer-wrap")).toHaveCount(0);
  await expect(studio(page)).toHaveCount(0);
  await home.getByTestId("kdna-home-library").click();
  await openPreview(page);
  const library = page.getByTestId("kdna-library-view");
  await expect(library.getByTestId("kdna-library-item")).toHaveCount(0);
  await assertSubpageChrome(page, "The management entry opens an empty document list", "required");
  await page.getByRole("button", {name:"返回 KDNA 首页",exact:true}).click();
  await home.getByTestId("kdna-home-create").click();
  await expect(page.getByTestId("kdna-creation").getByRole("textbox")).toHaveCount(0);
  await page.getByTestId("kdna-start-personal").click();
  const composer = page.getByTestId("kdna-intent-composer");
  await composer.getByRole("textbox").fill(intent);
  await composer.locator('input[type="file"]').setInputFiles({name:"creation-draft-source.txt",mimeType:"text/plain",buffer:Buffer.from("合成附件：保留这次表达判断的材料线索。")});
  await expect(composer.getByText("creation-draft-source.txt", {exact:true})).toBeVisible();
  await page.getByTestId("kdna-back-creation-home").click();
  await page.getByRole("button", {name:"返回 KDNA 首页",exact:true}).click();
  await expect(home).toBeVisible();
  await expect(page.getByTestId("kdna-intent-composer")).toHaveCount(0);
  await home.getByTestId("kdna-home-create").click();
  await page.getByTestId("kdna-start-personal").click();
  await expect(composer.getByRole("textbox")).toHaveValue(intent);
  await expect(composer.getByText("creation-draft-source.txt", {exact:true})).toBeVisible();
  await page.getByTestId("kdna-manage").click();
  await openPreview(page);
  await expect(library.getByTestId("kdna-library-item")).toHaveCount(0);
  await page.getByRole("button", {name:"返回 KDNA 首页",exact:true}).click();
  await home.getByTestId("kdna-home-create").click();
  await page.getByTestId("kdna-example-start").click();
  await expect(studio(page).getByTestId("kdna-interview")).toBeVisible();
  await studio(page).getByTestId("kdna-choice-context").locator("..").click();
  await studio(page).getByTestId("kdna-confirm-choice").click();
  const panel = await saveVersion(page, "我的表达取舍", "1.0", "明确开头怎样回应读者的处境");
  await panel.getByTestId("kdna-read-saved").click();
  await page.getByTestId("kdna-real-catalog-row").first().click();
  await expect(page.getByTestId("kdna-real-result")).toBeVisible();
  await page.getByTestId("kdna-manage").click();
  await openPreview(page);
  await expect(library.getByTestId("kdna-library-item")).toHaveCount(4);
  const ids = await library.getByTestId("kdna-library-item").evaluateAll(elements => elements.map(element => element.getAttribute("data-document-id")));
  expect(new Set(ids).size).toBe(4);
  const expression = library.locator('[data-testid="kdna-library-item"][data-document-id="expression"]');
  await expect(expression).toHaveAttribute("data-version", "0.1");
  await library.getByRole("button", {name:"阅读 关于证据与叙述的编辑笔记",exact:true}).click();
  await expect(page.getByTestId("kdna-reader-view")).toHaveAttribute("data-document-id", "editorial-notes");
  await assertSubpageChrome(page, "Reading an external work returns to its management source", "required");
  await page.getByRole("button", {name:"返回 KDNA 库",exact:true}).click();
  await expect(library).toBeVisible();
  await expect(expression).toHaveAttribute("data-version", "0.1");
  await page.getByRole("button", {name:"返回 KDNA 首页",exact:true}).click();
  await page.setViewportSize({width:740,height:680});
  await page.evaluate(() => document.documentElement.setAttribute("data-theme", "light"));
  await page.locator(".page-scroll:visible").evaluate(element => { element.scrollTop = 0; });
  // The welcome entry owns its heading; the PageShell subpage contract applies to its child routes.
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await expect(home.getByTestId("kdna-home-library")).toBeVisible();
  await expect(home.getByTestId("kdna-home-create")).toBeVisible();
  await page.screenshot({path:info.outputPath("kdna-welcome-website-hero-narrow-light.png"),animations:"disabled"});
  expect(writes).toEqual(["POST /v1/library/author-create"]);
});

async function enterKDNA(page: Page) {
  await page.getByTestId("rail-mode-kdna").click();
  await expect(page.getByTestId("kdna-welcome")).toBeVisible();
}

async function openPreview(page: Page) {
  await openKdnaPreviewTab(page);
  await expect(page.getByTestId("kdna-library-view")).toBeVisible();
}

async function begin(page: Page, text: string) {
  if (!await page.getByTestId("kdna-intent-composer").isVisible()) await page.getByTestId("kdna-start-personal").click();
  const composer = page.getByTestId("kdna-intent-composer");
  await composer.getByRole("textbox").fill(text);
  await composer.getByRole("button", {name:"发送",exact:true}).click();
  await expect(studio(page)).toBeVisible();
}

async function editJudgment(page: Page, judgment: string) {
  await studio(page).getByTestId("kdna-edit-issue").click();
  const editor = studio(page).getByTestId("kdna-issue-editor");
  await editor.getByLabel("你怎么看，或倾向怎么做", {exact:true}).fill(judgment);
  await editor.getByRole("button", {name:"保留修改",exact:true}).click();
  await expect(studio(page).getByTestId("kdna-current-issue")).toContainText(judgment);
}

async function saveVersion(page: Page, title: string, version: string, note: string) {
  await page.getByTestId("kdna-save-open").click();
  const panel = studio(page).getByTestId("kdna-save-panel");
  await panel.getByLabel("作品名称", {exact:true}).fill(title);
  if (!await panel.getByLabel("版本", {exact:true}).isVisible()) await panel.locator(".kdna-studio-save-options > summary").click();
  await panel.getByLabel("版本", {exact:true}).fill(version);
  await panel.getByLabel("版本说明", {exact:true}).fill(note);
  await expect(panel).toContainText("本次会通过固定原生 CLI 生成并入库一个 .kdna");
  await panel.getByTestId("kdna-save-confirm").click();
  await expect(panel.getByTestId("kdna-real-save-receipt")).toBeVisible();
  const normalized = /^\d+\.\d+$/.test(version) ? `${version}.0` : version;
  await expect(panel.getByTestId("kdna-real-save-version")).toHaveText(normalized);
  await expect(panel.getByTestId("kdna-real-save-revision-note")).toContainText("修订");
  await expect(panel.getByTestId("kdna-revise-open")).toBeVisible();
  return panel;
}

async function capture(page: Page, info: TestInfo, name: string, back: "required" | "absent" = "required") {
  await assertSubpageChrome(page, name, back);
  await page.screenshot({path:info.outputPath(`${name}.png`),animations:"disabled"});
}

test("four creation starts keep real input separate from the synthetic interview", async ({page}) => {
  const writes = await setup(page);
  await page.route("**/v1/kdna/create/extract", async route => {
    writes.push("POST /v1/kdna/create/extract");
    expect(route.request().postDataJSON().materials).toEqual([
      {source:"paste", title:"本次粘贴的材料", content:"合成测试意图 materials：整理我自己的100篇文章，先核实材料再形成判断。"},
    ]);
    await route.fulfill({json:{ok:false,error:"no_llm_configured"}});
  });
  await enterKDNA(page);
  for (const entry of ["materials", "personal", "interview", "research"]) {
    await page.getByTestId("nav-kdna-create").click();
    await expect(page.getByTestId("kdna-intent-composer")).toHaveCount(0);
    await page.getByTestId(`kdna-start-${entry}`).click();
    await expect(page.getByTestId("kdna-creation-input")).toBeVisible();
    await assertSubpageChrome(page,`${entry} creation input returns to entry choice`,"required");
    await expect(page.getByTestId("kdna-intent-composer").getByRole("textbox")).toHaveValue("");
    await begin(page, `合成测试意图 ${entry}：整理我自己的100篇文章，先核实材料再形成判断。`);
    const current = studio(page);
    if (entry === "materials") {
      await expect(current.getByTestId("kdna-material-error")).toContainText("原材料已保留");
      await expect(current.getByTestId("kdna-pasted-material")).toContainText("合成测试意图 materials");
      await expect(current.getByTestId("kdna-material-candidate-0")).toHaveCount(0);
    } else {
      await expect(current.getByTestId("kdna-pending-research")).toBeVisible();
    }
    await expect(current.getByTestId("kdna-interview")).toHaveCount(0);
    await expect(current.getByTestId("kdna-current-issue")).toHaveCount(0);
    await expect(current).not.toContainText("100 篇文章 → 3 个议题");
    await assertSubpageChrome(page, `${entry} input remains a pending creation`, "required");
    await page.getByRole("button", {name:"返回 KDNA 首页",exact:true}).click();
  }
  await page.getByTestId("kdna-home-library").click();
  await openPreview(page);
  await expect(page.getByTestId("kdna-library-item")).toHaveCount(4);
  await expect(page.getByTestId("kdna-library-view")).not.toContainText("我的表达取舍");
  expect(writes).toEqual(["POST /v1/kdna/create/extract"]);
});

test("an explicit example choice, a material limit and a real revision with both versions readable", async ({page}, info) => {
  const writes = await setup(page);
  await page.setViewportSize({width:1280,height:720});
  await enterKDNA(page);
  await page.getByTestId("nav-kdna-create").click();
  await page.getByTestId("kdna-example-start").click();
  const current = studio(page);
  const candidate = current.getByTestId("kdna-current-issue");
  const studioBounds = await current.boundingBox();
  expect(studioBounds!.y).toBeGreaterThanOrEqual(48);
  expect(studioBounds!.y + studioBounds!.height).toBeLessThanOrEqual(720);
  const composerBounds = await current.getByTestId("composer-wrap").boundingBox();
  expect(composerBounds!.y + composerBounds!.height).toBeLessThanOrEqual(720);
  await expect(page.getByTestId("kdna-studio-status")).toContainText("演示内容");
  await expect(current.getByTestId("kdna-confirm-choice")).toBeDisabled();
  const before = await candidate.innerText();
  await current.getByTestId("kdna-choice-context").locator("..").click();
  await expect(current.getByTestId("kdna-choice-context")).toBeChecked();
  await expect(candidate).toHaveText(before, {useInnerText:true});
  await current.getByTestId("kdna-confirm-choice").click();
  await expect(candidate).toContainText("面对陌生受众，优先用可识别的具体处境建立关联");
  await expect(candidate).toContainText("不强求故事化");
  await expect(candidate).not.toHaveText(before, {useInnerText:true});
  await capture(page, info, "studio-example-choice-dark");

  const first = "给熟悉项目的同事反馈时，先说清下一步需要作出的决定，再补充证据。";
  await editJudgment(page, first);
  await page.getByTestId("kdna-materials-open").click();
  const materials = current.getByTestId("kdna-materials");
  await expect(materials).toContainText("没有读取你的文件");
  await materials.getByLabel("补充材料线索", {exact:true}).fill("合成材料线索：一次项目复盘的反馈对照");
  await materials.getByRole("button", {name:"添加",exact:true}).click();
  await expect(materials).toContainText("合成材料线索：一次项目复盘的反馈对照");
  await materials.getByRole("button", {name:"关闭",exact:true}).click();
  await page.getByTestId("kdna-save-open").click();
  let panel = current.getByTestId("kdna-save-panel");
  await expect(panel.getByTestId("kdna-save-material-warning")).toContainText("不支持");
  await expect(panel.getByTestId("kdna-save-confirm")).toBeDisabled();
  await panel.getByRole("button", {name:"取消",exact:true}).click();
  await page.getByTestId("kdna-materials-open").click();
  await materials.getByRole("button", {name:/移除 合成材料线索/}).click();
  await materials.getByRole("button", {name:"关闭",exact:true}).click();

  panel = await saveVersion(page, "合成表达判断", "1.0", "先明确读者与本次决定");
  await panel.getByTestId("kdna-read-saved").click();
  await page.getByTestId("kdna-real-catalog-row").first().click();
  await expect(page.getByTestId("kdna-real-result")).toContainText(first);
  await page.getByTestId("kdna-real-back").click();
  await page.getByTestId("nav-kdna-create").click();
  await page.getByTestId("kdna-resume").filter({hasText:"合成表达判断"}).click();
  const reopened = studio(page);
  const reopenedPanel = reopened.getByTestId("kdna-save-panel");
  await expect(reopenedPanel.getByTestId("kdna-real-save-receipt")).toBeVisible();
  await reopenedPanel.getByRole("button", {name:"继续打磨",exact:true}).click();
  const second = "给熟悉项目的同事反馈时，先说清本次决定；当双方掌握的事实不同时，先核对事实。";
  await editJudgment(page, second);
  await expect(reopened.getByTestId("kdna-current-issue")).toContainText(second);
  await page.getByTestId("kdna-save-open").click();
  panel = reopened.getByTestId("kdna-save-panel");
  await expect(panel.getByTestId("kdna-revise-open")).toBeVisible();
  await panel.getByTestId("kdna-revise-open").click();
  await expect(panel.getByTestId("kdna-revise-base-version")).toContainText("1.0.0");
  await expect(panel.getByLabel("新版本号", {exact:true})).toHaveValue("1.0.1");
  await panel.getByLabel("修订说明", {exact:true}).fill("补充跨团队约束");
  await panel.getByTestId("kdna-revise-confirm").click();
  await expect(panel.getByTestId("kdna-real-save-version")).toHaveText("1.0.1");
  await expect(panel.getByTestId("kdna-revise-old-version")).toContainText("1.0.0");
  // The mapping note must survive the panel's close/reopen rebuild from the receipt.
  await expect(panel.getByTestId("kdna-revise-notes")).toContainText("scope_preserved:opening");
  await panel.locator(".kdna-studio-panel-heading button").click();
  await page.getByTestId("kdna-save-open").click();
  await expect(panel.getByTestId("kdna-revise-notes")).toContainText("scope_preserved:opening");
  await panel.getByTestId("kdna-read-saved").click();
  await page.getByTestId("kdna-real-catalog-row").first().click();
  await expect(page.getByTestId("kdna-real-result")).toContainText(second);
  await page.getByTestId("kdna-real-back").click();
  await expect(page.getByTestId("kdna-real-asset-row")).toHaveCount(1);
  await expect(page.getByTestId("kdna-real-version-switcher")).toContainText("共 2 个版本");
  await page.getByTestId("kdna-real-version-select").selectOption("1.0.0");
  await page.getByTestId("kdna-real-asset-row").filter({hasText:"1.0.0"}).click();
  await page.getByTestId("kdna-real-catalog-row").first().click();
  await expect(page.getByTestId("kdna-real-result")).toContainText(first);
  await page.getByTestId("kdna-real-back").click();
  await page.getByTestId("kdna-real-version-select").selectOption("1.0.1");
  await page.getByTestId("kdna-real-asset-row").filter({hasText:"1.0.1"}).click();
  await page.getByTestId("kdna-real-catalog-row").first().click();
  await expect(page.getByTestId("kdna-real-result")).toContainText(second);
  await capture(page, info, "real-revision-old-and-new-dark");
  expect(writes).toEqual(["POST /v1/library/author-create","POST /v1/library/author-revise"]);
});

test("manually authored content saves once without example materials and survives a reload", async ({page}, info) => {
  const writes = await setup(page);
  await enterKDNA(page);
  await page.getByTestId("nav-kdna-create").click();
  const title = "合成手写判断：核对范围再提供反馈";
  await begin(page, title);
  await page.getByTestId("kdna-save-open").click();
  const current = studio(page);
  const savePanel = current.getByTestId("kdna-save-panel");
  await savePanel.getByTestId("kdna-save-confirm").click();
  await expect(savePanel.getByRole("alert")).toContainText("至少一条完整的议题与判断");
  await savePanel.getByRole("button", {name:"取消",exact:true}).click();
  await current.getByRole("button", {name:"写下一条想法",exact:true}).click();
  const editor = current.getByTestId("kdna-issue-editor");
  await editor.getByLabel("这条想法回答什么问题", {exact:true}).fill("什么时候先核对反馈范围？");
  await editor.getByLabel("你怎么看，或倾向怎么做", {exact:true}).fill("当双方对要解决的问题理解不同时，先核对范围，再提出方案。");
  await editor.locator(".kdna-studio-edit-support > summary").click();
  await editor.getByLabel("什么时候适用，有什么例外", {exact:true}).fill("紧急风险先处理，再补齐讨论。");
  await editor.getByRole("button", {name:"保留修改",exact:true}).click();
  const panel = await saveVersion(page, title, "1.0", "手动写下本次判断");
  await panel.getByRole("button", {name:"继续打磨",exact:true}).click();
  await expect(studio(page).getByTestId("kdna-interview")).toHaveCount(0);
  await expect(studio(page).getByTestId("kdna-current-issue")).toContainText("先核对范围，再提出方案");
  await page.getByTestId("kdna-materials-open").click();
  await expect(studio(page).getByTestId("kdna-materials")).toContainText("还没有添加材料");
  await expect(studio(page).getByTestId("kdna-materials")).not.toContainText("100 篇创作文章");
  await studio(page).getByTestId("kdna-materials").getByRole("button", {name:"关闭",exact:true}).click();
  await page.setViewportSize({width:740,height:680});
  await page.evaluate(() => document.documentElement.setAttribute("data-theme", "light"));
  await studio(page).getByTestId("kdna-mobile-document").click();
  await expect(studio(page).getByTestId("kdna-current-issue")).toBeVisible();
  await capture(page, info, "manual-revision-narrow-light");
  expect(await page.evaluate(text => Object.values(localStorage).some(value => String(value).includes(text)), title)).toBe(false);
  await page.reload();
  await page.getByTestId("rail-mode-kdna").click();
  await page.getByTestId("kdna-home-library").click();
  const realRow = page.getByTestId("kdna-real-asset-row").filter({hasText:title});
  await expect(realRow).toBeVisible();
  await realRow.click();
  await page.getByTestId("kdna-real-catalog-row").first().click();
  await expect(page.getByTestId("kdna-real-result")).toContainText("先核对范围，再提出方案");
  expect(writes).toEqual(["POST /v1/library/author-create"]);
});

test("ordinary mode changes keep unsent work while account changes clear KDNA state", async ({page}) => {
  await setup(page);
  const work = page.getByTestId("composer-wrap").getByRole("textbox");
  await work.fill("合成 Work 草稿：稍后继续，不发送");
  await enterKDNA(page);
  await page.getByTestId("nav-kdna-create").click();
  await page.getByTestId("kdna-start-personal").click();
  const input = page.getByTestId("kdna-intent-composer").getByRole("textbox");
  await input.fill("账户甲的合成 KDNA 创作意图");
  await page.getByTestId("rail-mode-work").click();
  await expect(work).toHaveValue("合成 Work 草稿：稍后继续，不发送");
  await page.getByTestId("rail-mode-kdna").click();
  await expect(input).toHaveValue("账户甲的合成 KDNA 创作意图");
  await page.getByTestId("kdna-intent-composer").getByRole("button", {name:"发送",exact:true}).click();
  await expect(studio(page)).toBeVisible();
  await page.getByTestId("kdna-manage").click();
  await openPreview(page);
  await expect(page.getByTestId("kdna-library-item")).toHaveCount(1);
  await page.evaluate(() => window.dispatchEvent(new Event("coworker:wall-changed")));
  await page.getByTestId("rail-mode-kdna").click();
  await expect(page.getByTestId("kdna-welcome")).toBeVisible();
  await page.getByTestId("nav-kdna-create").click();
  await page.getByTestId("kdna-start-personal").click();
  await expect(input).toHaveValue("");
  await page.getByTestId("kdna-manage").click();
  await openPreview(page);
  await expect(page.getByTestId("kdna-library-item")).toHaveCount(0);
});

test("library search and bounded selection retain conditions, cancel safely and support keyboard tabs", async ({page}, info) => {
  const writes = await setup(page);
  await enterKDNA(page);
  await page.getByTestId("kdna-home-library").click();
  await openPreview(page);
  await expect(page.getByTestId("kdna-library-item")).toHaveCount(0);
  await page.getByTestId("kdna-toggle-examples").click();
  await expect(page.getByTestId("kdna-library-item")).toHaveCount(4);
  await page.getByTestId("kdna-library-filter-collected").click();
  await expect(page.getByTestId("kdna-library-item")).toHaveCount(1);
  await page.getByTestId("kdna-library-search").fill("一个不在内容中的合成检索词");
  await expect(page.getByTestId("kdna-library-item")).toHaveCount(0);
  await page.getByRole("button", {name:"清除筛选",exact:true}).click();
  await expect(page.getByTestId("kdna-library-search")).toBeFocused();
  await page.getByTestId("kdna-library-search").fill("措辞的确定程度");
  await expect(page.getByTestId("kdna-library-item")).toHaveCount(1);
  await page.getByRole("button", {name:"阅读 关于证据与叙述的编辑笔记",exact:true}).click();
  const reader = page.getByTestId("kdna-reader-view");
  await expect(reader).toContainText("适用情境与例外");
  await page.getByRole("tab", {name:"阅读",exact:true}).focus();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByRole("tab", {name:"来源",exact:true})).toBeFocused();
  await expect(page.getByRole("tabpanel")).toContainText("虚构的收藏样例");
  await page.keyboard.press("End");
  await expect(page.getByRole("tab", {name:"版本",exact:true})).toHaveAttribute("aria-selected", "true");
  await expect(page.getByRole("tabpanel")).toContainText("目前只有这一版");
  await page.keyboard.press("Home");
  await expect(page.getByRole("tab", {name:"阅读",exact:true})).toHaveAttribute("aria-selected", "true");
  await capture(page, info, "library-reader-dark");

  const use = page.getByTestId("kdna-library-use");
  await use.click();
  const selection = page.getByTestId("kdna-library-selection");
  const selectedDocument = (id: string) => selection.locator(`[data-testid="kdna-library-select-document"][value="${id}"]`);
  await expect(selection).toContainText("目前只记住这次选择，还没有交给任何 Work 任务。");
  await expect(selectedDocument("editorial-notes")).toBeChecked();
  await selectedDocument("expression").check();
  await selection.getByTestId("kdna-library-selection-keep").click();
  await expect(use).toBeFocused();
  await expect(reader.getByRole("status")).toContainText("已保留 2 份内容的选择");
  await use.click();
  await selectedDocument("expression").uncheck();
  await selection.getByRole("button", {name:"取消",exact:true}).click();
  await expect(use).toBeFocused();
  await use.click();
  await expect(selectedDocument("expression")).toBeChecked();
  // Scope to the document wrapper that owns this checkbox and its options.
  const editorial = selectedDocument("editorial-notes").locator("..").locator("..");
  await editorial.locator("summary").click();
  await expect(editorial).toContainText("每条内容的理由、适用情境和例外都会一起保留。");
  const issues = editorial.getByTestId("kdna-library-select-issue");
  for (let index = 0; index < await issues.count(); index++) await issues.nth(index).uncheck();
  await expect(selection.getByRole("alert")).toContainText("请至少勾选一条");
  await expect(selection.getByTestId("kdna-library-selection-keep")).toBeDisabled();
  await issues.first().check();
  await expect(selection.getByTestId("kdna-library-selection-keep")).toBeEnabled();
  await page.setViewportSize({width:740,height:680});
  await page.evaluate(() => document.documentElement.setAttribute("data-theme", "light"));
  await capture(page, info, "library-selection-narrow-light");
  await issues.first().focus();
  await page.keyboard.press("Escape");
  await expect(selection).toHaveCount(0);
  await expect(use).toBeFocused();
  await use.click();
  await editorial.locator("summary").click();
  await expect(editorial.getByTestId("kdna-library-select-issue").nth(1)).toBeChecked();
  expect(writes).toEqual([]);
});

test("skipping the example interview preserves an unresolved choice", async ({page}) => {
  const writes = await setup(page);
  await enterKDNA(page);
  await page.getByTestId("nav-kdna-create").click();
  await page.getByTestId("kdna-example-start").click();
  const current = studio(page);
  await current.locator("summary").filter({hasText:/^先按材料整理，暂不访谈$/}).click();
  await current.getByRole("button", {name:"先按材料整理，暂不访谈",exact:true}).click();
  await expect(current.getByTestId("kdna-current-issue")).toContainText("当前尚未确定取舍");
  await expect(current.getByTestId("kdna-current-issue")).toContainText("当前取舍尚未确认");
  await expect(current.getByTestId("kdna-candidate").getByRole("status")).toContainText("待澄清");
  await expect(current.getByTestId("kdna-candidate").getByRole("status")).not.toContainText("已澄清");
  await current.getByRole("button", {name:"调整我的选择",exact:true}).click();
  await expect(current.getByTestId("kdna-interview")).toBeVisible();
  expect(writes).toEqual([]);
});

test("creating from a collected work saves a separate real asset and leaves the original unchanged", async ({page}) => {
  const writes = await setup(page);
  await enterKDNA(page);
  await page.getByTestId("kdna-home-library").click();
  await openPreview(page);
  await page.getByTestId("kdna-toggle-examples").click();
  await page.getByRole("button", {name:"阅读 关于证据与叙述的编辑笔记",exact:true}).click();
  const reader = page.getByTestId("kdna-reader-view");
  const original = await reader.getByTestId("kdna-library-issue").first().innerText();
  await expect(reader).toHaveAttribute("data-document-id", "editorial-notes");
  await reader.getByRole("button", {name:"复制一份再修改",exact:true}).click();
  await expect(studio(page).getByTestId("kdna-interview")).toHaveCount(0);
  const judgment = "提出解释前，先写清证据支持的范围；把团队这次新增的推断单独说明。";
  await editJudgment(page, judgment);
  const panel = await saveVersion(page, "合成派生作品：团队的证据取舍", "1.0", "借鉴编辑笔记后形成的本次判断");
  await panel.getByTestId("kdna-read-saved").click();
  await page.getByTestId("kdna-real-catalog-row").first().click();
  await expect(page.getByTestId("kdna-real-result")).toContainText(judgment);
  await page.getByTestId("kdna-real-back").click();
  await openPreview(page);
  const editorial = page.getByRole("button", {name:"阅读 关于证据与叙述的编辑笔记",exact:true});
  if (!await editorial.isVisible().catch(() => false)) await page.getByTestId("kdna-toggle-examples").click();
  await editorial.click();
  await expect(reader).toHaveAttribute("data-document-id", "editorial-notes");
  await expect(reader).toHaveAttribute("data-version", "1.0");
  await expect(reader.getByTestId("kdna-library-issue").first()).toHaveText(original, {useInnerText:true});
  await expect(reader).not.toContainText(judgment);
  expect(writes).toEqual(["POST /v1/library/author-create"]);
});

test("revising a preview example saves a separate real asset and preserves the preview at 1.0", async ({page}) => {
  const writes = await setup(page);
  await enterKDNA(page);
  await page.getByTestId("kdna-home-library").click();
  await openPreview(page);
  await page.getByTestId("kdna-toggle-examples").click();
  const library = page.getByTestId("kdna-library-view");
  await expect(library.getByTestId("kdna-library-item")).toHaveCount(4);
  await library.getByRole("button", {name:"阅读 我怎样给出有用的反馈",exact:true}).click();
  const reader = page.getByTestId("kdna-reader-view");
  await expect(reader).toHaveAttribute("data-document-id", "team-feedback");
  await expect(reader).toHaveAttribute("data-version", "1.0");
  const original = await reader.getByTestId("kdna-library-issue").first().innerText();
  await reader.getByRole("button", {name:"继续修改",exact:true}).click();
  const judgment = "反馈先核对双方看见的具体行为，再说明影响，并共同确认下一步由谁完成。";
  await editJudgment(page, judgment);
  const panel = await saveVersion(page, "我怎样给出有用的反馈（本次修改）", "1.0", "补充共同核对事实与下一步责任");
  await panel.getByTestId("kdna-read-saved").click();
  await page.getByTestId("kdna-real-catalog-row").first().click();
  await expect(page.getByTestId("kdna-real-result")).toContainText(judgment);
  await page.getByTestId("kdna-real-back").click();
  await openPreview(page);
  const feedback = library.locator('[data-testid="kdna-library-item"][data-document-id="team-feedback"]');
  await expect(feedback).toHaveAttribute("data-version", "1.0");
  await expect(feedback).not.toContainText(judgment);
  await feedback.getByRole("button", {name:"阅读 我怎样给出有用的反馈",exact:true}).click();
  await expect(reader).toHaveAttribute("data-version", "1.0");
  await expect(reader.getByTestId("kdna-library-issue").first()).toHaveText(original, {useInnerText:true});
  await expect(reader).not.toContainText(judgment);
  expect(writes).toEqual(["POST /v1/library/author-create"]);
});

test("unsaved version fields survive material checks and repeated opening until explicit cancel", async ({page}) => {
  await setup(page);
  await enterKDNA(page);
  await page.getByTestId("nav-kdna-create").click();
  await page.getByTestId("kdna-example-start").click();
  await page.getByTestId("kdna-save-open").click();
  const panel = studio(page).getByTestId("kdna-save-panel");
  await panel.getByLabel("作品名称",{exact:true}).fill("未保存的作品名称");
  await panel.getByLabel("版本说明",{exact:true}).fill("保留这次核对说明");
  await panel.locator(".kdna-studio-save-options > summary").click();
  await panel.getByLabel("版本",{exact:true}).fill("4.2");
  await panel.getByLabel("所属领域",{exact:true}).fill("研究、实践");
  await page.getByTestId("kdna-materials-open").click();
  await page.getByTestId("kdna-save-open").click();
  await page.getByTestId("kdna-save-open").click();
  await expect(panel.getByLabel("作品名称",{exact:true})).toHaveValue("未保存的作品名称");
  await expect(panel.getByLabel("版本说明",{exact:true})).toHaveValue("保留这次核对说明");
  await expect(panel.getByLabel("版本",{exact:true})).toBeVisible();
  await expect(panel.getByLabel("版本",{exact:true})).toHaveValue("4.2");
  await expect(panel.getByLabel("所属领域",{exact:true})).toHaveValue("研究、实践");
  await panel.getByRole("button",{name:"取消",exact:true}).click();
  await page.getByTestId("kdna-save-open").click();
  await expect(panel.getByLabel("作品名称",{exact:true})).toHaveValue("我的表达取舍");
  await expect(panel.getByLabel("版本说明",{exact:true})).toHaveValue("");
});
