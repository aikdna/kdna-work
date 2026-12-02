import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import { KdnaNotesView } from "./KdnaNotesView";
import type { NoteDomain, NoteItem } from "../api/soulMemoryNotes";

initI18n();

const INITIAL_DOMAINS: NoteDomain[] = [
  {
    id: "dom-writing",
    name: "写作判断",
    aligned_asset_id: "asset:human-writing-system",
    created_at: "2026-12-01T08:00:00Z",
    note_count: 1,
  },
];

const INITIAL_NOTES: NoteItem[] = [
  {
    id: "note-1",
    text: "开篇第一句直接给冲突，不要铺垫背景。",
    original_text: "写文章开头别铺垫背景，直接给冲突。",
    domain_id: "dom-writing",
    kind: "judgment",
    origin: "notes_home",
    created_at: "2026-12-01T09:00:00Z",
    updated_at: "2026-12-02T09:00:00Z",
  },
  {
    id: "note-2",
    text: "接口设计优先保证幂等性，尤其是重试链路。",
    original_text: "接口设计优先保证幂等性，尤其是重试链路。",
    domain_id: null,
    kind: "note",
    origin: "quick_capture",
    created_at: "2026-12-03T01:00:00Z",
    updated_at: "2026-12-03T01:00:00Z",
  },
  {
    id: "note-3",
    text: "错误码必须带可行动提示，不能只抛 500。",
    original_text: "错误码必须带可行动提示，不能只抛 500。",
    domain_id: null,
    kind: "note",
    origin: "quick_capture",
    created_at: "2026-12-03T01:05:00Z",
    updated_at: "2026-12-03T01:05:00Z",
  },
  {
    id: "note-4",
    text: "今天天气不错，买杯咖啡。",
    original_text: "今天天气不错，买杯咖啡。",
    domain_id: null,
    kind: "note",
    origin: "quick_capture",
    created_at: "2026-12-03T01:10:00Z",
    updated_at: "2026-12-03T01:10:00Z",
  },
];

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
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("KdnaNotesView + NotesOrganizeModal + 8s Reverse Undo", () => {
  it("captures notes with Klein-blue on-demand save, preserves immutable original_text on edit, and hands off domain notes to Creation Studio", async () => {
    let notes = structuredClone(INITIAL_NOTES);
    const domains = structuredClone(INITIAL_DOMAINS);

    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      const method = (init?.method || "GET").toUpperCase();
      if (url.endsWith("/v1/notes") && method === "GET") {
        return jsonResponse({ ok: true, notes, domains });
      }
      if (url.endsWith("/v1/notes") && method === "POST") {
        const body = JSON.parse(String(init?.body || "{}"));
        const created: NoteItem = {
          id: "note-new-1",
          text: body.text,
          original_text: body.text,
          domain_id: body.domain_id ?? null,
          created_at: "2026-12-03T02:00:00Z",
          updated_at: "2026-12-03T02:00:00Z",
        };
        notes = [created, ...notes];
        return jsonResponse({ ok: true, note: created, soul_candidates_added: 0 });
      }
      if (url.includes("/v1/notes/note-2") && method === "PATCH") {
        const body = JSON.parse(String(init?.body || "{}"));
        notes = notes.map((n) =>
          n.id === "note-2"
            ? { ...n, text: body.text ?? n.text, domain_id: body.domain_id !== undefined ? body.domain_id : n.domain_id }
            : n,
        );
        return jsonResponse({ ok: true, note: notes.find((n) => n.id === "note-2") });
      }
      return jsonResponse({ ok: true });
    });
    vi.stubGlobal("fetch", fetchMock);

    const onStartCreation = vi.fn();
    render(<KdnaNotesView active onStartCreationFromNotes={onStartCreation} />);

    await waitFor(() => expect(screen.getAllByTestId("kdna-note-item")).toHaveLength(4));

    // Capture Canopy: save button becomes ready (Klein-blue .is-ready) only when input is non-empty
    const saveBtn = screen.getByTestId("kdna-notes-save") as HTMLButtonElement;
    expect(saveBtn.disabled).toBe(true);
    expect(saveBtn.className).not.toContain("is-ready");

    fireEvent.change(screen.getByTestId("kdna-notes-input"), { target: { value: "新捕捉的一条核心原则" } });
    expect(saveBtn.disabled).toBe(false);
    expect(saveBtn.className).toContain("is-ready");
    fireEvent.click(saveBtn);
    await waitFor(() => expect(screen.getAllByTestId("kdna-note-item")).toHaveLength(5));

    // Edit note-2 text -> immutable original_text remains viewable via "查看原始记录"
    const note2Card = screen
      .getAllByTestId("kdna-note-item")
      .find((el) => el.getAttribute("data-note-id") === "note-2")!;
    fireEvent.click(note2Card.querySelector('[data-testid="notes-item-edit"]')!);
    fireEvent.change(screen.getByTestId("notes-item-edit-input"), {
      target: { value: "接口设计应默认幂等，特别覆盖重试与并发路径。" },
    });
    fireEvent.click(screen.getByTestId("notes-item-edit-save"));
    await waitFor(() =>
      expect(screen.getByText("接口设计应默认幂等，特别覆盖重试与并发路径。")).toBeTruthy(),
    );

    const updatedNote2 = screen
      .getAllByTestId("kdna-note-item")
      .find((el) => el.getAttribute("data-note-id") === "note-2")!;
    fireEvent.click(updatedNote2.querySelector('[data-testid="notes-view-original"]')!);
    expect(updatedNote2.querySelector('[data-testid="notes-original-text"]')?.textContent).toContain(
      "接口设计优先保证幂等性，尤其是重试链路。",
    );

    // Filter to domain bucket "写作判断" -> 1-click handoff into Creation Studio
    fireEvent.click(screen.getByTestId("notes-bucket-dom-writing"));
    const handoffBtn = await screen.findByTestId("notes-domain-to-studio");
    fireEvent.click(handoffBtn);
    expect(onStartCreation).toHaveBeenCalledTimes(1);
    const seed = onStartCreation.mock.calls[0][0];
    expect(seed.startingPath).toBe("revise_or_derive");
    expect(seed.domainName).toBe("写作判断");
    expect(seed.sourceAssetId).toBe("asset:human-writing-system");
    expect(seed.noteItems).toHaveLength(1);
    expect(seed.noteItems[0].originalText).toBe("写文章开头别铺垫背景，直接给冲突。");
  });

  it("runs AI Organize grouped preview with inline rename/checkboxes, atomic apply, and 8-second reverse undo", async () => {
    const initialNotes = structuredClone(INITIAL_NOTES);
    const initialDomains = structuredClone(INITIAL_DOMAINS);
    let currentNotes = structuredClone(initialNotes);
    let currentDomains = structuredClone(initialDomains);
    const appliedPayloads: Array<{ new_domains: Array<{ name: string }> }> = [];

    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      const method = (init?.method || "GET").toUpperCase();
      if (url.endsWith("/v1/notes") && method === "GET") {
        return jsonResponse({ ok: true, notes: currentNotes, domains: currentDomains });
      }
      if (url.endsWith("/v1/notes/organize/preview") && method === "POST") {
        return jsonResponse({
          ok: true,
          preview_id: "prev-1",
          total_considered: 3,
          existing_assignments: [],
          new_domains: [
            {
              temp_id: "tmp-api",
              name: "API 设计",
              rationale: "两条记录均聚焦服务端接口幂等与错误提示规范，具备领域判断沉淀价值。",
              aligned_asset_id: null,
              aligned_asset_title: null,
              note_ids: ["note-2", "note-3"],
            },
          ],
          keep_unfiled: [
            {
              note_id: "note-4",
              reason: "日常随感，无需建立新领域桶。",
            },
          ],
          used_llm: true,
        });
      }
      if (url.endsWith("/v1/notes/organize/apply") && method === "POST") {
        appliedPayloads.push(JSON.parse(String(init?.body || "{}")));
        const newDom: NoteDomain = {
          id: "dom-api",
          name: "后端接口规范",
          created_at: "2026-12-03T02:40:00Z",
        };
        currentDomains = [...currentDomains, newDom];
        currentNotes = currentNotes.map((n) =>
          n.id === "note-2" || n.id === "note-3" ? { ...n, domain_id: "dom-api" } : n,
        );
        return jsonResponse({
          ok: true,
          receipt: {
            receipt_id: "undo-rec-99",
            id: "undo-rec-99",
            moved_note_count: 2,
            created_domain_count: 1,
            created_domain_ids: ["dom-api"],
          },
          notes: currentNotes,
          domains: currentDomains,
        });
      }
      if (url.endsWith("/v1/notes/organize/undo") && method === "POST") {
        currentNotes = structuredClone(initialNotes);
        currentDomains = structuredClone(initialDomains);
        return jsonResponse({
          ok: true,
          receipt_id: "undo-rec-99",
          restored_note_count: 2,
          removed_domain_ids: ["dom-api"],
          notes: currentNotes,
          domains: currentDomains,
        });
      }
      return jsonResponse({ ok: true });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<KdnaNotesView active />);
    await waitFor(() => expect(screen.getAllByTestId("kdna-note-item")).toHaveLength(4));

    // Trigger AI Organize modal
    fireEvent.click(screen.getByTestId("notes-ai-organize-btn"));
    await screen.findByTestId("notes-organize-preview");

    // Collapsed Kept Unfiled section is collapsed by default
    const unfiledDetails = screen.getByTestId("notes-organize-unfiled-section") as HTMLDetailsElement;
    expect(unfiledDetails.open).toBe(false);

    // Inline rename suggested new domain
    const nameInput = screen.getByTestId("notes-organize-new-name-input") as HTMLInputElement;
    expect(nameInput.value).toBe("API 设计");
    fireEvent.change(nameInput, { target: { value: "后端接口规范" } });

    // Apply atomically
    fireEvent.click(screen.getByTestId("notes-organize-apply-btn"));
    await waitFor(() => expect(screen.queryByTestId("notes-organize-modal")).toBeNull());
    expect(appliedPayloads[0]?.new_domains[0]?.name).toBe("后端接口规范");

    // 8-Second Reverse Undo Banner appears with countdown
    const banner = await screen.findByTestId("notes-organize-undo-banner");
    expect(banner.textContent).toContain("移动 2 条");
    expect(screen.getByTestId("notes-organize-undo-countdown").textContent).toBe("8s");
    expect(screen.getByTestId("notes-bucket-dom-api")).toBeTruthy();

    // Clicking Reverse Undo calls /v1/notes/organize/undo and removes the new domain
    fireEvent.click(screen.getByTestId("notes-organize-undo-btn"));
    await waitFor(() => expect(screen.queryByTestId("notes-organize-undo-banner")).toBeNull());
    expect(screen.queryByTestId("notes-bucket-dom-api")).toBeNull();
  });

  it("auto-dismisses the 8-second reverse undo banner cleanly after 8 seconds", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url.endsWith("/v1/notes") && (!init?.method || init.method === "GET")) {
          return jsonResponse({ ok: true, notes: INITIAL_NOTES, domains: INITIAL_DOMAINS });
        }
        if (url.endsWith("/v1/notes/organize/preview")) {
          return jsonResponse({
            ok: true,
            total_considered: 1,
            existing_assignments: [
              { domain_id: "dom-writing", domain_name: "写作判断", note_ids: ["note-2"], rationale: "匹配" },
            ],
            new_domains: [],
            keep_unfiled: [],
          });
        }
        if (url.endsWith("/v1/notes/organize/apply")) {
          return jsonResponse({
            ok: true,
            receipt: { receipt_id: "rec-timer", id: "rec-timer", moved_note_count: 1, created_domain_count: 0 },
            notes: INITIAL_NOTES,
            domains: INITIAL_DOMAINS,
          });
        }
        return jsonResponse({ ok: true });
      }),
    );

    render(<KdnaNotesView active />);
    await waitFor(() => expect(screen.getAllByTestId("kdna-note-item")).toHaveLength(4));

    fireEvent.click(screen.getByTestId("notes-ai-organize-btn"));
    await screen.findByTestId("notes-organize-preview");
    fireEvent.click(screen.getByTestId("notes-organize-apply-btn"));
    await screen.findByTestId("notes-organize-undo-banner");

    await act(async () => {
      vi.advanceTimersByTime(8100);
    });
    expect(screen.queryByTestId("notes-organize-undo-banner")).toBeNull();
  });
});
