import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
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

const tauriMocks = vi.hoisted(() => ({
  isTauri: vi.fn(() => false),
  getDictationStatus: vi.fn(async () => ({
    supported: true,
    model_verified: true,
    test_passed: true,
  })),
  startDictation: vi.fn(async () => "ok"),
  stopStudioDictation: vi.fn(async () => ({
    text: "熟悉主题先给结论陌生读者先给处境",
    audio_b64: btoa("M4A_LOCAL_BYTES"),
    audio_ext: "m4a",
    duration_ms: 4200,
    status: "ok",
  })),
  cancelDictation: vi.fn(async () => {}),
  getDictationLevel: vi.fn(async () => 0.4),
}));

vi.mock("../tauri", async (importOriginal) => {
  const original = await importOriginal<typeof import("../tauri")>();
  return {
    ...original,
    isTauri: () => tauriMocks.isTauri(),
    getDictationStatus: () => tauriMocks.getDictationStatus(),
    startDictation: (...args: unknown[]) => (tauriMocks.startDictation as (...a: unknown[]) => Promise<string>)(...args),
    stopStudioDictation: (...args: unknown[]) =>
      (tauriMocks.stopStudioDictation as (...a: unknown[]) => Promise<unknown>)(...args),
    cancelDictation: (...args: unknown[]) => (tauriMocks.cancelDictation as (...a: unknown[]) => Promise<void>)(...args),
    getDictationLevel: () => tauriMocks.getDictationLevel(),
  };
});

beforeEach(async () => {
  await initI18n().changeLanguage("zh");
  wsHandler = null;
  tauriMocks.isTauri.mockReturnValue(false);
  vi.clearAllMocks();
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
    pending_question_card: null,
    probe_coverage: {
      covered_count: 2,
      total_dimensions: 6,
      next_probe: {
        dimension: "rationale",
        label_zh: "形成依据",
        label_en: "Rationale",
      },
      dimensions: [
        { id: "core_tradeoff", label_zh: "核心取舍", label_en: "Core trade-off", covered: true, covered_count: 1, total_count: 2 },
        { id: "anchor_case", label_zh: "真实锚点案例", label_en: "Anchor case", covered: true, covered_count: 1, total_count: 2 },
        { id: "rationale", label_zh: "形成依据", label_en: "Rationale", covered: false, covered_count: 0, total_count: 2 },
        { id: "stage_preconditions", label_zh: "生效阶段与前提", label_en: "Stage & preconditions", covered: false, covered_count: 0, total_count: 2 },
        { id: "boundaries_exceptions", label_zh: "刹车边界与例外", label_en: "Boundaries & exceptions", covered: false, covered_count: 0, total_count: 2 },
        { id: "misuse_warning", label_zh: "防误用警示", label_en: "Misuse warning", covered: false, covered_count: 0, total_count: 2 },
      ],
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
  it("uses KDNA 创建助手 persona without A/B dilemma cards, renders 6-dim probe bar, and consumes true SSE streams", async () => {
    const turnBodies: unknown[] = [];
    const initial = makeSession({
      // Even if a legacy draft had pending_question_card, M1 must never render forced A/B/Neither card
      pending_question_card: {
        question_id: "q-legacy",
        prompt: "legacy card",
        option_a: { label: "A" },
        option_b: { label: "B" },
        allow_rationale: true,
      },
    });
    const encoder = new TextEncoder();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (String(url).endsWith("/turn")) {
          const parsed = JSON.parse(String(init?.body));
          turnBodies.push(parsed);
          const nextSession = {
            ...initial,
            pending_question_card: null,
            messages: [
              ...initial.messages,
              { id: "m-u2", role: "user", text: "紧急事故必须先给结论" },
              { id: "m-3", role: "assistant", text: "明白，紧急事故先给结论。那常规方案汇报怎么定？" },
            ],
          };
          const ssePayload = [
            `event: studio_tool_status\ndata: ${JSON.stringify({ tool: "propose_judgment", status: "running", label: "正在整理判断" })}\n\n`,
            `event: studio_token_delta\ndata: ${JSON.stringify({ delta: "明白，紧急事故先给结论。" })}\n\n`,
            `event: studio_turn_done\ndata: ${JSON.stringify({ ok: true, session: nextSession })}\n\n`,
          ].join("");
          const body = new ReadableStream({
            start(controller) {
              controller.enqueue(encoder.encode(ssePayload));
              controller.close();
            },
          });
          return {
            ok: true,
            status: 200,
            headers: new Headers({ "content-type": "text/event-stream" }),
            body,
          } as unknown as Response;
        }
        return { ok: true, json: async () => ({ ok: true }) };
      }),
    );

    render(<StatefulStudio initial={initial} />);

    // Persona unified to KDNA 创建助手; zero forced A/B/Neither dilemma card
    expect(screen.getByTestId("kdna-msg-user").textContent).toContain("我说过的话");
    expect(screen.getByTestId("kdna-msg-assistant").textContent).toContain("KDNA 创建助手");
    expect(screen.queryByTestId("kdna-dilemma-card")).toBeNull();

    // 6-dim probe coverage matrix + silent candidate counter badge
    expect(screen.getByTestId("kdna-probe-coverage").textContent).toContain("2/6");
    expect(screen.getByTestId("kdna-candidate-counter").textContent).toContain("2");

    // Live WS streaming still updates cleanly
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

    // Send a natural conversational turn over SSE
    fireEvent.change(screen.getByTestId("kdna-studio-composer-input"), {
      target: { value: "紧急事故必须先给结论" },
    });
    fireEvent.click(screen.getByTestId("kdna-studio-send-btn"));

    await waitFor(() => expect(turnBodies.length).toBe(1));
    expect(turnBodies[0]).toMatchObject({ message: "紧急事故必须先给结论" });
    await waitFor(() =>
      expect(screen.getByTestId("kdna-studio-messages").textContent).toContain("那常规方案汇报怎么定？"),
    );
  });

  it("preserves unsent user text on failure and genuinely retries the failed turn", async () => {
    const turnBodies: unknown[] = [];
    let attempt = 0;
    const initial = makeSession({ pending_question_card: null });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (String(url).endsWith("/turn")) {
          attempt += 1;
          turnBodies.push(JSON.parse(String(init?.body)));
          if (attempt === 1) {
            return {
              ok: true,
              headers: new Headers({ "content-type": "application/json" }),
              json: async () => ({ ok: false, code: "no_llm_configured", error: "no_llm_configured", session: initial }),
            };
          }
          if (attempt === 2) {
            return {
              ok: true,
              headers: new Headers({ "content-type": "application/json" }),
              json: async () => ({ ok: false, code: "upstream_timeout", error: "模型连接超时", session: initial }),
            };
          }
          return {
            ok: true,
            headers: new Headers({ "content-type": "application/json" }),
            json: async () => ({
              ok: true,
              session: {
                ...initial,
                messages: [
                  ...initial.messages,
                  { id: "m-retry-u", role: "user", text: "我想再补一条关于长文的例外" },
                  { id: "m-retry-a", role: "assistant", text: "收到，长文例外记下了。具体什么篇幅触发？" },
                ],
              },
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true }) };
      }),
    );

    render(<StatefulStudio initial={initial} />);
    const input = screen.getByTestId("kdna-studio-composer-input") as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "我想再补一条关于长文的例外" } });
    fireEvent.click(screen.getByTestId("kdna-studio-send-btn"));

    // First failure: no_llm_configured shows honest notice, restores unsent user text, keeps manual editor open
    expect((await screen.findByTestId("kdna-turn-error")).textContent).toContain("未配置可用模型");
    expect(input.value).toBe("我想再补一条关于长文的例外");
    expect(screen.getByTestId("kdna-add-judgment")).toBeTruthy();

    // Second failure: transient error exposes Retry button; clicking Retry genuinely re-sends exact original turn
    fireEvent.click(screen.getByTestId("kdna-studio-send-btn"));
    expect((await screen.findByTestId("kdna-turn-error")).textContent).toContain("模型连接超时");
    expect(input.value).toBe("我想再补一条关于长文的例外");
    fireEvent.click(screen.getByTestId("kdna-turn-retry-btn"));
    await waitFor(() => expect(turnBodies).toHaveLength(3));
    expect(turnBodies[2]).toEqual(turnBodies[1]);
    await waitFor(() => expect(screen.queryByTestId("kdna-turn-error")).toBeNull());
    expect(screen.getByTestId("kdna-studio-messages").textContent).toContain("具体什么篇幅触发？");
  });

  it("retries idempotently via retry_last_user_turn when server already persisted the user turn before failing", async () => {
    const turnBodies: unknown[] = [];
    let attempt = 0;
    const initial = makeSession({ pending_question_card: null });
    const persistedUserMsg = { id: "m-persisted-u", role: "user" as const, text: "上线前必须有灰度方案" };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (String(url).endsWith("/turn")) {
          attempt += 1;
          turnBodies.push(JSON.parse(String(init?.body)));
          if (attempt === 1) {
            // Backend persisted user message, then LLM failed
            return {
              ok: true,
              headers: new Headers({ "content-type": "application/json" }),
              json: async () => ({
                ok: false,
                code: "llm_call_failed",
                error: "LLM call failed: 502",
                session: {
                  ...initial,
                  messages: [...initial.messages, persistedUserMsg],
                },
              }),
            };
          }
          return {
            ok: true,
            headers: new Headers({ "content-type": "application/json" }),
            json: async () => ({
              ok: true,
              session: {
                ...initial,
                messages: [
                  ...initial.messages,
                  persistedUserMsg,
                  { id: "m-retry-ok", role: "assistant", text: "收到，灰度方案记下了。有紧急止血例外吗？" },
                ],
              },
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true }) };
      }),
    );

    render(<StatefulStudio initial={initial} />);
    const input = screen.getByTestId("kdna-studio-composer-input") as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "上线前必须有灰度方案" } });
    fireEvent.click(screen.getByTestId("kdna-studio-send-btn"));

    expect((await screen.findByTestId("kdna-turn-error")).textContent).toContain("502");
    // User message is already persisted in the thread, so composer stays clean instead of duplicating
    expect(input.value).toBe("");

    fireEvent.click(screen.getByTestId("kdna-turn-retry-btn"));
    await waitFor(() => expect(turnBodies).toHaveLength(2));
    expect(turnBodies[1]).toMatchObject({ retry_last_user_turn: true });
    expect(turnBodies[1]).not.toHaveProperty("message");
    await waitFor(() => expect(screen.queryByTestId("kdna-turn-error")).toBeNull());
    // Strictly one newly added user bubble (1 original + 1 persisted = 2 total)
    expect(screen.getAllByTestId("kdna-msg-user")).toHaveLength(2);
  });

  it("auto-triggers the opening turn once when entering Studio with a seeded user message (P0-3)", async () => {
    const turnCalls: unknown[] = [];
    const seeded = makeSession({
      draft_id: "draft-autostart-1",
      messages: [
        { id: "m-seed", role: "user", text: "我想把代码评审里的取舍整理成判断文件" },
      ],
      judgments: [],
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (String(url).endsWith("/turn")) {
          turnCalls.push(JSON.parse(String(init?.body)));
          return {
            ok: true,
            headers: new Headers({ "content-type": "application/json" }),
            json: async () => ({
              ok: true,
              session: {
                ...seeded,
                messages: [
                  ...seeded.messages,
                  { id: "m-open-a", role: "assistant", text: "好，先聊一个最近让你犹豫的代码评审案例？" },
                ],
              },
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true }) };
      }),
    );

    render(<StatefulStudio initial={seeded} />);
    await waitFor(() => expect(turnCalls).toHaveLength(1));
    expect((await screen.findByTestId("kdna-studio-messages")).textContent).toContain("最近让你犹豫的代码评审案例");
  });

  it("supports offline voice recording, playable local .m4a bubble, auto-polish badge, and 1-click raw transcript restore", async () => {
    tauriMocks.isTauri.mockReturnValue(true);
    const uploadCalls: unknown[] = [];
    const restoreCalls: string[] = [];
    const turnCalls: unknown[] = [];
    const initial = makeSession({
      messages: [
        {
          id: "m-voice-1",
          role: "user",
          text: "我对熟悉同事直接给结论，对陌生读者先讲处境。",
          raw_text: "我对熟悉同事直接给结论对陌生读者先讲处境",
          polished_text: "我对熟悉同事直接给结论，对陌生读者先讲处境。",
          polish_guard: { applied: true, rejected: false, length_ratio: 1.05 },
          audio_id: "aud-existing",
          audio_url: "/v1/kdna/studio/sessions/draft-studio-1/audio/aud-existing",
          audio_duration_ms: 6300,
          restored_raw: false,
        },
        {
          id: "m-a1",
          role: "assistant",
          text: "清楚了。那时间紧的时候呢？",
        },
      ],
    });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const u = String(url);
        if (u.endsWith("/restore-raw")) {
          restoreCalls.push(u);
          return {
            ok: true,
            json: async () => ({
              ok: true,
              session: {
                ...initial,
                messages: initial.messages.map((m) =>
                  m.id === "m-voice-1" ? { ...m, text: m.raw_text || m.text, restored_raw: true } : m,
                ),
              },
            }),
          };
        }
        if (u.endsWith("/audio")) {
          uploadCalls.push(JSON.parse(String(init?.body)));
          return {
            ok: true,
            json: async () => ({
              ok: true,
              audio_id: "aud-new-1",
              audio_url: "/v1/kdna/studio/sessions/draft-studio-1/audio/aud-new-1",
              duration_ms: 4200,
            }),
          };
        }
        if (u.endsWith("/turn")) {
          const parsed = JSON.parse(String(init?.body));
          turnCalls.push(parsed);
          return {
            ok: true,
            headers: new Headers({ "content-type": "application/json" }),
            json: async () => ({
              ok: true,
              session: {
                ...initial,
                messages: [
                  ...initial.messages,
                  {
                    id: "m-voice-2",
                    role: "user",
                    text: "熟悉主题先给结论，陌生读者先给处境。",
                    raw_text: parsed.voice?.raw_text,
                    polished_text: "熟悉主题先给结论，陌生读者先给处境。",
                    polish_guard: { applied: true, rejected: false, length_ratio: 1.06 },
                    audio_id: parsed.voice?.audio_id,
                    audio_url: parsed.voice?.audio_url,
                    audio_duration_ms: 4200,
                    restored_raw: false,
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

    // Existing voice bubble shows duration, auto-polished badge, toggleable raw text, and 1-click restore (zero manual "改错字")
    expect(screen.getByTestId("kdna-voice-bubble")).toBeTruthy();
    expect(screen.getByTestId("kdna-voice-duration").textContent).toBe("0:06");
    expect(screen.getByTestId("kdna-voice-polished-badge")).toBeTruthy();
    expect(screen.queryByText("改错字")).toBeNull();

    fireEvent.click(screen.getByTestId("kdna-voice-view-raw-btn"));
    expect(screen.getByTestId("kdna-voice-raw-text").textContent).toContain("我对熟悉同事直接给结论对陌生读者先讲处境");

    fireEvent.click(screen.getByTestId("kdna-voice-restore-raw-btn"));
    await waitFor(() => expect(restoreCalls).toHaveLength(1));
    await waitFor(() =>
      expect(screen.getByTestId("kdna-voice-transcript-text").textContent).toBe("我对熟悉同事直接给结论对陌生读者先讲处境"),
    );

    // Offline voice recording flow: start -> stop -> local upload -> silent-polish turn
    fireEvent.click(screen.getByTestId("kdna-studio-voice-btn"));
    expect(await screen.findByTestId("kdna-studio-voice-recording")).toBeTruthy();
    expect(tauriMocks.startDictation).toHaveBeenCalledWith("studio:draft-studio-1");

    fireEvent.click(screen.getByTestId("kdna-studio-voice-btn"));
    await waitFor(() => expect(uploadCalls).toHaveLength(1));
    expect(uploadCalls[0]).toMatchObject({ ext: "m4a", duration_ms: 4200 });
    await waitFor(() => expect(turnCalls).toHaveLength(1));
    expect(turnCalls[0]).toMatchObject({
      voice: {
        audio_id: "aud-new-1",
        audio_url: "/v1/kdna/studio/sessions/draft-studio-1/audio/aud-new-1",
        duration_ms: 4200,
        raw_text: "熟悉主题先给结论陌生读者先给处境",
      },
    });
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

  it("M2: executes Stage A blueprint generate/merge/re-interview/lock -> Stage B exception-first triage & Tier 2 hybrid graph", async () => {
    const initial = makeSession({ tier: 1, judgments: [] });
    const stageABlueprint = {
      status: "draft",
      recommended_tier: 2 as const,
      selected_tier: 2 as const,
      tier_rationale: "包含跨议题冲突，建议 Tier 2。",
      highest_question: "核心发布如何在速度与安全间裁决？",
      asset_boundaries: "适用于线上核心服务。",
      map_reduce_used: true,
      raw_claims_count: 14,
      conflicts_resolved: 2,
      topics: [
        {
          topic_id: "topic-1",
          focus: "核心发布是否必须先灰度？",
          stance: "核心改动必须先走 5% 金丝雀灰度 15 分钟。",
          source_refs: ["src-1", "src-2"],
          source_count: 2,
          quotes: ["核心改动必须先走 5% 金丝雀"],
          highest_rank: 1,
          has_conflict: true,
          conflict_summary: "已按 Rank 1 > Rank 4 采纳新立场",
          missing_brake: false,
        },
        {
          topic_id: "topic-2",
          focus: "企业版折扣底线怎么守？",
          stance: "企业版必须坚持年付绝不打折。",
          source_refs: ["src-2"],
          source_count: 1,
          quotes: [],
          highest_rank: 3,
          has_conflict: false,
          missing_brake: true,
        },
      ],
    };

    const lockedSession: StudioDraftSession = {
      ...initial,
      tier: 2,
      stage: "stage_b",
      highest_question: "核心发布如何在速度与安全间裁决？",
      asset_boundaries: "适用于线上核心服务。",
      worldview: ["稳定性的底线是可控爆炸半径"],
      value_order: ["止血与数据安全", "交付速度"],
      relationships: [
        {
          id: "rel:1:qualify",
          kind: "qualify",
          from: "j:canary",
          to: "j:discount",
          statement: "灰度底线约束了发布节奏承诺。",
        },
      ],
      reading_sections: [
        { id: "sec:1", title: "核心发布与底线", judgments: ["j:canary", "j:discount"] },
      ],
      stage_a_blueprint: { ...stageABlueprint, status: "locked" },
      stage_b_triage: {
        needs_decision: [
          {
            judgment_id: "j:discount",
            focus: "企业版折扣底线怎么守？",
            statement: "企业版必须坚持年付绝不打折。",
            authority_rank: 3,
            quote_verified: false,
            fabricated_quotes: ["幻觉编造的原话"],
            reasons: [{ code: "unverified_quote", label: "已拦截 1 条未在原语料中找到的引文" }],
            adoption: "pending",
          },
        ],
        ready_to_review: [
          {
            judgment_id: "j:canary",
            focus: "核心发布是否必须先灰度？",
            statement: "核心改动必须先走 5% 金丝雀灰度 15 分钟。",
            authority_rank: 1,
            quote_verified: true,
            fabricated_quotes: [],
            reasons: [],
            adoption: "personal",
          },
        ],
        needs_decision_count: 1,
        ready_to_review_count: 1,
        quote_audit: { total_quotes: 2, verified_quotes: 1, rejected_quotes: 1, all_verified: false },
        cli_validate_input: {
          ok: true,
          available: true,
          advisories: [{ code: "unbounded_absolutism", path: "judgments[1]", message: "建议补充例外" }],
          diagnostics: [],
        },
        cli_validate_system: { ok: true, status: "clean", available: true, warnings: [], checks: [], diagnostics: [] },
        tier: 2,
      },
      judgments: [
        {
          id: "j:discount",
          focus: "企业版折扣底线怎么守？",
          statement: "企业版必须坚持年付绝不打折。",
          reasons: [],
          applies_when: "企业客户报价",
          boundaries: "",
          exceptions: [],
          misuse: [],
          source_refs: ["src-2"],
          quotes: [],
          quote_verified: false,
          fabricated_quotes: ["幻觉编造的原话"],
          authority_rank: 3,
          triage_bucket: "needs_decision",
          triage_reasons: [{ code: "unverified_quote", label: "已拦截 1 条未在原语料中找到的引文" }],
          adoption: "pending",
        },
        {
          id: "j:canary",
          focus: "核心发布是否必须先灰度？",
          statement: "核心改动必须先走 5% 金丝雀灰度 15 分钟。",
          reasons: ["锁死爆炸半径"],
          applies_when: "常规版本发布",
          boundaries: "P0 止血热修除外",
          exceptions: [],
          misuse: [],
          source_refs: ["src-1"],
          quotes: ["核心改动必须先走 5% 金丝雀"],
          quote_verified: true,
          authority_rank: 1,
          triage_bucket: "ready_to_review",
          triage_reasons: [],
          adoption: "personal",
        },
      ],
    };

    const mergePayloads: Array<Record<string, unknown>> = [];
    const graphPayloads: Array<Record<string, unknown>> = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const u = String(url);
        const method = (init?.method || "GET").toUpperCase();
        const body = init?.body && typeof init.body === "string" ? JSON.parse(init.body) : {};
        if (u.includes("/stage-a/generate") && method === "POST") {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              blueprint: stageABlueprint,
              session: { ...initial, tier: 2, stage: "stage_a", stage_a_blueprint: stageABlueprint },
            }),
          };
        }
        if (u.endsWith("/stage-a") && method === "PATCH") {
          mergePayloads.push(body);
          return {
            ok: true,
            json: async () => ({
              ok: true,
              blueprint: stageABlueprint,
              session: { ...initial, tier: 2, stage: "stage_a", stage_a_blueprint: stageABlueprint },
            }),
          };
        }
        if (u.includes("/stage-a/lock") && method === "POST") {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              blueprint: lockedSession.stage_a_blueprint,
              triage: lockedSession.stage_b_triage,
              session: lockedSession,
            }),
          };
        }
        if (u.endsWith("/graph") && method === "PATCH") {
          graphPayloads.push(body);
          return {
            ok: true,
            json: async () => ({
              ok: true,
              session: {
                ...lockedSession,
                tier: body.tier ?? lockedSession.tier,
                relationships: body.relationships ?? lockedSession.relationships,
              },
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true, session: lockedSession }) };
      }),
    );

    render(<StatefulStudio initial={initial} />);

    // 1. Switch to Stage A tab & generate blueprint
    fireEvent.click(screen.getByTestId("kdna-tab-stage-a"));
    fireEvent.click(screen.getByTestId("kdna-stage-a-generate-btn"));
    expect(await screen.findByTestId("kdna-stage-a-mr-badge")).toBeTruthy();
    expect(screen.getByTestId("kdna-stage-a-topic-topic-1")).toBeTruthy();

    // 2. Select 2 topics -> Merge button appears and submits PATCH /stage-a
    fireEvent.click(screen.getByTestId("kdna-stage-a-select-topic-1"));
    fireEvent.click(screen.getByTestId("kdna-stage-a-select-topic-2"));
    fireEvent.click(screen.getByTestId("kdna-stage-a-merge-btn"));
    await waitFor(() => expect(mergePayloads).toHaveLength(1));
    expect(mergePayloads[0]).toMatchObject({ merge_topic_ids: ["topic-1", "topic-2"] });

    // 3. Re-interview single topic prefills composer
    fireEvent.click(screen.getByTestId("kdna-stage-a-reinterview-topic-1"));
    const composer = screen.getByTestId("kdna-studio-composer-input") as HTMLTextAreaElement;
    expect(composer.value).toContain("核心发布是否必须先灰度");

    // 4. Lock Stage A -> switches to Stage B exception-first triage!
    fireEvent.click(screen.getByTestId("kdna-stage-a-lock-btn"));
    expect(await screen.findByTestId("kdna-triage-needs-decision")).toBeTruthy();
    expect(screen.getByTestId("kdna-triage-ready")).toBeTruthy();
    expect(screen.getByTestId("kdna-stage-b-quote-pill").textContent).toContain("已拦截 1");
    expect(screen.getByTestId("kdna-stage-b-advisories")).toBeTruthy();
    expect(screen.getByTestId("kdna-triage-reasons-j:discount").textContent).toContain("未在原语料中找到");

    // 5. Tier 2 Hybrid Graph editor is visible; switching to Tier 1 enforces Tier 1 restraint view
    expect(screen.getByTestId("kdna-graph-tier23-editor")).toBeTruthy();
    expect(screen.getByTestId("kdna-rel-row-rel:1:qualify")).toBeTruthy();
    fireEvent.click(screen.getByTestId("kdna-graph-tier-1"));
    expect(await screen.findByTestId("kdna-graph-tier1-restraint")).toBeTruthy();
    expect(graphPayloads[0]).toMatchObject({ tier: 1 });
  });

  it("M2: ingests local Git/PR/ADR and Rank 1 feedback corrections from the Materials Drawer", async () => {
    const initial = makeSession();
    const gitCalls: Array<Record<string, unknown>> = [];
    let feedbackCalled = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const u = String(url);
        const method = (init?.method || "GET").toUpperCase();
        const body = init?.body && typeof init.body === "string" ? JSON.parse(init.body) : {};
        if (u.endsWith("/materials/git") && method === "POST") {
          gitCalls.push(body);
          return {
            ok: true,
            json: async () => ({
              ok: true,
              counts: { commits: 3, prs: 1, adrs: 2 },
              materials: [
                {
                  material_id: "m-git-1",
                  title: "ADR 0001 Local First",
                  origin: "git_adr",
                  ownership: "works",
                  authority_rank: 2,
                },
              ],
              session: {
                ...initial,
                materials: [
                  {
                    material_id: "m-git-1",
                    title: "ADR 0001 Local First",
                    origin: "git_adr",
                    ownership: "works",
                    authority_rank: 2,
                  },
                ],
              },
            }),
          };
        }
        if (u.endsWith("/materials/feedback") && method === "POST") {
          feedbackCalled += 1;
          return {
            ok: true,
            json: async () => ({
              ok: true,
              imported_count: 1,
              materials: [
                {
                  material_id: "m-fb-1",
                  title: "现场纠偏 · 缓存策略",
                  origin: "feedback",
                  ownership: "works",
                  authority_rank: 1,
                },
              ],
              session: {
                ...initial,
                materials: [
                  {
                    material_id: "m-git-1",
                    title: "ADR 0001 Local First",
                    origin: "git_adr",
                    ownership: "works",
                    authority_rank: 2,
                  },
                  {
                    material_id: "m-fb-1",
                    title: "现场纠偏 · 缓存策略",
                    origin: "feedback",
                    ownership: "works",
                    authority_rank: 1,
                  },
                ],
              },
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true, session: initial }) };
      }),
    );

    render(<StatefulStudio initial={initial} />);
    fireEvent.click(screen.getByTestId("kdna-inline-materials-btn"));
    expect(await screen.findByTestId("kdna-materials")).toBeTruthy();

    // Git / PR / ADR ingest tab
    fireEvent.click(screen.getByTestId("kdna-material-tab-git"));
    fireEvent.change(screen.getByTestId("kdna-material-payload-input"), {
      target: { value: "/tmp/example-repo" },
    });
    fireEvent.click(screen.getByTestId("kdna-material-add-btn"));
    await waitFor(() => expect(gitCalls).toHaveLength(1));
    expect(gitCalls[0]).toMatchObject({ repo_path: "/tmp/example-repo" });
    expect(await screen.findByTestId("kdna-material-row-m-git-1")).toBeTruthy();

    // Rank 1 feedback 1-click import
    fireEvent.click(screen.getByTestId("kdna-material-import-feedback"));
    await waitFor(() => expect(feedbackCalled).toBe(1));
    const fbRow = await screen.findByTestId("kdna-material-row-m-fb-1");
    expect(fbRow.textContent).toContain("Rank 1");
  });

  it("M3: 3-pane workbench jumps from judgment quotes to highlighted source & inline voice .m4a playback, and reorders reading sections", async () => {
    const graphPatches: Array<Record<string, unknown>> = [];
    const initial = makeSession({
      tier: 2,
      materials: [
        {
          material_id: "mat-doc-1",
          title: "架构复盘长文",
          origin: "paste",
          ownership: "works",
          authority_rank: 2,
          sha256: "sha256:abcdef123456",
          original_text: "我们在复盘里达成共识：任何高风险变更都必须先灰度验证，禁止周五深夜直接全量上线。",
        },
      ],
      messages: [
        {
          id: "m-voice-1",
          role: "user",
          kind: "voice",
          text: "给陌生读者写文章，开头一定要先讲具体处境再抛结论。",
          raw_text: "给陌生读者写文章，开头一定要先讲具体处境再抛结论。",
          audio_id: "aud-01",
          audio_url: "/v1/kdna/studio/sessions/draft-studio-1/audio/aud-01.m4a",
          audio_duration_ms: 6300,
        },
        {
          id: "m-a-1",
          role: "assistant",
          text: "明白了，具体处境优先。遇到紧急事故通报时怎么处理？",
        },
      ],
      reading_sections: [
        { id: "sec:1", number: "1", title: "写作开篇", judgments: ["j:voice"] },
        { id: "sec:2", number: "2", title: "工程发布", judgments: ["j:doc"] },
      ],
      judgments: [
        {
          id: "j:voice",
          focus: "陌生读者开篇先写什么？",
          statement: "给陌生读者写文章时，先用具体处境建立共鸣再给结论。",
          form: "rule",
          reasons: ["建立共同语境"],
          applies_when: "面向陌生读者的内容",
          boundaries: "紧急事故通报除外",
          exceptions: ["线上故障必须先报结论"],
          misuse: ["不要写成悬念故事"],
          source_refs: ["m-voice-1"],
          quotes: ["开头一定要先讲具体处境再抛结论"],
          quote_verified: true,
          adoption: "personal",
        },
        {
          id: "j:doc",
          focus: "高风险发布怎么控险？",
          statement: "高风险变更必须先灰度验证，禁止周五深夜直接全量上线。",
          form: "rule",
          reasons: ["缩短故障止血半径"],
          applies_when: "核心线上变更",
          boundaries: "P0 安全补丁例外",
          exceptions: ["高危漏洞紧急止血可走值班审批通道"],
          misuse: ["不要把小文案调整套用重灰度"],
          source_refs: ["mat-doc-1"],
          quotes: ["任何高风险变更都必须先灰度验证"],
          quote_verified: true,
          adoption: "personal",
        },
      ],
    });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const u = String(url);
        const method = (init?.method || "GET").toUpperCase();
        if (u.endsWith("/health")) {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              health_metrics: {
                tier: 2,
                active_judgment_count: 2,
                relationship_count: 0,
                brake_coverage: { covered: 2, total: 2, pct: 100, strong_unbraked_ids: [], status: "good" },
                blind_selection_clarity: { clear: 2, total: 2, pct: 100, flagged_ids: [], status: "good" },
                isolated_nodes: { count: 2, total: 2, isolated_ids: ["j:voice", "j:doc"], tier1_restraint_exempt: false, status: "warn" },
                budget_floor: { available: true, overview_ok: true, floor_bytes: 384, required_bytes: 384, budget_ceiling_bytes: 32000, safe_under_32k: true, status: "good" },
              },
              suggested_questions: [],
            }),
          };
        }
        if (u.endsWith("/graph") && method === "PATCH") {
          const parsed = JSON.parse(String(init?.body || "{}"));
          graphPatches.push(parsed);
          return {
            ok: true,
            json: async () => ({
              ok: true,
              session: {
                ...initial,
                reading_sections: parsed.reading_sections ?? initial.reading_sections,
              },
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true, session: initial }) };
      }),
    );

    render(<StatefulStudio initial={initial} />);

    // 1. Toggle Desktop 3-Pane Workbench
    fireEvent.click(screen.getByTestId("kdna-layout-toggle"));
    expect(screen.getByTestId("kdna-studio").getAttribute("data-layout")).toBe("three-pane");
    expect(screen.getByTestId("kdna-workbench-col-right")).toBeTruthy();

    // 2. Click evidence jump on voice-sourced judgment -> highlights quote & plays inline .m4a
    fireEvent.click(screen.getByTestId("kdna-evidence-jump-j:voice"));
    expect(await screen.findByTestId("kdna-evidence-inspector")).toBeTruthy();
    const audioHit = screen.getByTestId("kdna-evidence-audio-hit");
    expect(audioHit.getAttribute("data-matched")).toBe("true");
    expect(screen.getByTestId("kdna-evidence-audio-player-m-voice-1").getAttribute("src")).toContain("aud-01.m4a");
    expect(screen.getByTestId("kdna-evidence-highlight").textContent).toBe("开头一定要先讲具体处境再抛结论");

    // 3. Click evidence jump on document-sourced judgment -> highlights verbatim quote in material
    fireEvent.click(screen.getByTestId("kdna-evidence-jump-j:doc"));
    expect(screen.getByTestId("kdna-evidence-material-mat-doc-1").getAttribute("data-matched")).toBe("true");
    expect(screen.getByTestId("kdna-evidence-highlight").textContent).toBe("任何高风险变更都必须先灰度验证");

    // 4. Lightweight accessible reading section reorder + judgment section reassign
    fireEvent.click(screen.getByTestId("kdna-sec-down-sec:1"));
    await waitFor(() => expect(graphPatches.length).toBeGreaterThanOrEqual(1));
    const reordered = graphPatches[0].reading_sections as Array<{ id: string }>;
    expect(reordered.map((s) => s.id)).toEqual(["sec:2", "sec:1"]);

    fireEvent.change(screen.getByTestId("kdna-sec-reassign-j:doc"), { target: { value: "sec:1" } });
    await waitFor(() => expect(graphPatches.length).toBeGreaterThanOrEqual(2));
    const reassigned = graphPatches[1].reading_sections as Array<{ id: string; judgments: string[] }>;
    const sec1 = reassigned.find((s) => s.id === "sec:1");
    expect(sec1?.judgments).toContain("j:doc");
  });

  it("M3: renders 4 deterministic health metrics with CLI floor_bytes, runs Sandbox A/B, and writes back counterexample in 1 click", async () => {
    const initial = makeSession({
      tier: 1,
      judgments: [
        {
          id: "j:release",
          focus: "上线前是否必须双人评审？",
          statement: "严禁未经双人评审直接合并到主干。",
          form: "rule",
          reasons: ["防止单人盲区"],
          applies_when: "常规代码合入",
          boundaries: "",
          exceptions: [],
          misuse: [],
          source_refs: [],
          quotes: [],
          quote_verified: false,
          adoption: "personal",
        },
      ],
    });
    const sandboxBodies: Array<Record<string, unknown>> = [];
    const writebackBodies: Array<Record<string, unknown>> = [];

    const riskHealth = {
      tier: 1 as const,
      active_judgment_count: 1,
      relationship_count: 0,
      brake_coverage: { covered: 0, total: 1, pct: 0, strong_unbraked_ids: ["j:release"], status: "risk" },
      blind_selection_clarity: { clear: 1, total: 1, pct: 100, flagged_ids: [], status: "good" },
      isolated_nodes: { count: 0, total: 1, isolated_ids: [], tier1_restraint_exempt: true, status: "exempt" },
      budget_floor: { available: true, overview_ok: true, floor_bytes: 412, required_bytes: 412, budget_ceiling_bytes: 32000, safe_under_32k: true, status: "good" },
    };
    const healthyAfterWriteback = {
      ...riskHealth,
      brake_coverage: { covered: 1, total: 1, pct: 100, strong_unbraked_ids: [], status: "good" },
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const u = String(url);
        const method = (init?.method || "GET").toUpperCase();
        if (u.endsWith("/health")) {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              health_metrics: writebackBodies.length > 0 ? healthyAfterWriteback : riskHealth,
              suggested_questions: [
                { id: "q:routine", kind: "routine", label: "常规试炼：双人评审", prompt: "普通功能 PR 只有一个评审人可以直接合并吗？" },
                { id: "q:boundary", kind: "boundary_clash", label: "边界试炼：P0 故障止血", prompt: "线上 P0 故障深夜紧急止血，团队只有一人值班，可以直接回滚吗？" },
                { id: "q:oos", kind: "out_of_scope", label: "跨领域弃权", prompt: "今天中午吃什么比较清淡？" },
              ],
            }),
          };
        }
        if (u.endsWith("/sandbox-ab") && method === "POST") {
          sandboxBodies.push(JSON.parse(String(init?.body || "{}")));
          return {
            ok: true,
            json: async () => ({
              ok: true,
              mode: "offline_deterministic",
              selector_mode: "offline_deterministic",
              step1_raw_output: '{"selected_ids": ["j:release"]}',
              parsed_ids: ["j:release"],
              step2_selected_ids: ["j:release"],
              no_oracle_leak_ok: true,
              abstained: false,
              cli_request_id: "cli:req-sandbox-001",
              hit_brakes: [{ judgment_id: "j:release", kind: "exceptions", text: "目前尚无 P0 止血例外" }],
              bare_response: "裸模型回答：紧急情况下通常可以直接回滚。",
              kdna_response: "加载 .kdna 回答：依据 j:release 严禁未经双人评审直接合并。",
              health_metrics: riskHealth,
            }),
          };
        }
        if (u.endsWith("/sandbox-ab/writeback") && method === "POST") {
          const parsed = JSON.parse(String(init?.body || "{}"));
          writebackBodies.push(parsed);
          return {
            ok: true,
            json: async () => ({
              ok: true,
              session: {
                ...initial,
                updated_at: "2026-12-07T15:00:00Z",
                judgments: [
                  {
                    ...initial.judgments[0],
                    exceptions: [parsed.note],
                  },
                ],
              },
              health_metrics: healthyAfterWriteback,
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true, session: initial }) };
      }),
    );

    render(<StatefulStudio initial={initial} />);

    // Open Health & Sandbox A/B tab in 2-pane mode
    fireEvent.click(screen.getByTestId("kdna-tab-sandbox"));
    expect(await screen.findByTestId("kdna-health-meter")).toBeTruthy();
    expect(screen.getByTestId("kdna-metric-brake").textContent).toContain("0%");
    expect(screen.getByTestId("kdna-metric-brake").textContent).toContain("j:release");
    expect(screen.getByTestId("kdna-metric-isolated").textContent).toContain("已豁免");
    expect(screen.getByTestId("kdna-metric-floor").textContent).toContain("412 B");

    // Pick Boundary Clash question and run real Sandbox A/B
    fireEvent.click(screen.getByTestId("kdna-sandbox-q-boundary_clash"));
    fireEvent.click(screen.getByTestId("kdna-sandbox-run-btn"));

    expect(await screen.findByTestId("kdna-sandbox-result")).toBeTruthy();
    expect(sandboxBodies).toHaveLength(1);
    expect(sandboxBodies[0]).toMatchObject({ case_kind: "boundary_clash" });
    expect(screen.getByTestId("kdna-sandbox-no-leak-badge").textContent).toContain("零剧透");
    expect(screen.getByTestId("kdna-sandbox-selected-ids").textContent).toContain("j:release");
    expect(screen.getByTestId("kdna-sandbox-hit-brakes").textContent).toContain("j:release");
    expect(screen.getByTestId("kdna-sandbox-bare").textContent).toContain("裸模型回答");
    expect(screen.getByTestId("kdna-sandbox-kdna").textContent).toContain("加载 .kdna 回答");

    // 1-click writeback counterexample into exceptions -> brake coverage jumps to 100%
    fireEvent.change(screen.getByTestId("kdna-sandbox-writeback-note"), {
      target: { value: "P0 线上故障止血允许单人先回滚，15 分钟内补复盘记录" },
    });
    fireEvent.click(screen.getByTestId("kdna-sandbox-writeback-btn"));

    expect(await screen.findByTestId("kdna-sandbox-writeback-ok")).toBeTruthy();
    expect(writebackBodies[0]).toMatchObject({
      judgment_id: "j:release",
      field: "exceptions",
      note: "P0 线上故障止血允许单人先回滚，15 分钟内补复盘记录",
    });
    await waitFor(() => expect(screen.getByTestId("kdna-metric-brake").textContent).toContain("100%"));
  });

  it("M3: DiffSummaryCard displays all >6 modified judgments with side-by-side before/after and affected_by_change", async () => {
    const modifiedEight = Array.from({ length: 8 }, (_, idx) => {
      const id = `j:rule-${idx + 1}`;
      return {
        id,
        focus: `核心规则 ${idx + 1}`,
        before: `旧版判断表述 ${idx + 1}`,
        after: `新版升级表述 ${idx + 1}`,
        fields: ["statement", "boundaries"],
        field_diffs: [
          { field: "statement", before: `旧版判断表述 ${idx + 1}`, after: `新版升级表述 ${idx + 1}` },
          { field: "boundaries", before: "", after: `新增刹车边界 ${idx + 1}` },
        ],
      };
    });

    const revisionSession = makeSession({
      source_asset: {
        asset_id: "asset-rev-8",
        version: "1.0.0",
        title: "长体系修订",
        mode: "revise",
        next_version: "1.0.1",
      },
    });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (String(url).endsWith("/preview-kdna")) {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              bytes_b64: btoa("PK\x03\x04dummy"),
              filename: "rev.kdna",
              byte_size: 1200,
              diff_summary: {
                base_asset_id: "asset-rev-8",
                base_version: "1.0.0",
                target_version: "1.0.1",
                added: [{ id: "j:new-9", focus: "新增规则 9", statement: "新增规则正文" }],
                modified: modifiedEight,
                withdrawn: [],
                unchanged_count: 2,
                summary_lines: ["1.0.0 -> 1.0.1"],
                affected_by_change: [
                  { id: "j:downstream-10", relationship: "qualify", reason: "依赖 j:rule-1 的边界限定" },
                ],
              },
            }),
          };
        }
        return { ok: true, json: async () => ({ ok: true, session: revisionSession }) };
      }),
    );

    render(<StatefulStudio initial={revisionSession} />);
    fireEvent.click(screen.getByTestId("kdna-save-open"));

    expect(await screen.findByTestId("kdna-save-diff-summary")).toBeTruthy();
    // All 8 modified judgments rendered (zero 6-item cap!)
    for (let i = 1; i <= 8; i += 1) {
      expect(screen.getByTestId(`kdna-diff-mod-j:rule-${i}`)).toBeTruthy();
    }
    expect(screen.getAllByTestId("kdna-diff-before-j:rule-8")[0].textContent).toContain("旧版判断表述 8");
    expect(screen.getAllByTestId("kdna-diff-after-j:rule-8")[0].textContent).toContain("新版升级表述 8");
    expect(screen.getByTestId("kdna-save-diff-affected").textContent).toContain("j:downstream-10");
  });
});
