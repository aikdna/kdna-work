import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import type { ReaderSource } from "../kdna-reader-core";
import { initI18n } from "../i18n";
import { KdnaStudio } from "./KdnaStudio";
import { normalizeDiagnostics, normalizeDiffSummary, normalizeJudgment } from "./KdnaStudioModel";
import type { StudioDraftSession } from "./KdnaStudioTypes";

let wsHandler: ((msg: { type: string; data?: Record<string, unknown> }) => void) | null = null;

vi.mock("../api", async (importOriginal) => {
  const original = await importOriginal<typeof import("../api")>();
  return {
    ...original,
    connectEvents: (cb: (msg: { type: string; data?: Record<string, unknown> }) => void) => {
      wsHandler = cb;
      return () => {
        wsHandler = null;
      };
    },
  };
});

beforeEach(async () => {
  await initI18n().changeLanguage("zh");
  wsHandler = null;
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function makeSession(overrides: Partial<StudioDraftSession> = {}): StudioDraftSession {
  return {
    draft_id: "draft-studio-1",
    starting_path: "interview",
    epistemic_mode: "interview",
    title: "表达取舍判断",
    summary: "梳理陌生读者与熟悉团队的不同表达方式。",
    domain: "内容创作",
    keywords: [],
    worldview: [],
    value_order: [],
    materials: [],
    sources: [],
    research_authorized: false,
    research_plan: null,
    source_asset: null,
    messages: [
      {
        id: "m-1",
        role: "user",
        text: "我对熟悉同事通常直接给结论，但对陌生读者会先说处境。",
      },
      {
        id: "m-2",
        role: "assistant",
        text: "我整理了一条候选判断，并发现一处需要你澄清的边界。",
        tool_events: [{ tool: "propose_judgment", status: "done", label: "已整理候选判断" }],
      },
    ],
    pending_question_card: {
      question_id: "q-opening",
      prompt: "面对时间很紧的陌生读者，你会优先给结论还是先给处境？",
      context: "用来划清「熟悉度」和「紧急度」哪个优先级更高。",
      option_a: { label: "先给结论，再补一句背景", description: "紧急性优先于熟悉度" },
      option_b: { label: "仍先给 1 句处境，再给结论", description: "没有处境陌生人会误读结论" },
      allow_rationale: true,
    },
    judgments: [
      {
        id: "j:opening",
        focus: "开头先给结论还是先给处境？",
        statement: "熟悉主题时先给结论；陌生读者先用具体处境建立共同问题。",
        form: "rule",
        answer_kind: "guidance",
        reasons: ["避免读者看不懂前提"],
        applies_when: "写作或汇报开头",
        boundaries: "不适用于紧急事故通报",
        exceptions: ["线上故障通报必须先给结论与影响范围"],
        misuse: ["不要把铺垫写成悬念故事"],
        source_refs: ["2026 复盘笔记"],
        quotes: ["熟悉同事直接给结论"],
        quote_verified: true,
        adoption: "pending",
        origin: "ai_proposed",
      },
      {
        id: "j:concise",
        focus: "简洁时不能删什么？",
        statement: "可以删重复解释，不能删会改变结论的限定条件。",
        form: "rule",
        answer_kind: "guidance",
        reasons: [],
        applies_when: "审稿精简",
        boundaries: "",
        exceptions: [],
        misuse: [],
        source_refs: ["2026 复盘笔记"],
        quotes: ["未核验引述"],
        quote_verified: false,
        adoption: "personal",
        origin: "material_extracted",
      },
    ],
    published_asset: null,
    updated_at: "2026-12-03T02:30:00Z",
    ...overrides,
  };
}

function StatefulStudio({
  initial,
  previewReadSourceOverride,
  onReadReal = vi.fn(),
}: {
  initial: StudioDraftSession;
  previewReadSourceOverride?: ReaderSource<unknown>;
  onReadReal?: (entry: unknown) => void;
}) {
  const [session, setSession] = useState(initial);
  return (
    <KdnaStudio
      active
      session={session}
      onSessionChange={setSession}
      onReadReal={onReadReal as never}
      previewReadSourceOverride={previewReadSourceOverride}
    />
  );
}

describe("KdnaStudio Split-Pane Creation & Revision Studio", () => {
  it("renders distinct user vs AI messages, submits A/B/neither dilemma cards, and streams WS events", async () => {
    const turnBodies: unknown[] = [];
    const initial = makeSession();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (String(url).endsWith("/turn")) {
          const parsed = JSON.parse(String(init?.body));
          turnBodies.push(parsed);
          return {
            ok: true,
            json: async () => ({
              ok: true,
              session: {
                ...initial,
                pending_question_card: null,
                messages: [
                  ...initial.messages,
                  {
                    id: "m-3",
                    role: "assistant",
                    text: "已根据你的取舍更新了紧急场景的优先级边界。",
                  },
                ],
              },
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true }) };
      }),
    );

    render(<StatefulStudio initial={initial} />);

    // Clear visual distinction between "我说过的话" and "AI 整理的判断"
    expect(screen.getByTestId("kdna-msg-user").textContent).toContain("我说过的话");
    expect(screen.getByTestId("kdna-msg-assistant").textContent).toContain("AI 整理的判断");

    // Stream live tool status & token delta via /ws/events
    expect(wsHandler).not.toBeNull();
    act(() => {
      wsHandler?.({
        type: "studio_tool_status",
        data: { draft_id: "draft-studio-1", tool: "read_material", status: "running", label: "正在读取材料" },
      });
      wsHandler?.({
        type: "studio_token_delta",
        data: { draft_id: "draft-studio-1", message_id: "live-1", delta: "正在整理你的边界…" },
      });
    });
    expect(screen.getByTestId("kdna-live-tool-pills").textContent).toContain("正在读取材料");
    expect(screen.getByTestId("kdna-studio-streaming").textContent).toContain("正在整理你的边界…");

    // Submit A/B/neither dilemma card with custom rationale
    const card = screen.getByTestId("kdna-dilemma-card");
    fireEvent.click(within(card).getByTestId("kdna-dilemma-option-A"));
    fireEvent.change(within(card).getByTestId("kdna-dilemma-rationale"), {
      target: { value: "紧急事故必须第一时间给结论" },
    });
    fireEvent.click(within(card).getByTestId("kdna-dilemma-submit"));

    await waitFor(() => expect(turnBodies.length).toBe(1));
    expect(turnBodies[0]).toEqual({
      answer_card: {
        question_id: "q-opening",
        choice: "A",
        rationale: "紧急事故必须第一时间给结论",
      },
    });
    await waitFor(() => expect(screen.queryByTestId("kdna-dilemma-card")).toBeNull());
  });

  it("handles offline/no_llm_configured gracefully while keeping draft editable", async () => {
    const initial = makeSession({ pending_question_card: null });
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        json: async () => ({ ok: false, code: "no_llm_configured", error: "no_llm_configured", session: initial }),
      })),
    );

    render(<StatefulStudio initial={initial} />);
    fireEvent.change(screen.getByTestId("kdna-studio-composer-input"), {
      target: { value: "我想再补一条关于长文的例外" },
    });
    fireEvent.click(screen.getByTestId("kdna-studio-send-btn"));

    expect((await screen.findByTestId("kdna-turn-error")).textContent).toContain("未配置可用模型");
    // Manual add judgment still works cleanly
    expect(screen.getByTestId("kdna-add-judgment")).toBeTruthy();
  });

  it("enforces K05 User Authorization Gate on research path and validates public HTTPS URLs", async () => {
    const authCalls: unknown[] = [];
    const initial = makeSession({
      starting_path: "research",
      epistemic_mode: "research",
      research_authorized: false,
      research_plan: {
        approved: false,
        scope_summary: "比较代码评审双人制与快速合并边界",
        urls: [],
        queries: ["code review guidelines"],
      },
      pending_question_card: null,
    });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (String(url).endsWith("/authorize-research")) {
          authCalls.push(JSON.parse(String(init?.body)));
          return {
            ok: true,
            json: async () => ({
              ok: true,
              session: {
                ...initial,
                research_authorized: true,
                messages: [
                  {
                    id: "m-cite",
                    role: "assistant",
                    text: "已抓取公开资料并提炼观点对照。",
                    citations: [
                      {
                        title: "Google Engineering Practices",
                        url: "https://google.github.io/eng-practices/review/",
                        quote: "Small CLs improve review velocity.",
                      },
                    ],
                  },
                ],
              },
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true }) };
      }),
    );

    render(<StatefulStudio initial={initial} />);
    expect(screen.getByTestId("kdna-research-gate")).toBeTruthy();
    expect(screen.getByTestId("kdna-research-k05-notice").textContent).toContain("K05");

    // Rejects localhost / non-HTTPS URL before sending
    fireEvent.change(screen.getByTestId("kdna-research-urls-input"), {
      target: { value: "http://localhost:8080/internal" },
    });
    fireEvent.click(screen.getByTestId("kdna-research-authorize-btn"));
    expect((await screen.findByTestId("kdna-research-gate-error")).textContent).toContain("https://");
    expect(authCalls).toHaveLength(0);

    // Accepts public HTTPS URL and authorizes research
    fireEvent.change(screen.getByTestId("kdna-research-urls-input"), {
      target: { value: "https://google.github.io/eng-practices/review/" },
    });
    fireEvent.click(screen.getByTestId("kdna-research-authorize-btn"));

    await waitFor(() => expect(authCalls).toHaveLength(1));
    expect(authCalls[0]).toMatchObject({
      approved: true,
      urls: ["https://google.github.io/eng-practices/review/"],
    });
    expect(await screen.findByTestId("kdna-research-authorized-badge")).toBeTruthy();
    expect(screen.getByTestId("kdna-msg-citations").textContent).toContain("Google Engineering Practices");
  });

  it("shows quote verification badges, adopts/edits/sets aside judgments, and keeps Publish CTA sticky on 45 judgments", async () => {
    const patchCalls: { url: string; body: unknown }[] = [];
    const manyJudgments = Array.from({ length: 45 }, (_, idx) => ({
      id: `j:${idx + 1}`,
      focus: `议题 ${idx + 1}`,
      statement: `这是第 ${idx + 1} 条结构化判断。`,
      reasons: [],
      applies_when: "通用场景",
      boundaries: "",
      exceptions: [],
      misuse: [],
      source_refs: idx === 0 ? ["复盘笔记"] : [],
      quotes: idx === 0 ? ["原文引用"] : [],
      quote_verified: idx === 0,
      adoption: (idx < 20 ? "personal" : "pending") as "personal" | "pending",
      origin: idx === 0 ? "material_extracted" : "ai_proposed",
    }));
    const initial = makeSession({ judgments: manyJudgments, pending_question_card: null });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (String(url).includes("/judgments/")) {
          const body = JSON.parse(String(init?.body));
          patchCalls.push({ url: String(url), body });
          return {
            ok: true,
            json: async () => ({
              ok: true,
              session: {
                ...initial,
                judgments: initial.judgments.map((j) =>
                  String(url).endsWith(`/${j.id}`) ? { ...j, ...body } : j,
                ),
              },
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true }) };
      }),
    );

    render(<StatefulStudio initial={initial} />);
    expect(screen.getByTestId("kdna-quote-verified-j:1")).toBeTruthy();
    expect(screen.getByTestId("kdna-sticky-publish-bar").textContent).toContain("20 / 45");
    expect(screen.getByTestId("kdna-sticky-publish-btn")).toBeTruthy();

    // Adopt a pending judgment
    fireEvent.click(screen.getByTestId("kdna-adopt-j:21"));
    await waitFor(() => expect(patchCalls).toHaveLength(1));
    expect(patchCalls[0].body).toEqual({ adoption: "personal" });

    // Inline edit a judgment
    fireEvent.click(screen.getByTestId("kdna-edit-j:1"));
    fireEvent.change(screen.getByTestId("kdna-editor-statement"), {
      target: { value: "修订后的第 1 条判断表述。" },
    });
    fireEvent.click(screen.getByTestId("kdna-editor-save"));
    await waitFor(() => expect(patchCalls).toHaveLength(2));
    expect(patchCalls[1].body).toMatchObject({ statement: "修订后的第 1 条判断表述。" });
  });

  it("compiles live Container 0.6.0 preview and mounts KdnaReaderHost + publishes with optional password & folded technical receipt", async () => {
    const publishCalls: unknown[] = [];
    const initial = makeSession({
      pending_question_card: null,
      source_asset: {
        asset_id: "asset:work:expr",
        version: "1.0.0",
        title: "表达取舍判断",
        mode: "revise",
        next_version: "1.0.1",
      },
    });
    const fakeBytesB64 = btoa("KDNA060PREVIEW");
    const diffSummary = {
      base_asset_id: "asset:work:expr",
      base_version: "1.0.0",
      target_version: "1.0.1",
      added: [{ id: "j:new", focus: "新增边界" }],
      modified: [{ id: "j:opening", focus: "开头方式", after: "先结论后背景" }],
      withdrawn: [],
      unchanged_count: 1,
      summary_lines: ["更新了开头判断的紧急例外"],
    };

    const mockReadSource: ReaderSource<unknown> = {
      open: vi.fn(async () => ({
        status: "available" as const,
        data: {
          handle: "preview-handle",
          asset: {
            id: "asset:work:expr",
            version: "1.0.1",
            title: "表达取舍判断（实时预览）",
            summary: "预览摘要",
            catalog: [{ id: "j:opening", question: "开头先给结论还是先给处境？" }],
          },
        },
      })),
      readAsset: vi.fn(async () => ({
        status: "available" as const,
        data: {
          asset: {
            id: "asset:work:expr",
            version: "1.0.1",
            title: "表达取舍判断（实时预览）",
            catalog: [{ id: "j:opening", question: "开头先给结论还是先给处境？" }],
          },
          judgments: [],
        },
      })),
      select: vi.fn(async () => ({
        status: "available" as const,
        data: {
          id: "j:opening",
          question: "开头先给结论还是先给处境？",
          statement: "熟悉主题时先给结论。",
        },
      })),
      expand: vi.fn(async () => ({ status: "unavailable" as const })),
      exportOriginal: vi.fn(async () => ({ status: "unavailable" as const })),
      close: vi.fn(async () => {}),
      dispose: vi.fn(async () => {}),
    } as unknown as ReaderSource<unknown>;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (String(url).endsWith("/preview-kdna")) {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              bytes_b64: fakeBytesB64,
              filename: "expr-1.0.1.kdna",
              sha256: "a".repeat(64),
              byte_size: 4096,
              diagnostics: [{ level: "info", message: "Container 0.6.0 valid" }],
              diff_summary: diffSummary,
            }),
          };
        }
        if (String(url).endsWith("/publish")) {
          publishCalls.push(JSON.parse(String(init?.body)));
          return {
            ok: true,
            json: async () => ({
              ok: true,
              asset_id: "asset:work:expr",
              version: "1.0.1",
              sha256: "b".repeat(64),
              file: "assets/expr@1.0.1.kdna",
              library_root: "/synthetic/library",
              protected: true,
              diff_summary: diffSummary,
              entry: {
                asset_id: "asset:work:expr",
                version: "1.0.1",
                title: "表达取舍判断",
                file: "assets/expr@1.0.1.kdna",
              },
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true, session: initial }) };
      }),
    );

    render(<StatefulStudio initial={initial} previewReadSourceOverride={mockReadSource} />);

    // Switch to Live 3D & Reader Preview tab
    fireEvent.click(screen.getByTestId("kdna-tab-preview"));
    expect(await screen.findByTestId("kdna-preview-reader-host")).toBeTruthy();
    expect(screen.getByTestId("kdna-preview-diff-banner").textContent).toContain("新增 1");
    expect(screen.getByTestId("kdna-preview-diagnostics").textContent).toContain("Container 0.6.0 valid");

    // Open Publish drawer, verify diff summary + optional AEAD password protection + folded technical receipt
    fireEvent.click(screen.getByTestId("kdna-save-open"));
    expect(await screen.findByTestId("kdna-save-diff-summary")).toBeTruthy();
    fireEvent.click(screen.getByTestId("kdna-save-protect-toggle"));
    fireEvent.change(screen.getByTestId("kdna-save-protect-password"), {
      target: { value: "strong-pass-123" },
    });
    fireEvent.change(screen.getByTestId("kdna-save-protect-confirm"), {
      target: { value: "strong-pass-123" },
    });
    fireEvent.click(screen.getByTestId("kdna-save-diff-confirm"));
    fireEvent.click(screen.getByTestId("kdna-save-confirm"));

    await waitFor(() => expect(publishCalls).toHaveLength(1));
    expect(publishCalls[0]).toMatchObject({
      protect_password: "strong-pass-123",
      confirm_diff: true,
    });
    const receiptDetails = (await screen.findByTestId("kdna-technical-receipt")) as HTMLDetailsElement;
    expect(receiptDetails.open).toBe(false);
    expect(screen.getByTestId("kdna-real-save-sha").textContent).toBe("b".repeat(64));
  });

  it("normalizes backend dict diagnostics, object-form method, left/right diff versions, and user_edited origin badge", () => {
    const diagList = normalizeDiagnostics({
      warnings: ["草稿缺少例外说明"],
      errors: ["validate --system reported errors"],
      validate_system: {
        ok: false,
        diagnostics: [{ level: "warning", code: "SYS_W1", message: "边界表述偏宽泛" }],
        system: { warnings: [{ message: "建议补充反例" }] },
      },
    });
    expect(diagList.map((d) => d.message)).toEqual([
      "validate --system reported errors",
      "草稿缺少例外说明",
      "边界表述偏宽泛",
      "建议补充反例",
    ]);

    const normalizedJudgment = normalizeJudgment({
      id: "j:user-1",
      focus: "如何平衡速度与稳妥？",
      statement: "核心支付链路稳妥优先。",
      method: { term: "comparison", roles: { basis: "资金风险" } },
      exceptions: [{ when: "紧急止损回滚", then: "waive" }],
      origin: "user_edited",
      adoption: "personal",
    });
    expect(normalizedJudgment.method).toBe("comparison (basis: 资金风险)");
    expect(normalizedJudgment.exceptions).toEqual(["紧急止损回滚"]);

    const normalizedDiff = normalizeDiffSummary({
      ok: true,
      left: { asset_id: "asset:work:expr", version: "1.0.0" },
      right: { asset_id: "asset:work:expr", version: "1.0.1" },
      added: [{ id: "j:2", focus: "新增条目" }],
      changed: [{ id: "j:1", focus: "原条目", after: "新表述" }],
      removed: [],
      unchanged_count: 3,
    });
    expect(normalizedDiff).toMatchObject({
      base_asset_id: "asset:work:expr",
      base_version: "1.0.0",
      target_version: "1.0.1",
      unchanged_count: 3,
    });
    expect(normalizeDiffSummary({ ok: false, error: "diff unavailable" })).toBeNull();

    render(
      <StatefulStudio
        initial={makeSession({
          pending_question_card: null,
          judgments: [normalizedJudgment],
        })}
      />,
    );
    const card = screen.getByTestId("kdna-judgment-card-j:user-1");
    expect(card.textContent).toContain("我写下的");
    expect(card.textContent).not.toContain("AI 整理");
  });
});
