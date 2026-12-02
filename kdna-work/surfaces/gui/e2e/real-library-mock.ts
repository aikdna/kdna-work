import type { Page } from "@playwright/test";

export type RealLibraryCreate = {
  asset_id: string;
  title: string;
  version: string;
};

export type RealLibraryMock = {
  assets: Array<Record<string, any>>;
  creates: RealLibraryCreate[];
  setFail: (fail: boolean) => void;
};

/**
 * Synthetic author-create/read routes for the hermetic browser gate.
 *
 * Register this AFTER any `/v1/library/**` catch-all: Playwright resolves the
 * most recently registered matching route first. It never contacts a backend.
 */
export async function installRealLibraryMock(page: Page): Promise<RealLibraryMock> {
  const assets: Array<Record<string, any>> = [];
  const creates: RealLibraryCreate[] = [];
  const content = new Map<string, {title: string; question: string; judgment: string}>();
  let fail = false;

  await page.route("**/v1/library/status", async route => {
    await route.fulfill({json:{
      ok:true,
      root:"/synthetic/library",
      index_health:"ok",
      schema_version:2,
      asset_count:assets.length,
      assets_dir:"/synthetic/library/assets",
    }});
  });
  await page.route("**/v1/library/assets**", async route => {
    await route.fulfill({json:{ok:true,assets}});
  });
  await page.route("**/v1/library/author-create", async route => {
    const body = route.request().postDataJSON() as {asset_id:string;draft:any};
    const draft = body.draft || {};
    const issue = draft.issues?.[0] || {};
    creates.push({asset_id:body.asset_id,title:draft.title || "",version:String(draft.version || "")});
    if (fail) {
      await route.fulfill({json:{
        ok:false,
        code:"KDNA_AUTHORING_CREATE_FAILED",
        error:"synthetic create failure",
        detail:{create:{ok:false,error:"KDNA_CLI_UNAVAILABLE"}},
      }});
      return;
    }
    const version = /^\d+\.\d+$/.test(String(draft.version || "")) ? `${draft.version}.0` : String(draft.version || "1.0.0");
    const entry = {
      asset_id:body.asset_id,
      version,
      title:draft.title || "未命名",
      summary:draft.summary || "",
      domain:draft.domain || "",
      language:"zh",
      keywords:[],
      state:"enabled",
      source:"work-authoring",
      file:`assets/${body.asset_id}@${version}.kdna`,
      asset_sha256:`sha256:${"a".repeat(64)}`,
      read_status:"catalog_only",
    };
    assets.unshift(entry);
    content.set(body.asset_id, {
      title:entry.title,
      question:issue.question || "问题",
      judgment:issue.judgment || "判断",
    });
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
  await page.route("**/v1/library/native-read", async route => {
    const body = route.request().postDataJSON() as {asset_id:string;version:string;mode?:string;selection?:{judgment_ids?:string[]}};
    const asset = assets.find(item => item.asset_id === body.asset_id && item.version === body.version) || {};
    const text = content.get(body.asset_id) || {title:"未命名",question:"问题",judgment:"判断"};
    const snapshot = "section-snapshot:journey-e2e";
    if (body.mode === "exact_selection") {
      const id = body.selection?.judgment_ids?.[0] || "opening";
      await route.fulfill({json:{
        ok:true,
        channel:"read_envelope",
        status:"ready",
        snapshot_id:snapshot,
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
      ok:true,
      channel:"read_envelope",
      status:"catalog_only",
      asset:{asset_id:body.asset_id,asset_version:body.version},
      snapshot_id:snapshot,
      catalog:[{judgment_id:"opening",focus:text.question}],
      envelope:{
        digests:{A:{observed:asset.asset_sha256 || `sha256:${"a".repeat(64)}`}},
        content:{catalog:[{judgment_id:"opening",focus:text.question}]},
      },
    }});
  });
  return {assets,creates,setFail:(value:boolean) => {fail = value;}};
}
