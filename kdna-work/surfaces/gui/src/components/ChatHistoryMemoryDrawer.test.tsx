import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import { ChatHistoryMemoryDrawer } from "./ChatHistoryMemoryDrawer";
import type { SessionInfo } from "../types";

initI18n();

const SAMPLE_SESSIONS: SessionInfo[] = [
  {
    session_id: "sess-1",
    title: "Q4 产品路线复盘",
    workspace: "/ws/product",
    agent: "cowork",
    model: "claude-sonnet",
    mode: "interactive",
    messages: 6,
    updated_at: "2026-12-03T01:00:00Z",
  },
  {
    session_id: "sess-2",
    title: "API 设计评审会议",
    workspace: "/ws/eng",
    agent: "cowork",
    model: "claude-sonnet",
    mode: "interactive",
    messages: 4,
    updated_at: "2026-12-02T14:00:00Z",
  },
];

const ACTIVE_MEMORIES = [
  {
    id: "mem-1",
    category: "identity",
    content: "我是产品负责人，负责 B2B 工作流工具。",
    created_at: "2026-11-10T08:00:00Z",
    valid_at: "2026-11-10T08:00:00Z",
    invalid_at: null,
    superseded_by: null,
    pinned: true,
    user_verified: true,
    source: { kind: "manual" },
  },
  {
    id: "mem-2",
    category: "preference",
    content: "汇报时先给三行结论，再展开数据依据。",
    created_at: "2026-11-20T08:00:00Z",
    valid_at: "2026-11-20T08:00:00Z",
    invalid_at: null,
    superseded_by: null,
    pinned: false,
    user_verified: false,
    source: { kind: "chat", conversation_id: "sess-1" },
  },
];

const SUPERSEDED_MEMORY = {
  id: "mem-old-1",
  category: "preference",
  content: "汇报时先讲完整背景再给结论。",
  created_at: "2026-10-01T08:00:00Z",
  valid_at: "2026-10-01T08:00:00Z",
  invalid_at: "2026-11-20T08:00:00Z",
  superseded_by: "mem-2",
  pinned: false,
  user_verified: false,
  source: { kind: "chat", conversation_id: "sess-0" },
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
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("ChatHistoryMemoryDrawer", () => {
  it("supports searchable history, distill-to-note toast link, confirmation-gated cascade delete, and has zero Clear All button", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.includes("/v1/conversations/sess-1/distill-to-note") && init?.method === "POST") {
        return jsonResponse({
          ok: true,
          note: {
            id: "note-distilled-1",
            text: "【议题】路线取舍\n【核心判断】先做核心闭环",
            original_text: "【议题】路线取舍\n【核心判断】先做核心闭环",
            domain_id: null,
            created_at: "2026-12-03T02:00:00Z",
            updated_at: "2026-12-03T02:00:00Z",
          },
          soul_candidates_added: 1,
        });
      }
      return jsonResponse({ ok: true, items: [], auto_learning: true, total: 0, active_count: 0, superseded_count: 0 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const onClose = vi.fn();
    const onSelectSession = vi.fn();
    const onRenameSession = vi.fn();
    const onDeleteSession = vi.fn();
    const onOpenNotes = vi.fn();
    const onOpenSoul = vi.fn();

    render(
      <ChatHistoryMemoryDrawer
        open
        initialTab="history"
        onClose={onClose}
        sessions={SAMPLE_SESSIONS}
        activeSessionId="sess-1"
        onSelectSession={onSelectSession}
        onRenameSession={onRenameSession}
        onDeleteSession={onDeleteSession}
        onOpenNotes={onOpenNotes}
        onOpenSoul={onOpenSoul}
      />,
    );

    const drawer = screen.getByTestId("chat-history-memory-drawer");
    // ZERO global Clear All History button!
    expect(drawer.textContent).not.toMatch(/清空全部|清除所有|Clear All/i);

    // Search filters history rows
    fireEvent.change(screen.getByTestId("chat-drawer-history-search"), { target: { value: "路线" } });
    expect(screen.getAllByTestId("chat-drawer-session-row")).toHaveLength(1);
    fireEvent.change(screen.getByTestId("chat-drawer-history-search"), { target: { value: "" } });
    expect(screen.getAllByTestId("chat-drawer-session-row")).toHaveLength(2);

    // Per-row ⋯ menu -> 提炼判断到记录 -> toast with Notes link & Soul link
    fireEvent.click(screen.getAllByTestId("chat-drawer-session-menu-btn")[0]);
    fireEvent.click(screen.getByTestId("chat-drawer-distill-btn"));
    const toast = await screen.findByTestId("chat-drawer-distill-toast");
    expect(toast.textContent).toContain("Q4 产品路线复盘");
    fireEvent.click(screen.getByTestId("chat-drawer-toast-open-notes"));
    expect(onOpenNotes).toHaveBeenCalledTimes(1);

    // Per-row ⋯ menu -> Rename
    fireEvent.click(screen.getAllByTestId("chat-drawer-session-menu-btn")[0]);
    fireEvent.click(screen.getByTestId("chat-drawer-rename-btn"));
    fireEvent.change(screen.getByTestId("chat-drawer-rename-input"), { target: { value: "Q4 路线最终版" } });
    fireEvent.click(screen.getByTestId("chat-drawer-rename-save"));
    expect(onRenameSession).toHaveBeenCalledWith("sess-1", "Q4 路线最终版");
    await waitFor(() =>
      expect(screen.getAllByTestId("chat-drawer-session-menu-btn")).toHaveLength(2),
    );

    // Per-row ⋯ menu -> Confirmation-gated Delete with explicit cascade memory note
    fireEvent.click(screen.getAllByTestId("chat-drawer-session-menu-btn")[1]);
    fireEvent.click(screen.getByTestId("chat-drawer-delete-btn"));
    expect(screen.getByTestId("chat-drawer-delete-confirm-dialog")).toBeTruthy();
    expect(screen.getByTestId("chat-drawer-delete-cascade-note").textContent).toContain("级联清理");
    expect(onDeleteSession).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("chat-drawer-delete-confirm-btn"));
    await waitFor(() => expect(onDeleteSession).toHaveBeenCalledWith("sess-2"));
  });

  it("supports Memory tab auto-learning toggle, 4 category filters, add/pin/edit/delete, and superseded history viewer", async () => {
    let autoLearning = true;
    let items = [...ACTIVE_MEMORIES];
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      const method = (init?.method || "GET").toUpperCase();
      if (url.includes("/v1/memory/items") && method === "GET") {
        const parsed = new URL(url, "http://127.0.0.1:8765");
        const cat = parsed.searchParams.get("category") || "";
        const q = (parsed.searchParams.get("q") || "").toLowerCase();
        const incSup = parsed.searchParams.get("include_superseded") === "true";
        let list = incSup ? [...items, SUPERSEDED_MEMORY] : [...items];
        if (cat) list = list.filter((m) => m.category === cat);
        if (q) list = list.filter((m) => m.content.toLowerCase().includes(q));
        return jsonResponse({
          ok: true,
          auto_learning: autoLearning,
          items: list,
          total: list.length,
          active_count: list.filter((m) => !m.invalid_at).length,
          superseded_count: 1,
        });
      }
      if (url.endsWith("/v1/memory/settings") && method === "PATCH") {
        const body = JSON.parse(String(init?.body || "{}"));
        autoLearning = Boolean(body.auto_learning);
        return jsonResponse({ ok: true, auto_learning: autoLearning });
      }
      if (url.endsWith("/v1/memory/items") && method === "POST") {
        const body = JSON.parse(String(init?.body || "{}"));
        const created = {
          id: "mem-new-1",
          category: body.category,
          content: body.content,
          created_at: "2026-12-03T02:30:00Z",
          valid_at: "2026-12-03T02:30:00Z",
          invalid_at: null,
          superseded_by: null,
          pinned: false,
          user_verified: true,
          source: { kind: "manual" },
        };
        items = [created, ...items];
        return jsonResponse({ ok: true, item: created });
      }
      if (url.includes("/v1/memory/items/mem-2") && method === "PATCH") {
        const body = JSON.parse(String(init?.body || "{}"));
        items = items.map((m) => (m.id === "mem-2" ? { ...m, ...body } : m));
        return jsonResponse({ ok: true, item: items.find((m) => m.id === "mem-2") });
      }
      if (url.includes("/v1/memory/items/mem-2") && method === "DELETE") {
        items = items.filter((m) => m.id !== "mem-2");
        return jsonResponse({ ok: true, deleted_id: "mem-2" });
      }
      return jsonResponse({ ok: true });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ChatHistoryMemoryDrawer
        open
        initialTab="memory"
        onClose={vi.fn()}
        sessions={SAMPLE_SESSIONS}
        onSelectSession={vi.fn()}
        onRenameSession={vi.fn()}
        onDeleteSession={vi.fn()}
      />,
    );

    // Wait for memories to load
    await waitFor(() => expect(screen.getAllByTestId("chat-drawer-memory-card")).toHaveLength(2));

    // Toggle auto-learning
    const switchBtn = screen.getByTestId("chat-drawer-auto-learning-toggle");
    expect(switchBtn.getAttribute("aria-checked")).toBe("true");
    fireEvent.click(switchBtn);
    await waitFor(() => expect(switchBtn.getAttribute("aria-checked")).toBe("false"));

    // Filter by category (identity / preference / project / fact)
    fireEvent.click(screen.getByTestId("chat-drawer-mem-filter-identity"));
    await waitFor(() => expect(screen.getAllByTestId("chat-drawer-memory-card")).toHaveLength(1));
    fireEvent.click(screen.getByTestId("chat-drawer-mem-filter-all"));
    await waitFor(() => expect(screen.getAllByTestId("chat-drawer-memory-card")).toHaveLength(2));

    // Manual add memory
    fireEvent.click(screen.getByTestId("chat-drawer-add-memory-toggle"));
    fireEvent.change(screen.getByTestId("chat-drawer-add-memory-category"), { target: { value: "project" } });
    fireEvent.change(screen.getByTestId("chat-drawer-add-memory-input"), { target: { value: "当前主项目是 KDNA Work。" } });
    fireEvent.click(screen.getByTestId("chat-drawer-add-memory-submit"));
    await waitFor(() => expect(screen.getAllByTestId("chat-drawer-memory-card")).toHaveLength(3));

    // Pin & Edit mem-2
    const cards = screen.getAllByTestId("chat-drawer-memory-card");
    const mem2Card = cards.find((el) => el.getAttribute("data-memory-id") === "mem-2")!;
    fireEvent.click(mem2Card.querySelector('[data-testid="chat-drawer-mem-pin"]')!);
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([u, init]) => String(u).includes("/v1/memory/items/mem-2") && init?.method === "PATCH")).toBe(true),
    );

    fireEvent.click(mem2Card.querySelector('[data-testid="chat-drawer-mem-edit"]')!);
    fireEvent.change(screen.getByTestId("chat-drawer-mem-edit-input"), { target: { value: "汇报时先给两行结论。" } });
    fireEvent.click(screen.getByTestId("chat-drawer-mem-edit-save"));
    await waitFor(() => expect(screen.getByText("汇报时先给两行结论。")).toBeTruthy());

    // Expand collapsible Superseded history viewer
    fireEvent.click(screen.getByTestId("chat-drawer-superseded-toggle"));
    await waitFor(() => expect(screen.getAllByTestId("chat-drawer-superseded-card")).toHaveLength(1));
    expect(screen.getByTestId("chat-drawer-superseded-card").textContent).toContain("先讲完整背景");

    // Delete mem-2
    const updatedMem2 = screen
      .getAllByTestId("chat-drawer-memory-card")
      .find((el) => el.getAttribute("data-memory-id") === "mem-2")!;
    fireEvent.click(updatedMem2.querySelector('[data-testid="chat-drawer-mem-delete"]')!);
    await waitFor(() => expect(screen.getAllByTestId("chat-drawer-memory-card")).toHaveLength(2));
  });
});
