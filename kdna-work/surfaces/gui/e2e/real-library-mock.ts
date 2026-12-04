import { readFileSync } from "node:fs";
import type { Page } from "@playwright/test";
import type { LibraryAssetEntry } from "../src/api";

export type FixtureJudgment = {
  id: string;
  question: string;
  statement: string;
  scope?: string;
  boundary?: string;
  reason?: string;
};

export const readingRoomFixtures = {
  "1.0.0": readFileSync(new URL("../../../tests/fixtures/native-060-samples/reading-room.kdna", import.meta.url)),
  "1.0.1": readFileSync(new URL("../../../tests/fixtures/native-060-samples/reading-room-revision.kdna", import.meta.url)),
} as const;

type FixtureAsset = Pick<LibraryAssetEntry, "asset_id" | "version" | "title"> &
  Partial<LibraryAssetEntry> & { judgments: FixtureJudgment[] };

export async function installRealLibraryMock(page: Page) {
  const assets: LibraryAssetEntry[] = [];
  const content = new Map<string, FixtureJudgment[]>();
  const rawReads: Array<{asset_id:string;version:string}> = [];
  const reads: Array<{ asset_id: string; version: string; mode: string; selection?: { judgment_ids: string[] } }> = [];
  const key = (assetId: string, version: string) => `${assetId}@${version}`;
  const put = ({ judgments, ...input }: FixtureAsset): LibraryAssetEntry => {
    const entry: LibraryAssetEntry = {
      ...input,
      state: "enabled",
      source: input.source || "work-authoring",
      language: input.language || "zh",
      summary: input.summary || "",
      domain: input.domain || "writing",
      keywords: input.keywords || [],
      file: input.file || `assets/${input.asset_id}@${input.version}.kdna`,
      asset_sha256: `sha256:${"a".repeat(64)}`,
      read_status: "catalog_only",
    };
    assets.unshift(entry);
    content.set(key(entry.asset_id, entry.version), judgments);
    return entry;
  };

  await page.route("**/v1/library/status", route => route.fulfill({ json: {
    ok:true, root:"/synthetic/library", index_health:"ok", schema_version:2,
    asset_count:assets.length, assets_dir:"/synthetic/library/assets",
  }}));
  await page.route(/\/v1\/library\/assets(?:\?.*)?$/, route => route.fulfill({ json:{ok:true, assets} }));
  await page.route("**/v1/library/assets/*/*/raw-bytes", async route => {
    const [id, version] = new URL(route.request().url()).pathname.split("/").slice(-3,-1).map(decodeURIComponent);
    rawReads.push({asset_id:id, version});
    const asset = assets.find(entry => entry.asset_id === id && entry.version === version);
    const bytes = readingRoomFixtures[version as keyof typeof readingRoomFixtures];
    if (asset && bytes) await route.fulfill({body:bytes,contentType:"application/octet-stream"});
    else await route.fulfill({status:404,json:{ok:false,code:"KDNA_ASSET_NOT_FOUND"}});
  });
  await page.route("**/v1/library/native-read", async route => {
    const body = route.request().postDataJSON() as (typeof reads)[number];
    reads.push(body);
    const { asset_id, version, mode, selection } = body;
    const asset = assets.find(item => item.asset_id === asset_id && item.version === version);
    if (!asset) {
      await route.fulfill({status:404, json:{ok:false, code:"KDNA_ASSET_NOT_FOUND"}});
      return;
    }
    const judgments = content.get(key(asset_id,version)) || [];
    const selected = judgments.filter(item => selection?.judgment_ids.includes(item.id));
    const snapshot_id = `section-snapshot:${asset_id}:${version}`;
    const catalog = judgments.map(item => ({judgment_id:item.id,focus:item.question}));
    const closure = selected.flatMap(({ id,question,statement,scope,boundary,reason }) => [
      {role:"judgment",target:{id},value:{
        focus:question,subject:{statement:asset.title},scope:{statement:scope || ""},
        boundaries:boundary ? {state:"present",statement:boundary} : {state:"none"},
        exceptions:{state:"none"},misuse:{state:"none"},
      }},
      {role:"result",target:{id},owner_judgment_id:id,value:{value:{kind:"text",value:statement}}},
      ...(reason ? [{role:"method_component",target:{id:`method:${id}`},owner_judgment_id:id,value:{role:"方法说明",statement:reason}}] : []),
    ]);

    await route.fulfill({json:{
      ok:true,channel:"read_envelope",snapshot_id,selection,
      status:mode === "exact_selection" ? "ready" : "catalog_only",
      asset:{asset_id,asset_version:version},catalog,
      envelope:{
        digests:{A:{observed:asset.asset_sha256}},
        content:mode === "exact_selection" ? {closure} : {catalog},
      },
    }});
  });

  return { assets, reads, rawReads, put, judgments: (id:string, version:string) => content.get(key(id,version)) || [] };
}
