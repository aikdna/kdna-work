import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import { SoulKdnaScreen } from "./SoulKdnaScreen";
import type { SoulStatus } from "../api/soulMemoryNotes";

initI18n();

const BASE_SOUL_STATUS: SoulStatus = {
  ok: true,
  initialized: true,
  locked: false,
  asset_id: "aikdna-soul-9f2a1c04",
  vault_id: "vault-mac-88aa11",
  terminal_label: "本机工作端",
  version: "1.0.2",
  topic_count: 2,
  judgment_count: 2,
  pending_candidate_count: 2,
  candidate_cap: 24,
  snoozed_count: 0,
  auto_extract: true,
  muted: false,
  encrypted: true,
  key_fingerprint: "fp:a1b2c3d4e5f6",
  has_soul_file: true,
  corpus_jobs: [
    {
      job_id: "job-book-1",
      title: "产品决策笔记.md",
      source_type: "file",
      total_chunks: 3,
      completed_chunks: 1,
      extracted_count: 5,
      has_more: true,
      created_at: "2026-12-03T00:30:00Z",
    },
  ],
  topics: [
    {
      id: "topic-1",
      question: "面对不确定方案时如何做取舍？",
      created_at: "2026-12-01T08:00:00Z",
      updated_at: "2026-12-02T09:00:00Z",
      origin_terminal: "本机工作端",
      merged_from: null,
      judgments: [
        {
          id: "judg-1",
          statement: "优先选可逆、能快速用真实反馈证伪的小步方案。",
          applies_when: "多条路径信息不完备时",
          boundary: "涉及不可逆安全或合规红线除外",
          rationale: "减少沉没成本，保持迭代弹性",
          source_quote: "能先小步验证的就别一次性押注",
          confirmed_at: "2026-12-02T09:00:00Z",
        },
      ],
    },
    {
      id: "topic-ios-1",
      question: "审美与界面克制的底线是什么？",
      created_at: "2026-12-02T08:00:00Z",
      updated_at: "2026-12-02T10:00:00Z",
      origin_terminal: "iPhone 16 Pro",
      merged_from: {
        source_asset_id: "aikdna-soul-ios-7722",
        source_terminal: "iPhone 16 Pro",
      },
      judgments: [
        {
          id: "judg-ios-1",
          statement: "留白优先于堆满元素，宁可少放一项也不要信息窒息。",
          source_quote: "我觉得太满、留白太少，好设计应该克制",
          confirmed_at: "2026-12-02T10:00:00Z",
        },
      ],
    },
  ],
  candidates: [
    {
      id: "cand-1",
      target_topic_id: null,
      proposed_question: "评审他人交付物时先看什么？",
      proposed_statement: "先核对结论是否可复现，再讨论措辞风格。",
      proposed_applies_when: "审阅技术方案或调研报告时",
      proposed_boundary: "纯品牌文案初稿除外",
      source_quote: "先别纠结用词，数据口径得先站得住",
      source_label: "来自对话 · 周会复盘",
      signal_kind: "correction",
      suggested_boundaries: ["仅限技术评审与数据报告", "创意头脑风暴阶段除外"],
      prior_context_excerpt: "助手上一轮建议先优化标题与段落润色。",
      target_topic_hint: { mode: "new", topic_title: "评审他人交付物时先看什么？" },
      status: "pending",
      created_at: "2026-12-03T01:00:00Z",
    },
    {
      id: "cand-2",
      target_topic_id: "topic-1",
      proposed_question: "面对不确定方案时如何做取舍？",
      proposed_statement: "若两方案成本接近，选能复用既有基础设施的那个。",
      source_quote: "成本差不多就复用旧底座，别新造轮子",
      source_label: "来自碎片记录",
      signal_kind: "direct_expression",
      suggested_boundaries: ["既有底座无严重技术债时"],
      target_topic_hint: {
        mode: "existing",
        topic_id: "topic-1",
        topic_title: "面对不确定方案时如何做取舍？",
      },
      status: "pending",
      created_at: "2026-12-03T01:10:00Z",
    },
  ],
  export_receipts: [
    {
      id: "exp-001",
      exported_at: "2026-12-02T10:00:00Z",
      filename: "soul-fork-1.0.1.kdna",
      sha256: "sha256:1111222233334444",
      verified: true,
      version: "1.0.1",
      asset_id: "aikdna-soul-9f2a1c04",
    },
  ],
};

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers({ "content-type": "application/json" }),
    text: async () => JSON.stringify(body),
    json: async () => body,
  } as Response;
}

beforeEach(async () => {
  await i18n.changeLanguage("zh");
  delete (globalThis as Record<string, unknown>).__TAURI__;
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("Unexpected test request")));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  delete (globalThis as Record<string, unknown>).__TAURI__;
});

describe("SoulKdnaScreen Phase B Trinity UX", () => {
  it("renders unified 48px topbar, terminal-sovereign header with inline rename, Anti-Barnum Calibration Deck (boundary chips, undo, snooze), and searchable Read Book", async () => {
    let currentStatus = structuredClone(BASE_SOUL_STATUS);
    let lastConfirmBody: Record<string, unknown> | null = null;
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      const method = (init?.method || "GET").toUpperCase();
      if (url.endsWith("/v1/soul/status") && method === "GET") {
        return jsonResponse(currentStatus);
      }
      if (url.endsWith("/v1/soul/settings") && method === "PATCH") {
        const body = JSON.parse(String(init?.body || "{}"));
        currentStatus = {
          ...currentStatus,
          ...(typeof body.terminal_label === "string" ? { terminal_label: body.terminal_label } : {}),
          ...(typeof body.muted === "boolean" ? { muted: body.muted } : {}),
          ...(typeof body.auto_extract === "boolean" ? { auto_extract: body.auto_extract } : {}),
        };
        return jsonResponse({ ok: true, ...body, status: currentStatus });
      }
      if (url.includes("/v1/soul/candidates/cand-1/confirm") && method === "POST") {
        lastConfirmBody = JSON.parse(String(init?.body || "{}"));
        currentStatus = {
          ...currentStatus,
          version: "1.0.3",
          topic_count: 3,
          judgment_count: 3,
          pending_candidate_count: 1,
          candidates: currentStatus.candidates.filter((c) => c.id !== "cand-1"),
          topics: [
            ...currentStatus.topics,
            {
              id: "topic-2",
              question: "评审他人交付物时先看什么？",
              origin_terminal: currentStatus.terminal_label,
              merged_from: null,
              judgments: [
                {
                  id: "judg-2",
                  statement: "先核对结论是否可复现，再讨论措辞风格。",
                  boundary: "仅限技术评审与数据报告",
                  source_quote: "先别纠结用词，数据口径得先站得住",
                  confirmed_at: "2026-12-03T02:00:00Z",
                },
              ],
            },
          ],
        };
        return jsonResponse({ ok: true, status: currentStatus });
      }
      if (url.includes("/v1/soul/candidates/cand-2/ignore") && method === "POST") {
        currentStatus = {
          ...currentStatus,
          pending_candidate_count: 0,
          candidates: currentStatus.candidates.filter((c) => c.id !== "cand-2"),
        };
        return jsonResponse({ ok: true, ignored_id: "cand-2", status: currentStatus });
      }
      if (url.includes("/v1/soul/candidates/cand-2/undo") && method === "POST") {
        const restored = BASE_SOUL_STATUS.candidates[1];
        currentStatus = {
          ...currentStatus,
          pending_candidate_count: 1,
          candidates: [restored],
        };
        return jsonResponse({ ok: true, candidate: restored, status: currentStatus });
      }
      if (url.includes("/v1/soul/candidates/cand-2/snooze") && method === "POST") {
        currentStatus = {
          ...currentStatus,
          pending_candidate_count: 0,
          snoozed_count: 1,
          candidates: currentStatus.candidates.map((c) =>
            c.id === "cand-2" ? { ...c, status: "snoozed" } : c,
          ),
        };
        return jsonResponse({ ok: true, candidate_id: "cand-2", status: currentStatus });
      }
      if (url.includes("/v1/soul/judgments/judg-1") && method === "DELETE") {
        currentStatus = {
          ...currentStatus,
          judgment_count: 2,
          topics: currentStatus.topics.map((t) =>
            t.id === "topic-1" ? { ...t, judgments: [] } : t,
          ),
        };
        return jsonResponse({ ok: true, status: currentStatus });
      }
      if (url.includes("/v1/soul/topics/topic-1") && method === "DELETE") {
        currentStatus = {
          ...currentStatus,
          topic_count: 2,
          topics: currentStatus.topics.filter((t) => t.id !== "topic-1"),
        };
        return jsonResponse({ ok: true, status: currentStatus });
      }
      if (url.endsWith("/v1/soul/raw-read") && method === "GET") {
        return jsonResponse({
          ok: true,
          bytes_b64: btoa("KDNA_SOUL_BYTES"),
          filename: "soul.kdna",
          sha256: "sha256:abcdef",
        });
      }
      return jsonResponse({ ok: true });
    });
    vi.stubGlobal("fetch", fetchMock);

    const onOpenInReader = vi.fn();
    const onBack = vi.fn();
    const onOpenLocalKdna = vi.fn();
    render(
      <SoulKdnaScreen
        active
        onBack={onBack}
        onOpenInReader={onOpenInReader}
        onOpenLocalKdna={onOpenLocalKdna}
      />,
    );

    // Unified 48px topbar & Terminal-Sovereign Header (zero Book #1 jargon)
    expect(await screen.findByTestId("soul-version-badge")).toBeTruthy();
    expect(screen.getByTestId("soul-version-badge").textContent).toBe("v1.0.2");
    expect(screen.getByTestId("soul-encrypted-badge").textContent).toContain("已加密");
    expect(screen.getByTestId("soul-topbar")).toBeTruthy();
    expect(screen.getByTestId("soul-topbar-title").textContent).toContain("灵魂 KDNA");
    expect(screen.getByTestId("soul-topbar-version").textContent).toBe("v1.0.2");
    expect(screen.getByTestId("soul-topbar-badge").textContent).toContain("已加密");
    expect(screen.getByTestId("soul-hero-card").textContent).toContain("仅存于本机加密空间，绝不自动云同步");
    fireEvent.click(screen.getByTestId("soul-open-local-kdna"));
    expect(onOpenLocalKdna).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByTestId("soul-back-btn"));
    expect(onBack).toHaveBeenCalledTimes(1);

    // STRICT COGNITIVE MIRROR INVARIANT: ZERO manual creation inputs on Confirm Calibration Deck!
    const root = screen.getByTestId("soul-kdna-screen");
    expect(root.querySelectorAll("input, textarea, form").length).toBe(0);
    expect(root.textContent).not.toContain("Book #1");

    // Inline editable terminal_label via PATCH /v1/soul/settings
    fireEvent.click(screen.getByTestId("soul-terminal-label-edit-btn"));
    fireEvent.change(screen.getByTestId("soul-terminal-label-input"), { target: { value: "主力 Mac Studio" } });
    fireEvent.click(screen.getByTestId("soul-terminal-label-save-btn"));
    await waitFor(() =>
      expect(screen.getByTestId("soul-terminal-label-badge").textContent).toContain("主力 Mac Studio"),
    );

    // Smart default tab: Confirm (because pendingCount > 0) in card-by-card Deck mode
    expect(screen.getByTestId("soul-deck-progress").textContent).toContain("1 / 2");
    expect(screen.getByTestId("soul-candidate-signal").textContent).toContain("对话纠偏");
    expect(screen.getByTestId("soul-candidate-target-hint").textContent).toContain("新议题");
    expect(screen.getByTestId("soul-candidate-quote").textContent).toContain("先别纠结用词");
    expect(screen.getByTestId("soul-prior-context-toggle").textContent).toContain("当时上文（仅参照，非你的观点）");

    // Anti-Barnum Boundary Refinement Tray (clickable suggested chips + optional 1-line input)
    fireEvent.click(screen.getByTestId("soul-candidate-refine"));
    const chips = screen.getAllByTestId("soul-boundary-chip");
    expect(chips).toHaveLength(2);
    fireEvent.click(chips[0]);
    fireEvent.change(screen.getByTestId("soul-custom-boundary-input"), { target: { value: "仅限外部正式交付" } });
    fireEvent.click(screen.getByTestId("soul-boundary-confirm-btn"));
    await waitFor(() => expect(screen.getByTestId("soul-version-badge").textContent).toBe("v1.0.3"));
    expect(lastConfirmBody).toEqual({
      selected_suggested_boundaries: ["仅限技术评审与数据报告"],
      edited_boundaries: ["仅限外部正式交付"],
    });

    // Next card is cand-2 (existing topic hint) -> Dismiss with 8s Undo toast -> Undo restores it!
    expect(screen.getByTestId("soul-candidate-target-hint").textContent).toContain("并入：面对不确定方案时如何做取舍？");
    fireEvent.click(screen.getByTestId("soul-candidate-ignore"));
    await screen.findByTestId("soul-undo-toast");
    fireEvent.click(screen.getByTestId("soul-undo-btn"));
    await waitFor(() => expect(screen.queryByTestId("soul-undo-toast")).toBeNull());
    expect(screen.getByTestId("soul-candidate-card")).toBeTruthy();

    // Snooze remaining candidate -> moves to snoozed bucket
    fireEvent.click(screen.getByTestId("soul-candidate-snooze"));
    await screen.findByTestId("soul-candidates-empty");
    expect(screen.getByTestId("soul-snoozed-toggle").textContent).toContain("1");

    // Switch to Read Tab -> Search, Provenance Badge, Revoke Judgment, Remove Topic, Open 3D Reader
    fireEvent.click(screen.getByTestId("soul-tab-read"));
    expect(screen.getAllByTestId("soul-topic-room")).toHaveLength(3);
    const provenances = screen.getAllByTestId("soul-topic-provenance").map((n) => n.textContent);
    expect(provenances).toContain("合并自 iPhone 16 Pro");
    expect(provenances).toContain("本机沉淀");

    // Live search filtering
    fireEvent.change(screen.getByTestId("soul-read-search"), { target: { value: "留白" } });
    expect(screen.getAllByTestId("soul-topic-room")).toHaveLength(1);
    fireEvent.change(screen.getByTestId("soul-read-search"), { target: { value: "" } });
    expect(screen.getAllByTestId("soul-topic-room")).toHaveLength(3);

    // Confirmation-gated Revoke judgment
    fireEvent.click(screen.getAllByTestId("soul-judgment-delete-trigger")[0]);
    expect(screen.getByTestId("soul-confirm-dialog")).toBeTruthy();
    fireEvent.click(screen.getByTestId("soul-confirm-delete-btn"));
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([u, init]) => String(u).includes("/judgments/judg-1") && init?.method === "DELETE")).toBe(true),
    );

    // Confirmation-gated Remove topic
    fireEvent.click(screen.getAllByTestId("soul-topic-delete-trigger")[0]);
    fireEvent.click(screen.getByTestId("soul-confirm-delete-btn"));
    await waitFor(() => expect(screen.getAllByTestId("soul-topic-room")).toHaveLength(2));

    // Open live soul.kdna in Embedded Reader via single header CTA (no duplicate CTA in Read tab)
    expect(screen.queryByTestId("soul-read-open-reader-btn")).toBeNull();
    fireEvent.click(screen.getByTestId("soul-open-reader-btn"));
    await waitFor(() => expect(onOpenInReader).toHaveBeenCalledTimes(1));
    expect(onOpenInReader.mock.calls[0][0].fileName).toBe("soul.kdna");
  });

  it("supports Grow tab 3 growth sources (corpus chunk cursor, mine notes, mine conversations) and Cross-Device Semantic Diff Merge modal", async () => {
    let currentStatus: SoulStatus = {
      ...structuredClone(BASE_SOUL_STATUS),
      pending_candidate_count: 0,
      candidates: [],
      topics: [],
      topic_count: 0,
      judgment_count: 0,
    };
    let applyPayload: Record<string, unknown> | null = null;
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      const method = (init?.method || "GET").toUpperCase();
      if (url.endsWith("/v1/soul/status")) return jsonResponse(currentStatus);
      if (url.endsWith("/v1/soul/grow/corpus") && method === "POST") {
        const nextJob = {
          job_id: "job-essay-2",
          title: "方法论随笔",
          source_type: "paste",
          total_chunks: 2,
          completed_chunks: 1,
          extracted_count: 4,
          has_more: true,
          created_at: "2026-12-03T03:00:00Z",
        };
        currentStatus = { ...currentStatus, corpus_jobs: [nextJob, ...(currentStatus.corpus_jobs ?? [])] };
        return jsonResponse({ ok: true, job: nextJob, candidates_added: 4, status: currentStatus });
      }
      if (url.includes("/v1/soul/grow/corpus/job-book-1/next-chunk") && method === "POST") {
        currentStatus = {
          ...currentStatus,
          corpus_jobs: (currentStatus.corpus_jobs ?? []).map((j) =>
            j.job_id === "job-book-1"
              ? { ...j, completed_chunks: 2, extracted_count: 10, has_more: true }
              : j,
          ),
        };
        return jsonResponse({ ok: true, candidates_added: 5, status: currentStatus });
      }
      if (url.endsWith("/v1/soul/grow/mine-notes") && method === "POST") {
        return jsonResponse({ ok: true, scanned: 8, candidates_added: 3, status: currentStatus });
      }
      if (url.endsWith("/v1/soul/grow/mine-conversations") && method === "POST") {
        return jsonResponse({ ok: true, scanned: 12, candidates_added: 2, status: currentStatus });
      }
      if (url.endsWith("/v1/soul/import/preview") && method === "POST") {
        return jsonResponse({
          ok: true,
          preview_id: "prev-ios-1",
          source_asset_id: "aikdna-soul-ios-7722",
          source_terminal: "iPhone 16 Pro",
          source_version: "1.0.5",
          counts: { added: 1, identical: 1, boundary_enrichment: 0, conflict: 1 },
          items: [
            {
              item_id: "item-add-1",
              bucket: "added",
              topic_title: "如何安排深度思考时间？",
              incoming_conclusion: "每天上午前两小时不排会议。",
              incoming_boundaries: ["紧急故障响应除外"],
              incoming_reasons: [],
            },
            {
              item_id: "item-id-1",
              bucket: "identical",
              topic_title: "一致的议题",
              incoming_conclusion: "保持同步。",
              incoming_boundaries: [],
              incoming_reasons: [],
            },
            {
              item_id: "item-conflict-1",
              bucket: "conflict",
              topic_title: "团队沟通优先异步还是当面？",
              incoming_conclusion: "复杂分歧优先 10 分钟语音对齐。",
              incoming_boundaries: [],
              incoming_reasons: [],
              local_topic_id: "topic-comm",
              local_topic_title: "团队沟通优先异步还是当面？",
              local_conclusion: "默认书面异步沉淀，减少打断。",
              local_boundaries: [],
            },
          ],
        });
      }
      if (url.endsWith("/v1/soul/import/apply") && method === "POST") {
        applyPayload = JSON.parse(String(init?.body || "{}"));
        return jsonResponse({ ok: true, applied: 0, queued: 2, skipped: 1, status: currentStatus });
      }
      return jsonResponse({ ok: true });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<SoulKdnaScreen active />);
    // Empty status -> Smart default tab is "grow"!
    await screen.findByTestId("soul-grow-panel");

    // 1. Paste corpus + next-chunk extraction
    fireEvent.click(screen.getByTestId("soul-corpus-tab-paste"));
    fireEvent.change(screen.getByTestId("soul-corpus-title-input"), { target: { value: "方法论随笔" } });
    fireEvent.change(screen.getByTestId("soul-corpus-paste-input"), { target: { value: "长文测试内容……" } });
    fireEvent.click(screen.getByTestId("soul-corpus-submit-btn"));
    await waitFor(() => expect(screen.getByTestId("soul-corpus-result").textContent).toContain("4"));

    const existingJob = screen
      .getAllByTestId("soul-corpus-job")
      .find((el) => el.getAttribute("data-job-id") === "job-book-1")!;
    fireEvent.click(within(existingJob).getByTestId("soul-corpus-next-chunk"));
    await waitFor(() => expect(existingJob.textContent).toContain("2 / 3"));

    // 2. Mine notes & 3. Mine recent conversations
    fireEvent.click(screen.getByTestId("soul-mine-notes-btn"));
    await waitFor(() => expect(screen.getByTestId("soul-mine-notes-result").textContent).toContain("扫描 8 条，新发现 3 条"));

    fireEvent.click(screen.getByTestId("soul-mine-conversations-btn"));
    await waitFor(() =>
      expect(screen.getByTestId("soul-mine-conversations-result").textContent).toContain("扫描 12 条，新发现 2 条"),
    );

    // 4. Cross-Device Import & Semantic Diff Modal
    fireEvent.click(screen.getByTestId("soul-open-import-modal-btn"));
    await screen.findByTestId("soul-import-modal");
    const mockFile = new File(["KDNA_ENCRYPTED_BYTES"], "iphone-soul.kdna", { type: "application/octet-stream" });
    fireEvent.change(screen.getByTestId("soul-import-file-input"), { target: { files: [mockFile] } });
    fireEvent.change(screen.getByTestId("soul-import-passphrase"), { target: { value: "secret-pass" } });
    fireEvent.click(screen.getByTestId("soul-import-preview-btn"));

    await screen.findByTestId("soul-import-step-diff");
    expect(screen.getByTestId("soul-import-count-added").textContent).toContain("1");
    expect(screen.getByTestId("soul-import-count-conflict").textContent).toContain("1");

    // Resolve conflict via "双存并补场景边界" with quick scope chips
    const conflictItem = screen
      .getAllByTestId("soul-import-item")
      .find((el) => el.getAttribute("data-bucket") === "conflict")!;
    fireEvent.click(within(conflictItem).getByTestId("soul-import-action-keep_both_scoped"));
    const localChips = within(conflictItem).getAllByTestId("soul-import-local-scope-chip");
    const incomingChips = within(conflictItem).getAllByTestId("soul-import-incoming-scope-chip");
    fireEvent.click(localChips[0]); // 仅限工作场景
    fireEvent.click(incomingChips[1]); // 仅限个人生活

    fireEvent.click(screen.getByTestId("soul-import-apply-btn"));
    await screen.findByTestId("soul-import-receipt");
    expect(applyPayload).toMatchObject({
      preview_id: "prev-ios-1",
      mode: "calibration_deck",
      decisions: expect.arrayContaining([
        expect.objectContaining({ item_id: "item-add-1", action: "accept" }),
        expect.objectContaining({
          item_id: "item-conflict-1",
          action: "keep_both_scoped",
          local_scope: "仅限工作场景",
          incoming_scope: "仅限个人生活",
        }),
      ]),
    });
    expect(applyPayload).not.toHaveProperty("initialize_if_missing");
  });

  it("jumps straight to Read tab and highlights target topic when initialTopicId is passed from Chat", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse(BASE_SOUL_STATUS)),
    );
    render(<SoulKdnaScreen active initialTopicId="topic-ios-1" initialTopicKey={1} />);
    await screen.findByTestId("soul-read-panel");
    const highlighted = screen
      .getAllByTestId("soul-topic-room")
      .find((el) => el.getAttribute("data-topic-id") === "topic-ios-1")!;
    expect(highlighted.getAttribute("data-highlighted")).toBe("true");
    expect(within(highlighted).getByTestId("soul-topic-highlighted-badge")).toBeTruthy();
  });

  it("enforces strict 3-step Biometric Authenticated Fork Export with offline password warning, OS auth, local passphrase fallback, and mute toggle", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      const method = (init?.method || "GET").toUpperCase();
      if (url.endsWith("/v1/soul/status")) return jsonResponse(BASE_SOUL_STATUS);
      if (url.endsWith("/v1/soul/settings") && method === "PATCH") {
        const body = JSON.parse(String(init?.body || "{}"));
        return jsonResponse({
          ok: true,
          ...body,
          status: { ...BASE_SOUL_STATUS, ...body },
        });
      }
      if (url.endsWith("/v1/soul/fork-export") && method === "POST") {
        const body = JSON.parse(String(init?.body || "{}"));
        return jsonResponse({
          ok: true,
          bytes_b64: btoa("FORK_CONTAINER_060"),
          filename: "soul-fork-1.0.2.kdna",
          sha256: "sha256:deadbeef",
          verified: true,
          readback_verified: true,
          receipt: {
            id: body.os_auth_receipt ? "exp-bio-1" : "exp-fallback-1",
            exported_at: "2026-12-03T03:00:00Z",
            filename: "soul-fork-1.0.2.kdna",
            sha256: "sha256:deadbeef",
            verified: true,
            version: "1.0.2",
          },
        });
      }
      return jsonResponse({ ok: true });
    });
    vi.stubGlobal("fetch", fetchMock);
    const createObjectUrl = vi.fn(() => "blob:mock-fork");
    const revokeObjectUrl = vi.fn();
    vi.stubGlobal("URL", { ...URL, createObjectURL: createObjectUrl, revokeObjectURL: revokeObjectUrl });

    (globalThis as Record<string, unknown>).__TAURI__ = {
      core: {
        invoke: vi.fn(async (cmd: string) => {
          if (cmd === "authenticate_os_user") {
            return {
              authenticated: true,
              receipt: "os-auth-receipt-xyz",
              method: "biometric",
              fallback_required: false,
            };
          }
          if (cmd === "save_kdna_original") {
            return { saved: true, cancelled: false, writtenBytes: 18, fileName: "soul-fork-1.0.2.kdna", handoff: "dialog" };
          }
          return null;
        }),
      },
    };

    render(<SoulKdnaScreen active />);
    await screen.findByTestId("soul-hero-card");

    // Overflow menu -> toggle muted, toggle auto-extract, inspect tech info
    fireEvent.click(screen.getByTestId("soul-overflow-btn"));
    fireEvent.click(screen.getByTestId("soul-toggle-muted"));
    await screen.findByTestId("soul-muted-badge");

    fireEvent.click(screen.getByTestId("soul-overflow-btn"));
    fireEvent.click(screen.getByTestId("soul-toggle-auto-extract"));
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([u, init]) => String(u).endsWith("/v1/soul/settings") && init?.method === "PATCH")).toBe(true),
    );

    fireEvent.click(screen.getByTestId("soul-overflow-btn"));
    fireEvent.click(screen.getByTestId("soul-menu-tech-info"));
    expect(screen.getByTestId("soul-key-fingerprint").textContent).toBe("fp:a1b2c3d4e5f6");
    expect(screen.getAllByTestId("soul-export-receipt-row")).toHaveLength(1);
    fireEvent.click(screen.getByText("关闭"));

    // Overflow menu -> Fork Export 3-step flow
    fireEvent.click(screen.getByTestId("soul-overflow-btn"));
    fireEvent.click(screen.getByTestId("soul-menu-fork-export"));
    expect(screen.getByTestId("soul-fork-step-1")).toBeTruthy();
    expect(screen.getByTestId("soul-fork-offline-password-warning").textContent).toContain(
      "密码仅用于本地加密，AIKDNA 永不保存也无法找回，请妥善记录。",
    );

    const step1Next = screen.getByTestId("soul-fork-step1-next") as HTMLButtonElement;
    expect(step1Next.disabled).toBe(true);
    fireEvent.click(screen.getByTestId("soul-fork-risk-checkbox"));
    fireEvent.change(screen.getByTestId("soul-fork-passphrase"), { target: { value: "strong-fork-pass-123" } });
    fireEvent.change(screen.getByTestId("soul-fork-passphrase-confirm"), { target: { value: "strong-fork-pass-123" } });
    expect(step1Next.disabled).toBe(false);
    fireEvent.click(step1Next);

    expect(screen.getByTestId("soul-fork-step-2")).toBeTruthy();
    expect(screen.getByTestId("soul-fork-private-key-notice").textContent).toContain("本机私钥绝不导出");
    fireEvent.click(screen.getByTestId("soul-fork-step2-next"));

    expect(screen.getByTestId("soul-fork-step-3")).toBeTruthy();
    fireEvent.click(screen.getByTestId("soul-fork-auth-btn"));
    await screen.findByTestId("soul-fork-verified-badge");
    expect(screen.getByTestId("soul-fork-receipt").textContent).toContain("sha256:deadbeef");
    expect(screen.getByTestId("soul-fork-receipt").textContent).toContain("exp-bio-1");
    fireEvent.click(screen.getByTestId("soul-fork-done-btn"));

    // Headless fallback
    delete (globalThis as Record<string, unknown>).__TAURI__;
    fireEvent.click(screen.getByTestId("soul-overflow-btn"));
    fireEvent.click(screen.getByTestId("soul-menu-fork-export"));
    fireEvent.click(screen.getByTestId("soul-fork-risk-checkbox"));
    fireEvent.change(screen.getByTestId("soul-fork-passphrase"), { target: { value: "another-pass-999" } });
    fireEvent.change(screen.getByTestId("soul-fork-passphrase-confirm"), { target: { value: "another-pass-999" } });
    fireEvent.click(screen.getByTestId("soul-fork-step1-next"));
    fireEvent.click(screen.getByTestId("soul-fork-step2-next"));
    fireEvent.click(screen.getByTestId("soul-fork-auth-btn"));

    const fallbackInput = await screen.findByTestId("soul-fork-local-passphrase");
    fireEvent.change(fallbackInput, { target: { value: "my-local-unlock" } });
    fireEvent.click(screen.getByTestId("soul-fork-fallback-submit"));
    await screen.findByTestId("soul-fork-verified-badge");
    expect(screen.getByTestId("soul-fork-receipt").textContent).toContain("exp-fallback-1");
  });

  it("supports bootstrapping uninitialized Soul KDNA cleanly", async () => {
    let initialized = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url.endsWith("/v1/soul/bootstrap") && init?.method === "POST") {
          initialized = true;
          return jsonResponse({
            ok: true,
            bootstrapped: true,
            status: {
              ...BASE_SOUL_STATUS,
              topics: [],
              candidates: [],
              topic_count: 0,
              judgment_count: 0,
              pending_candidate_count: 0,
            },
          });
        }
        return jsonResponse({
          ...BASE_SOUL_STATUS,
          initialized,
          topics: [],
          candidates: [],
          topic_count: 0,
          judgment_count: 0,
          pending_candidate_count: 0,
        });
      }),
    );

    render(<SoulKdnaScreen active />);
    const bootBtn = await screen.findByTestId("soul-bootstrap-btn");
    expect(screen.getByTestId("soul-access-state").textContent).toContain(i18n.t("soulScreen.keychainHelp"));
    expect(initialized).toBe(false);
    fireEvent.click(bootBtn);
    await screen.findByTestId("soul-version-badge");
  });
});

describe("Soul KDNA access", () => {
  const lockedStatus = { ok: true, initialized: true, locked: true };

  it.each([
    {
      name: "confirming a candidate",
      path: "/candidates/cand-1/confirm",
      method: "POST",
      act: () => fireEvent.click(screen.getByTestId("soul-candidate-confirm")),
    },
    {
      name: "changing the device label",
      path: "/settings",
      method: "PATCH",
      act: () => {
        fireEvent.click(screen.getByTestId("soul-terminal-label-edit-btn"));
        fireEvent.change(screen.getByTestId("soul-terminal-label-input"), { target: { value: "New label" } });
        fireEvent.click(screen.getByTestId("soul-terminal-label-save-btn"));
      },
    },
    {
      name: "opening the original",
      path: "/raw-read",
      method: "GET",
      act: () => fireEvent.click(screen.getByTestId("soul-open-reader-btn")),
    },
  ])("offers manual unlock when the sidecar relocks before $name", async ({ path, method, act: perform }) => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/status")) return jsonResponse(BASE_SOUL_STATUS);
      if (url.endsWith(path) && (init?.method || "GET") === method) {
        return jsonResponse({ ok: false, code: "SOUL_LOCKED", error: "raw lock explanation" }, 423);
      }
      throw new Error("Unexpected test request");
    });
    vi.stubGlobal("fetch", fetchMock);
    const onOpenInReader = vi.fn();
    render(<SoulKdnaScreen active onOpenInReader={onOpenInReader} />);

    await screen.findByTestId("soul-candidate-card");
    perform();
    expect(await screen.findByTestId("soul-unlock-btn")).toBeTruthy();
    expect(screen.getByTestId("soul-access-error").textContent).toBe(i18n.t("soulScreen.accessLocked"));
    expect(screen.queryByTestId("soul-candidate-card")).toBeNull();
    expect(screen.queryByTestId("soul-open-reader-btn")).toBeNull();
    expect(onOpenInReader).not.toHaveBeenCalled();
    expect(fetchMock.mock.calls.map(([url]) => new URL(url).pathname)).toEqual([
      "/v1/soul/status", `/v1/soul${path}`,
    ]);
  });

  it("ignores a pre-restart status reply after the sidecar reports a lock", async () => {
    let complete: (reply: Response) => void = () => {};
    const oldStatus = new Promise<Response>((resolve) => { complete = resolve; });
    let reads = 0;
    const fetchMock = vi.fn(async (url: string) => {
      if (url.endsWith("/status")) return ++reads === 1 ? jsonResponse(BASE_SOUL_STATUS) : oldStatus;
      if (url.endsWith("/raw-read")) return jsonResponse({ ok: false, code: "SOUL_LOCKED" }, 423);
      throw new Error("Unexpected test request");
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<SoulKdnaScreen active onOpenInReader={vi.fn()} />);
    const open = await screen.findByTestId("soul-open-reader-btn");
    await act(async () => window.dispatchEvent(new Event("coworker:soul-candidates-updated")));
    expect(reads).toBe(2);
    fireEvent.click(open);
    const unlock = await screen.findByTestId("soul-unlock-btn");
    await act(async () => complete(jsonResponse(BASE_SOUL_STATUS)));
    expect(screen.getByTestId("soul-unlock-btn")).toBe(unlock);
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith("/unlock"))).toHaveLength(0);
  });

  it("keeps a different action failure on the current screen", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => url.endsWith("/status")
      ? jsonResponse(BASE_SOUL_STATUS)
      : jsonResponse({ ok: false, code: "SOUL_OTHER_FAILURE", error: "Original action error" }, 423)));
    render(<SoulKdnaScreen active onOpenInReader={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("soul-open-reader-btn"));
    expect((await screen.findByTestId("soul-error-banner")).textContent).toContain("Original action error");
    expect(screen.getByTestId("soul-open-reader-btn")).toBeTruthy();
    expect(screen.queryByTestId("soul-unlock-btn")).toBeNull();
  });

  it.each([false, true])("unlocks only after an explicit click (review only: %s)", async (reviewOnly) => {
    let finishDenied: (reply: Response) => void = () => {};
    const denied = new Promise<Response>((resolve) => { finishDenied = resolve; });
    const unlock = vi.fn<(init?: RequestInit) => Promise<Response>>()
      .mockReturnValueOnce(denied).mockResolvedValue(jsonResponse({ ok: true, status: BASE_SOUL_STATUS }));
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/v1/soul/status")) return jsonResponse(lockedStatus);
      if (url.endsWith("/v1/soul/unlock")) return unlock(init);
      throw new Error("Unexpected test request");
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<SoulKdnaScreen active reviewOnly={reviewOnly} />);

    const unlockButton = await screen.findByTestId("soul-unlock-btn");
    expect(screen.getByTestId("soul-access-state").textContent).toContain(i18n.t("soulScreen.keychainHelp"));
    expect(screen.queryByTestId("soul-candidate-card")).toBeNull();
    expect(screen.queryByTestId("soul-bootstrap-btn")).toBeNull();
    expect(screen.queryByTestId("soul-restore-btn")).toBeNull();
    await act(async () => window.dispatchEvent(new Event("coworker:soul-candidates-updated")));
    expect(unlock).not.toHaveBeenCalled();

    fireEvent.click(unlockButton, { detail: 1 });
    fireEvent.click(unlockButton, { detail: 2 });
    expect(unlock).toHaveBeenCalledTimes(1);
    expect(unlock.mock.calls[0][0]).toMatchObject({ method: "POST" });
    expect(unlock.mock.calls[0][0]?.body).toBeUndefined();
    await act(async () => finishDenied(jsonResponse({ ok: false, code: "SOUL_KEY_UNAVAILABLE", error: "raw OS failure" }, 503)));
    const error = await screen.findByTestId("soul-access-error");
    expect(error.textContent).toContain(i18n.t("soulScreen.keyUnavailable"));
    expect(error.textContent).not.toContain("raw OS failure");
    expect(screen.queryByTestId("soul-legacy-unlock-btn")).toBeNull();
    fireEvent.click(unlockButton, { detail: 2 });
    expect(unlock).toHaveBeenCalledTimes(1);

    fireEvent.click(unlockButton, { detail: 0 });
    await screen.findByTestId("soul-candidate-card");
    expect(screen.queryByTestId("soul-access-state")).toBeNull();
    expect(unlock).toHaveBeenCalledTimes(2);
  });

  it.each([
    ["SOUL_KEY_BUSY", "accessBusy"],
    ["SOUL_KEY_TIMEOUT", "accessTimeout"],
    ["SOUL_LOCKED", "accessLocked"],
  ])("explains %s without exposing the error body", async (code, message) => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => url.endsWith("/status")
      ? jsonResponse(lockedStatus)
      : jsonResponse({ ok: false, code, error: "raw OS failure" }, 503)));
    render(<SoulKdnaScreen active />);
    fireEvent.click(await screen.findByTestId("soul-unlock-btn"));
    expect((await screen.findByTestId("soul-access-error")).textContent).toBe(i18n.t(`soulScreen.${message}`));
    expect(screen.getByTestId("soul-unlock-btn")).toBeTruthy();
    expect(screen.queryByTestId("soul-legacy-unlock-btn")).toBeNull();
  });

  it("tries a legacy key only after the user selects the offered retry", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/status")) return jsonResponse(lockedStatus);
      if (!url.endsWith("/unlock")) throw new Error("Unexpected test request");
      return init?.body
        ? jsonResponse({ ok: true, status: BASE_SOUL_STATUS })
        : jsonResponse({ ok: false, code: "SOUL_LEGACY_KEY_AVAILABLE" }, 409);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<SoulKdnaScreen active />);
    fireEvent.click(await screen.findByTestId("soul-unlock-btn"));
    const legacyButton = await screen.findByTestId("soul-legacy-unlock-btn");
    await act(async () => window.dispatchEvent(new Event("coworker:soul-candidates-updated")));
    fireEvent.click(legacyButton, { detail: 2 });
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith("/unlock"))).toHaveLength(1);

    fireEvent.click(legacyButton);
    await screen.findByTestId("soul-candidate-card");
    const requests = fetchMock.mock.calls.filter(([url]) => url.endsWith("/unlock"));
    expect(requests).toHaveLength(2);
    expect(JSON.parse(String(requests[1][1]?.body))).toEqual({ legacy_key: true });
  });

  it("shares one unlock request across multiple Soul entries in the same window", async () => {
    let finish: (reply: Response) => void = () => {};
    const hold = new Promise<Response>((resolve) => { finish = resolve; });
    const fetchMock = vi.fn(async (url: string) => {
      if (url.endsWith("/status")) return jsonResponse(lockedStatus);
      if (url.endsWith("/unlock")) return hold;
      throw new Error("Unexpected test request");
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<><SoulKdnaScreen active /><SoulKdnaScreen active reviewOnly /></>);
    const [first, second] = await screen.findAllByTestId("soul-unlock-btn");
    fireEvent.click(first);
    fireEvent.click(second);
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith("/unlock"))).toHaveLength(1);
    await act(async () => finish(jsonResponse({ ok: true, status: BASE_SOUL_STATUS })));
    expect(screen.queryAllByTestId("soul-access-state")).toHaveLength(0);
  });

  it("makes the initial restore write explicit and keeps preview read-only", async () => {
    const fetchMock = vi.fn(async (url: string, _init?: RequestInit) => {
      if (url.endsWith("/status")) return jsonResponse({ ok: true, initialized: false, locked: false });
      if (url.endsWith("/import/preview")) return jsonResponse({
        ok: true,
        preview_id: "restore-preview",
        items: [{ item_id: "judgment", bucket: "added", topic_title: "Restored topic" }],
      });
      if (url.endsWith("/import/apply")) return jsonResponse({ ok: true, applied: 1, status: BASE_SOUL_STATUS });
      throw new Error("Unexpected test request");
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<SoulKdnaScreen active />);
    fireEvent.click(await screen.findByTestId("soul-restore-btn"));
    fireEvent.change(screen.getByTestId("soul-import-file-input"), {
      target: { files: [new File(["synthetic fixture"], "soul.kdna")] },
    });
    fireEvent.click(screen.getByTestId("soul-import-preview-btn"));
    const apply = await screen.findByTestId("soul-import-apply-btn");
    expect(apply.textContent).toBe(i18n.t("soulScreen.importInitializeAction"));
    const description = document.getElementById(apply.getAttribute("aria-describedby") || "");
    expect(description?.textContent).toContain(i18n.t("soulScreen.keychainHelp"));
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith("/import/apply"))).toHaveLength(0);

    fireEvent.click(apply);
    await screen.findByTestId("soul-import-receipt");
    const applied = fetchMock.mock.calls.filter(([url]) => url.endsWith("/import/apply"));
    expect(applied).toHaveLength(1);
    expect(JSON.parse(String(applied[0][1]?.body))).toMatchObject({ initialize_if_missing: true });
  });
});
