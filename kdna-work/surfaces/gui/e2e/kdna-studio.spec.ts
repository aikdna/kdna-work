import { test, expect } from "./fixtures";
import { assertSubpageChrome } from "./subpage-contract";
import { installRealLibraryMock, readingRoomFixtures } from "./real-library-mock";
import type { Page } from "@playwright/test";
import type { StudioDraftSession, StudioJudgment } from "../src/components/KdnaStudioTypes";
import type { CreateStudioSessionRequest, StudioTurnRequest, PublishStudioRequest } from "../src/api/creationStudio";

const asset = {
  asset_id:"asset:reading-room-fixture", version:"1.0.0", title:"Reading room rules",
  judgments:[
    {id:"judgment:due",question:"When is a loan due?",statement:"A loan due on a closed day may be returned on the next open day."},
    {id:"judgment:renew",question:"When can a loan be renewed?",statement:"Renew a loan once if nobody else has reserved the same item."},
  ],
};
const revisedRule = "Confirm the next open day with the published calendar before changing a due date.";
const studio = (page:Page) => page.getByTestId("kdna-studio");
const editor = (page:Page) => studio(page).getByTestId("kdna-judgment-editor");
const save = (page:Page) => studio(page).getByTestId("kdna-save-panel");
const setChannels = async (page:Page, desired:string[]) => {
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
const pathSetup: Record<string,{channels:string[]; research?:boolean}> = {
  interview:{channels:["interview"]},
  materials:{channels:["materials"]},
  data_interview:{channels:["interview","materials"]},
  research:{channels:["materials"], research:true},
  work_records:{channels:["ideas"]},
  revise_or_derive:{channels:["revise"]},
};
const start = async (page:Page,path="interview") => {
  await page.getByTestId("kdna-step1-next").click();
  await expect(page.getByTestId("kdna-create-step2")).toBeVisible();
  const plan = pathSetup[path] || pathSetup.interview;
  await setChannels(page, plan.channels);
  if (plan.channels.includes("materials")) {
    await page.getByTestId(plan.research ? "kdna-entry-ownership-research" : "kdna-entry-ownership-works").click();
  }
};
const writesOf = (log:Array<{action:string}>,action:string) => log.filter(row => row.action === action);

async function setup(page:Page) {
  await page.setViewportSize({width:1280,height:810});
  const lib = await installRealLibraryMock(page);
  const sessions = new Map<string,StudioDraftSession>();
  const log: Array<{action:string; body:unknown}> = [];
  await page.route(/\/v1\/kdna\/studio\/sessions(?:\/.*)?$/, async route => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    const [,encodedId,action,judgmentId] = /\/sessions(?:\/([^/]+)(?:\/([^/]+)(?:\/([^/]+))?)?)?$/.exec(url.pathname) || [];
    const draftId = decodeURIComponent(encodedId || "");
    const raw = route.request().postData();
    const body = raw && raw[0] === "{" ? JSON.parse(raw) : {};
    if (!draftId && method === "GET") {
      const list = [...sessions.values()].map(session => ({
        ...session, judgment_count:session.judgments.length, material_count:session.materials.length,
        adopted_count:session.judgments.filter(j => j.adoption === "personal").length,
      }));
      await route.fulfill({json:{ok:true,sessions:list}});
      return;
    }
    if (!draftId && method === "POST") {
      const request = body as CreateStudioSessionRequest;
      log.push({action:"create",body:request});
      const parent = request.source_asset_id ? {
        asset_id:request.source_asset_id,version:request.source_asset_version!,title:request.source_asset_title!,
        mode:request.revision_mode || "revise" as const,next_version:"1.0.1",
      } : null;
      const session:StudioDraftSession = {
        draft_id:`draft-${sessions.size+1}`, starting_path:request.starting_path,
        epistemic_mode:request.epistemic_mode || "interview", title:request.title || parent?.title || "Local draft",
        domain:request.domain || "writing", summary:"", keywords:[], worldview:[], value_order:[], materials:[], sources:[],
        research_authorized:false,research_plan:null,source_asset:parent,pending_question_card:null,published_asset:null,
        messages:request.opening_text ? [{id:"opening",role:"user",text:request.opening_text}] : [],
        judgments:parent ? lib.judgments(parent.asset_id,parent.version).map(({id,question,statement}) => ({
          id,focus:question,statement,form:"rule",answer_kind:"guidance",reasons:[],applies_when:"",
          boundaries:"",exceptions:[],misuse:[],source_refs:[],quotes:[],quote_verified:false,
          adoption:"personal",origin:"user_authored",
        })) : [],
        updated_at:"2026-12-04T00:00:00Z",
      };
      sessions.set(session.draft_id,session);
      await route.fulfill({json:{ok:true,session}});
      return;
    }
    const session = sessions.get(draftId);
    if (!session) {
      await route.fulfill({status:404,json:{ok:false,code:"draft_missing"}});
      return;
    }
    if (method === "GET") {
      await route.fulfill({json:{ok:true,session}});
      return;
    }
    log.push({action:action || method,body});
    const isRevision = session.source_asset?.mode === "revise";
    const diff = isRevision ? {
      base_asset_id:session.source_asset?.asset_id,base_version:"1.0.0",target_version:"1.0.1",
      added:[],modified:[{id:"judgment:due",focus:"When is a loan due?",after:revisedRule}],
      withdrawn:[],unchanged_count:1,summary_lines:["Changed the due-day rule."],
    } : undefined;
    const result:Record<string,unknown> = {ok:true,session};
    if (action === "judgments" && method === "POST") {
      const judgment = {id:"judgment:due",origin:"user_authored",...body} as StudioJudgment;
      session.judgments.push(judgment);
      result.judgment = judgment;
    } else if (action === "judgments" && method === "PATCH") {
      const judgment = session.judgments.find(j => j.id === decodeURIComponent(judgmentId || ""));
      if (judgment) Object.assign(judgment,body);
      result.judgment = judgment;
    } else if (action === "authorize-research") {
      session.research_authorized = true;
      session.research_plan = body;
    } else if (action === "turn") {
      const input = body as StudioTurnRequest;
      if (input.message) session.messages.push({id:`turn-user-${session.messages.length}`,role:"user",text:input.message});
      session.pending_question_card = null;
      session.messages.push({id:`turn-assistant-${session.messages.length}`,role:"assistant",text:"This choice is still open."});
      result.session = session;
      result.pending_question_card = null;
    } else if (action === "preview-kdna") {
      Object.assign(result,{
        bytes_b64:readingRoomFixtures[isRevision ? "1.0.1" : "1.0.0"].toString("base64"),
        filename:"reading-room.kdna", byte_size:readingRoomFixtures["1.0.0"].length, diagnostics:[], diff_summary:diff,
      });
    } else if (action === "publish") {
      const input = body as PublishStudioRequest;
      const entry = lib.put({
        ...asset, title:input.title || session.title, version:input.version || "1.0.0",
        judgments:session.judgments.map(j => ({id:j.id,question:j.focus,statement:j.statement})),
      });
      Object.assign(result,{
        asset_id:entry.asset_id,version:entry.version,file:entry.file,sha256:"a".repeat(64),entry,diff_summary:diff,
      });
    } else if (method === "PATCH") {
      Object.assign(session,body);
    } else if (method === "DELETE") {
      sessions.delete(draftId);
    } else {
      await route.fulfill({status:400,json:{ok:false,code:"fixture_request_unexpected"}});
      return;
    }
    await route.fulfill({json:result});
  });
  return {lib,sessions,log};
}

async function enter(page:Page) {
  await page.getByTestId("rail-mode-kdna").click();
  await expect(page.getByTestId("kdna-real-library-section")).toBeVisible();
  await page.getByTestId("nav-kdna-create").click();
  await expect(page.getByTestId("kdna-creation")).toBeVisible();
}

async function begin(page:Page, path = "interview") {
  await page.getByTestId("kdna-step1-title").fill(asset.title);
  await start(page,path);
  await page.getByTestId("kdna-create-submit").click();
  await expect(studio(page)).toHaveAttribute("data-starting-path",path);
}

async function addRule(page:Page) {
  await studio(page).getByTestId("kdna-add-judgment").click();
  await editor(page).getByTestId("kdna-editor-focus").fill(asset.judgments[0].question);
  await editor(page).getByTestId("kdna-editor-statement").fill(asset.judgments[0].statement);
  await editor(page).getByTestId("kdna-editor-save").click();
  await expect(studio(page).getByTestId("kdna-judgment-list")).toContainText(asset.judgments[0].question);
}

async function openRegisteredAsset(page:Page) {
  await page.getByTestId("nav-kdna-library").click();
  await page.getByTestId("kdna-real-asset-row").filter({hasText:asset.title}).click();
  const reader = page.getByTestId("kdna-real-reader");
  await reader.getByTestId("kdna-reader-entry-judgment").click();
  return reader;
}

test("the Studio keeps initial input until explicitly starting a durable draft", async ({page}) => {
  const data = await setup(page);
  await page.goto("/");
  await enter(page);
  await start(page,"interview");
  const field = page.getByTestId("kdna-entry-opening-input");
  await field.fill("A shared opening question for the reading room.");
  await page.getByTestId("kdna-back-creation-home").click();
  await start(page,"interview");
  await expect(field).toHaveValue("A shared opening question for the reading room.");
  expect(data.log).toEqual([]);
  await page.getByTestId("kdna-create-submit").click();
  await expect(studio(page)).toContainText("A shared opening question for the reading room.");
  await page.getByTestId("kdna-back-creation-home").click();
  await expect(page.getByTestId("kdna-draft-list")).toBeVisible();
  await page.getByTestId("kdna-resume").click();
  await expect(studio(page)).toContainText("A shared opening question for the reading room.");
  expect(writesOf(data.log,"create")).toHaveLength(1);
  expect(data.lib.assets).toHaveLength(0);
});

test("all six starting paths have a distinct entry and wait for input", async ({page}) => {
  const data = await setup(page);
  await page.goto("/");
  await enter(page);
  const paths = {interview:"kdna-entry-opening-input",materials:"kdna-entry-dropzone",
    data_interview:"kdna-entry-ownership-works",research:"kdna-entry-research-k05",
    work_records:"kdna-work-records-picker",revise_or_derive:"kdna-revise-derive-picker"};
  for (const [path,control] of Object.entries(paths)) {
    await start(page,path);
    await expect(page.getByTestId(control)).toBeVisible();
    await assertSubpageChrome(page,path,"required");
    await page.getByTestId("kdna-back-creation-home").click();
  }
  expect(data.log).toEqual([]);
});

test("research refuses an invalid URL and records explicit authorization before sending", async ({page}) => {
  const data = await setup(page);
  await page.goto("/");
  await enter(page);
  await start(page,"research");
  const urls = page.getByTestId("kdna-entry-research-urls");
  await urls.fill("not-a-url");
  await page.getByTestId("kdna-create-submit").click();
  await expect(page.getByTestId("kdna-entry-error")).toBeVisible();
  expect(data.log).toEqual([]);
  await urls.fill("https://example.org/public-catalog");
  await page.getByTestId("kdna-entry-opening-input").fill("Review this public catalogue.");
  await page.getByTestId("kdna-create-submit").click();
  await expect(studio(page).getByTestId("kdna-research-gate")).toBeVisible();
  expect(writesOf(data.log,"authorize-research")).toHaveLength(0);
  expect(writesOf(data.log,"turn")).toHaveLength(0);
  await studio(page).getByTestId("kdna-research-authorize-btn").click();
  await expect(studio(page).getByTestId("kdna-research-authorized-badge")).toBeVisible();
  expect(writesOf(data.log,"authorize-research")).toEqual([
    {action:"authorize-research",body:expect.objectContaining({approved:true,urls:["https://example.org/public-catalog"]})},
  ]);
});

test("a manually authored draft publishes once and reopens its registered original after reload", async ({page}) => {
  const data = await setup(page);
  await page.goto("/");
  await enter(page);
  await begin(page);
  await addRule(page);
  await page.getByTestId("kdna-save-open").click();
  expect(data.lib.assets).toHaveLength(0);
  await save(page).getByTestId("kdna-save-confirm").click();
  await expect(save(page).getByTestId("kdna-read-saved")).toBeVisible();
  expect(writesOf(data.log,"publish")).toHaveLength(1);
  expect(data.lib.assets).toHaveLength(1);
  await page.reload();
  await page.getByTestId("rail-mode-kdna").click();
  const reader = await openRegisteredAsset(page);
  await expect(reader.getByRole("option",{name:/When is a loan due/})).toBeVisible();
  await expect(reader).toContainText(asset.judgments[0].statement);
});

test("switching modes keeps unsent Work content and the already-created Studio draft separate", async ({page}) => {
  const data = await setup(page);
  await page.goto("/");
  const work = page.getByTestId("composer-wrap").getByRole("textbox");
  await work.fill("Unsent Work task.");
  await enter(page);
  await begin(page);
  await addRule(page);
  // The Studio auto-starts one opening turn for a fresh blank interview; switching modes and
  // resuming the draft must not start extra turns or lose either the draft or the Work text.
  await expect.poll(()=>writesOf(data.log,"turn").length).toBe(1);
  const turnsAfterCreate = writesOf(data.log,"turn").length;
  await page.getByTestId("rail-mode-work").click();
  await expect(work).toHaveValue("Unsent Work task.");
  await page.getByTestId("rail-mode-kdna").click();
  await page.getByTestId("nav-kdna-create").click();
  await page.getByTestId("kdna-resume").click();
  await expect(studio(page).getByTestId("kdna-judgment-list")).toContainText(asset.judgments[0].question);
  expect(writesOf(data.log,"turn")).toHaveLength(turnsAfterCreate);
});

test("the registered Reader searches the original and shows only the chosen judgment", async ({page}) => {
  const data = await setup(page);
  data.lib.put(asset);
  await page.goto("/");
  await page.getByTestId("rail-mode-kdna").click();
  const reader = await openRegisteredAsset(page);
  const search = reader.getByTestId("kdna-reader-search-input");
  await search.fill("renewed");
  await expect(reader.getByRole("option")).toHaveCount(1);
  await reader.getByRole("option",{name:/can a loan be renewed/}).click();
  const stage = reader.getByTestId("kdna-reader-judgment-stage");
  await expect(stage).toContainText(asset.judgments[1].statement);
  await expect(stage).not.toContainText(asset.judgments[0].statement);
  expect(data.lib.rawReads).toContainEqual({asset_id:asset.asset_id,version:asset.version});
  expect(data.log).toEqual([]);
});

test("a Studio question stays conversational without adopting a judgment", async ({page}) => {
  const data = await setup(page);
  await page.goto("/");
  await enter(page);
  await begin(page);
  await studio(page).getByTestId("kdna-studio-composer-input").fill("What should we do?");
  await studio(page).getByTestId("kdna-studio-send-btn").click();
  await expect(studio(page)).toContainText("What should we do?");
  await expect(studio(page)).toContainText("This choice is still open.");
  // M1 removed the forced A/B/Neither dilemma card; the question stays in the conversation
  // without silently adopting a judgment or publishing an asset.
  await expect(studio(page).getByTestId("kdna-dilemma-card")).toHaveCount(0);
  await expect(studio(page).getByTestId("kdna-dilemma-submit")).toHaveCount(0);
  expect(writesOf(data.log,"turn").at(-1)?.body).toMatchObject({message:"What should we do?"});
  expect(data.lib.assets).toHaveLength(0);
  expect([...data.sessions.values()][0].judgments).toHaveLength(0);
});

test("a derivation retains its lineage and does not overwrite the original", async ({page}) => {
  const data = await setup(page);
  data.lib.put(asset);
  await page.goto("/");
  await enter(page);
  await start(page,"revise_or_derive");
  await page.getByTestId("kdna-lineage-mode-derive").click();
  await page.getByTestId(`kdna-revise-pick-${asset.asset_id}`).click();
  await expect(studio(page).getByTestId("kdna-studio-lineage-banner")).toContainText(asset.title);
  expect(writesOf(data.log,"create")).toEqual([{action:"create",body:expect.objectContaining({
    source_asset_id:asset.asset_id,source_asset_version:"1.0.0",revision_mode:"derive",
  })}]);
  expect(data.lib.assets).toHaveLength(1);
  expect(writesOf(data.log,"publish")).toHaveLength(0);
});

test("a revision requires its version diff and leaves both originals readable", async ({page}) => {
  const data = await setup(page);
  data.lib.put(asset);
  await page.goto("/");
  await enter(page);
  await start(page,"revise_or_derive");
  await page.getByTestId(`kdna-revise-pick-${asset.asset_id}`).click();
  await studio(page).getByTestId("kdna-edit-judgment:due").click();
  await editor(page).getByTestId("kdna-editor-statement").fill(revisedRule);
  await editor(page).getByTestId("kdna-editor-save").click();
  await page.getByTestId("kdna-save-open").click();
  await expect(save(page).getByTestId("kdna-save-diff-summary")).toBeVisible();
  await expect(save(page).getByTestId("kdna-save-confirm")).toBeDisabled();
  await save(page).getByTestId("kdna-save-diff-confirm").check();
  await save(page).getByTestId("kdna-save-confirm").click();
  await expect(save(page).getByTestId("kdna-read-saved")).toBeVisible();
  const reader = await openRegisteredAsset(page);
  await expect(reader).toContainText(revisedRule);
  await page.getByTestId("kdna-real-back").click();
  await page.getByTestId("kdna-real-version-select").selectOption("1.0.0");
  await page.getByTestId("kdna-real-asset-row").filter({hasText:asset.title}).click();
  await reader.getByTestId("kdna-reader-entry-judgment").click();
  await expect(reader).toContainText(asset.judgments[0].statement);
  expect(data.lib.rawReads).toEqual(expect.arrayContaining([
    {asset_id:asset.asset_id,version:"1.0.0"},{asset_id:asset.asset_id,version:"1.0.1"},
  ]));
});

test("closing the save drawer preserves version text until leaving the draft", async ({page}) => {
  const data = await setup(page);
  await page.goto("/");
  await enter(page);
  await begin(page);
  await addRule(page);
  await page.getByTestId("kdna-save-open").click();
  const note = save(page).locator("textarea").first();
  await note.fill("A note about the return policy.");
  await page.getByTestId("kdna-materials-open").click();
  await expect(studio(page).getByTestId("kdna-materials")).toBeVisible();
  await page.getByTestId("kdna-save-open").click();
  await expect(note).toHaveValue("A note about the return policy.");
  expect(writesOf(data.log,"publish")).toHaveLength(0);
});
