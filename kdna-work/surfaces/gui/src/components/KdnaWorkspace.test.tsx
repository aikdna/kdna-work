import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { initI18n } from "../i18n";
import { KdnaWorkspace, type CreationStudioSeed } from "./KdnaWorkspace";

beforeEach(async () => {
  await initI18n().changeLanguage("zh");
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const SAMPLE_SESSION = {
  draft_id: "draft-persisted-1",
  starting_path: "interview",
  epistemic_mode: "interview",
  title: "代码评审标准草稿",
  summary: "明确双人评审与快速合并的边界",
  domain: "工程评审",
  keywords: [],
  worldview: [],
  value_order: [],
  materials: [],
  sources: [],
  research_authorized: false,
  research_plan: null,
  source_asset: null,
  messages: [],
  pending_question_card: null,
  judgments: [
    {
      id: "j:1",
      focus: "小改动需要双人评审吗？",
      statement: "仅限文案和注释的小改动允许单人评审后合并。",
      reasons: [],
      applies_when: "PR 小于 30 行且无逻辑变动",
      boundaries: "",
      exceptions: [],
      misuse: [],
      source_refs: [],
      quotes: [],
      quote_verified: true,
      adoption: "personal",
    },
  ],
  published_asset: null,
  updated_at: "2026-12-03T02:20:00Z",
};

describe("KdnaWorkspace Two-Step Creation Card, Combinable Channels, Persistence & Voice Cleanup", () => {
  it("renders two-step minimalist creation card with zero ghost draft, 4 combinable channels in Step 2, and resumes persisted drafts", async () => {
    const postCalls: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = (init?.method || "GET").toUpperCase();
        if (String(url).endsWith("/v1/kdna/studio/sessions") && method === "POST") {
          postCalls.push(JSON.parse(String(init?.body)));
        }
        if (String(url).endsWith("/v1/kdna/studio/sessions") && method === "GET") {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              sessions: [
                {
                  draft_id: "draft-persisted-1",
                  starting_path: "interview",
                  epistemic_mode: "interview",
                  title: "代码评审标准草稿",
                  judgment_count: 1,
                  adopted_count: 1,
                  material_count: 0,
                  updated_at: "2026-12-03T02:20:00Z",
                },
              ],
            }),
          };
        }
        if (String(url).endsWith("/v1/kdna/studio/sessions/draft-persisted-1") && method === "GET") {
          return { ok: true, json: async () => ({ ok: true, session: SAMPLE_SESSION }) };
        }
        return { ok: true, json: async () => ({ ok: true, assets: [] }) };
      }),
    );

    render(<KdnaWorkspace active assetRequest={{ key: 1, view: "create" }} />);

    // Step 1 renders title + domain presets and creates ZERO ghost drafts
    expect(await screen.findByTestId("kdna-create-step1")).toBeTruthy();
    expect(screen.getByTestId("kdna-step1-title")).toBeTruthy();
    expect(screen.getByTestId("kdna-step1-domain")).toBeTruthy();
    expect(postCalls).toHaveLength(0);

    // No retired stub personal/example cards or 6-card maze
    expect(screen.queryByTestId("kdna-start-personal")).toBeNull();
    expect(screen.queryByTestId("kdna-example-start")).toBeNull();
    expect(screen.queryByTestId("kdna-start-interview")).toBeNull();

    // Advance to Step 2 and verify all 4 combinable channels
    fireEvent.click(screen.getByTestId("kdna-step1-next"));
    expect(await screen.findByTestId("kdna-create-step2")).toBeTruthy();
    expect(screen.getByTestId("kdna-channel-interview")).toBeTruthy();
    expect(screen.getByTestId("kdna-channel-ideas")).toBeTruthy();
    expect(screen.getByTestId("kdna-channel-materials")).toBeTruthy();
    expect(screen.getByTestId("kdna-channel-revise")).toBeTruthy();
    expect(postCalls).toHaveLength(0);

    // Return to Step 1 and resume persisted draft into Split-Pane Studio
    fireEvent.click(screen.getByTestId("kdna-step2-edit-meta"));
    const draftRow = await screen.findByTestId("kdna-draft-row-draft-persisted-1");
    expect(draftRow.textContent).toContain("代码评审标准草稿");
    fireEvent.click(screen.getByTestId("kdna-resume"));
    expect(await screen.findByTestId("kdna-studio")).toBeTruthy();
    expect((screen.getByTestId("kdna-draft-title-input") as HTMLInputElement).value).toBe("代码评审标准草稿");
  });

  it("shows graceful offline banner when studio sessions endpoint is unreachable", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (String(url).includes("/v1/kdna/studio/sessions")) {
          throw new Error("ECONNREFUSED");
        }
        return { ok: true, json: async () => ({ ok: true, assets: [] }) };
      }),
    );

    render(<KdnaWorkspace active assetRequest={{ key: 1, view: "create" }} />);
    expect(await screen.findByTestId("kdna-drafts-offline")).toBeTruthy();
  });

  it("supports blank-start interview path without requiring materials", async () => {
    const postCalls: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = (init?.method || "GET").toUpperCase();
        if (String(url).endsWith("/v1/kdna/studio/sessions") && method === "POST") {
          postCalls.push(JSON.parse(String(init?.body)));
          return {
            ok: true,
            json: async () => ({ ok: true, session: { ...SAMPLE_SESSION, judgments: [] } }),
          };
        }
        return { ok: true, json: async () => ({ ok: true, sessions: [], assets: [] }) };
      }),
    );

    render(<KdnaWorkspace active assetRequest={{ key: 1, view: "create" }} />);
    fireEvent.click(await screen.findByTestId("kdna-step1-next"));
    fireEvent.click(screen.getByTestId("kdna-create-submit"));

    expect(await screen.findByTestId("kdna-studio")).toBeTruthy();
    expect(postCalls[0]).toMatchObject({
      starting_path: "interview",
      epistemic_mode: "interview",
    });
  });

  it("distills selected Work sessions via POST /v1/kdna/create/from-sessions", async () => {
    const fromSessionBodies: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (String(url).endsWith("/v1/sessions")) {
          return {
            ok: true,
            json: async () => ({
              sessions: [
                {
                  session_id: "sess-work-1",
                  title: "重构代码评审规范",
                  workspace: "/ws",
                  agent: "cowork",
                  model: "test",
                  mode: "interactive",
                  updated_at: "2026-12-03T01:00:00Z",
                  messages: 12,
                },
              ],
            }),
          };
        }
        if (String(url).endsWith("/v1/super-assistant/sessions")) {
          return { ok: true, json: async () => ({ ok: true, sessions: [] }) };
        }
        if (String(url).endsWith("/v1/kdna/create/from-sessions")) {
          fromSessionBodies.push(JSON.parse(String(init?.body)));
          return {
            ok: true,
            json: async () => ({
              ok: true,
              session: { ...SAMPLE_SESSION, starting_path: "work_records", epistemic_mode: "works" },
              imported_sessions: 1,
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true, sessions: [], assets: [] }) };
      }),
    );

    render(<KdnaWorkspace active assetRequest={{ key: 1, view: "create" }} />);
    fireEvent.click(await screen.findByTestId("kdna-step1-next"));
    fireEvent.click(screen.getByTestId("kdna-channel-ideas"));
    fireEvent.click(screen.getByTestId("kdna-channel-interview"));
    const row = await screen.findByTestId("kdna-work-session-sess-work-1");
    fireEvent.click(row);
    fireEvent.click(screen.getByTestId("kdna-create-submit"));

    expect(await screen.findByTestId("kdna-studio")).toBeTruthy();
    expect(fromSessionBodies).toEqual([expect.objectContaining({ session_ids: ["sess-work-1"] })]);
  });

  it("prioritizes continuing same-domain works in revise_or_derive and excludes online-licensed assets", async () => {
    const createBodies: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = (init?.method || "GET").toUpperCase();
        if (String(url).includes("/v1/library/assets")) {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              assets: [
                {
                  asset_id: "asset:work:writing",
                  version: "1.0.2",
                  title: "表达判断指南",
                  domain: "内容创作",
                  source: "work-authoring",
                },
                {
                  asset_id: "asset:store:locked",
                  version: "1.0.0",
                  title: "在线授权课程判断",
                  domain: "内容创作",
                  source: "online-license",
                },
              ],
            }),
          };
        }
        if (String(url).includes("/v1/library/personal")) {
          return { ok: true, json: async () => ({ ok: true, assets: [] }) };
        }
        if (String(url).endsWith("/v1/kdna/studio/sessions") && method === "POST") {
          createBodies.push(JSON.parse(String(init?.body)));
          return {
            ok: true,
            json: async () => ({
              ok: true,
              session: {
                ...SAMPLE_SESSION,
                starting_path: "revise_or_derive",
                epistemic_mode: "works",
                source_asset: {
                  asset_id: "asset:work:writing",
                  version: "1.0.2",
                  title: "表达判断指南",
                  mode: "revise",
                  next_version: "1.0.3",
                },
              },
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true, sessions: [], assets: [] }) };
      }),
    );

    render(<KdnaWorkspace active assetRequest={{ key: 1, view: "create" }} />);
    fireEvent.click(await screen.findByTestId("kdna-step1-next"));
    fireEvent.click(screen.getByTestId("kdna-channel-revise"));

    // Online-licensed asset is excluded with explicit notice inside the revise/derive picker
    const picker = await screen.findByTestId("kdna-revise-derive-picker");
    expect(within(picker).getByTestId("kdna-revise-online-excluded")).toBeTruthy();
    expect(within(picker).queryByText("在线授权课程判断")).toBeNull();

    // Continue revising existing work CTA is prominent
    const reviseBtn = await screen.findByTestId("kdna-revise-pick-asset:work:writing");
    expect(reviseBtn.textContent).toContain("继续修订《表达判断指南》");
    fireEvent.click(reviseBtn);

    expect(await screen.findByTestId("kdna-studio")).toBeTruthy();
    expect(createBodies[0]).toMatchObject({
      starting_path: "revise_or_derive",
      source_asset_id: "asset:work:writing",
      source_asset_version: "1.0.2",
      revision_mode: "revise",
    });
  });

  it("consumes cross-seam initialSeed from Notes bucket and launches pre-seeded Studio in 1 click", async () => {
    const createBodies: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = (init?.method || "GET").toUpperCase();
        if (String(url).endsWith("/v1/kdna/studio/sessions") && method === "POST") {
          createBodies.push(JSON.parse(String(init?.body)));
          return {
            ok: true,
            json: async () => ({
              ok: true,
              session: { ...SAMPLE_SESSION, starting_path: "materials", domain: "产品设计" },
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true, sessions: [], assets: [] }) };
      }),
    );

    const onSeedConsumed = vi.fn();
    const seed: CreationStudioSeed = {
      startingPath: "materials",
      domainName: "产品设计",
      noteItems: [
        { id: "n-1", text: "设置项超过 5 个时必须分组折叠", originalText: "设置项超过 5 个时必须分组折叠", domainName: "产品设计" },
      ],
    };

    render(
      <KdnaWorkspace
        active
        assetRequest={{ key: 1, view: "create" }}
        initialSeed={seed}
        onSeedConsumed={onSeedConsumed}
      />,
    );

    expect(await screen.findByTestId("kdna-studio")).toBeTruthy();
    await waitFor(() => expect(onSeedConsumed).toHaveBeenCalledTimes(1));
    expect(createBodies[0]).toMatchObject({
      starting_path: "materials",
      domain: "产品设计",
      note_items: seed.noteItems,
    });
  });

  it("prompts to save spoken utterances to local Notes before deleting a draft with voice messages", async () => {
    const deleteCalls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = (init?.method || "GET").toUpperCase();
        const u = String(url);
        if (u.endsWith("/v1/kdna/studio/sessions") && method === "GET") {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              sessions: [
                {
                  draft_id: "draft-voice-1",
                  starting_path: "interview",
                  epistemic_mode: "interview",
                  title: "语音访谈草稿",
                  judgment_count: 0,
                  adopted_count: 0,
                  material_count: 0,
                  has_voice_messages: true,
                  voice_message_count: 1,
                  updated_at: "2026-12-03T02:20:00Z",
                },
              ],
            }),
          };
        }
        if (u.endsWith("/v1/kdna/studio/sessions/draft-voice-1") && method === "GET") {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              session: {
                ...SAMPLE_SESSION,
                draft_id: "draft-voice-1",
                title: "语音访谈草稿",
                messages: [
                  {
                    id: "mv-1",
                    role: "user",
                    text: "口述核心观点：先对齐边界再做排期。",
                    audio_id: "aud-1",
                    audio_ext: "m4a",
                    audio_duration_ms: 5100,
                  },
                ],
              },
            }),
          };
        }
        if (u.endsWith("/v1/kdna/studio/sessions/draft-voice-1") && method === "DELETE") {
          deleteCalls.push(u);
          return { ok: true, json: async () => ({ ok: true }) };
        }
        return { ok: true, json: async () => ({ ok: true, assets: [] }) };
      }),
    );

    render(<KdnaWorkspace active assetRequest={{ key: 1, view: "create" }} />);
    await screen.findByTestId("kdna-draft-row-draft-voice-1");
    fireEvent.click(screen.getByTestId("kdna-delete-draft-draft-voice-1"));

    // Proactive modal appears instead of silent deletion
    expect(await screen.findByTestId("kdna-voice-delete-modal")).toBeTruthy();
    expect(deleteCalls).toHaveLength(0);

    fireEvent.click(screen.getByTestId("kdna-voice-delete-save-btn"));
    await waitFor(() => expect(deleteCalls).toHaveLength(1));
    await waitFor(() => expect(screen.queryByTestId("kdna-voice-delete-modal")).toBeNull());
  });

  it("M2: lists persisted Master Vaults in Channel 4 and launches 1-click next-version iteration", async () => {
    const iterateCalls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = (init?.method || "GET").toUpperCase();
        const u = String(url);
        if (u.endsWith("/v1/kdna/studio/vaults") && method === "GET") {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              vaults: [
                {
                  asset_uid: "vault-release-01",
                  asset_id: "asset:work:release-gov",
                  title: "高可靠上线治理体系",
                  domain: "软件工程",
                  tier: 2,
                  current_version: "1.0.0",
                  audio_count: 3,
                  source_count: 5,
                  release_count: 1,
                  raw_claims_count: 12,
                },
              ],
            }),
          };
        }
        if (u.endsWith("/v1/kdna/studio/vaults/vault-release-01/iterate") && method === "POST") {
          iterateCalls.push(u);
          return {
            ok: true,
            json: async () => ({
              ok: true,
              session: {
                ...SAMPLE_SESSION,
                draft_id: "draft-iter-2",
                title: "高可靠上线治理体系",
                vault_uid: "vault-release-01",
                tier: 2,
              },
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true, sessions: [], assets: [] }) };
      }),
    );

    render(<KdnaWorkspace active assetRequest={{ key: 1, view: "create" }} />);
    fireEvent.click(await screen.findByTestId("kdna-step1-next"));
    fireEvent.click(await screen.findByTestId("kdna-channel-revise"));

    const vaultList = await screen.findByTestId("kdna-vault-list");
    expect(vaultList.textContent).toContain("高可靠上线治理体系");
    expect(vaultList.textContent).toContain("3 段录音");
    expect(vaultList.textContent).toContain("5 份语料");

    fireEvent.click(screen.getByTestId("kdna-vault-iterate-vault-release-01"));
    await waitFor(() => expect(iterateCalls).toHaveLength(1));
    expect(await screen.findByTestId("kdna-studio")).toBeTruthy();
  });
});
