import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import i18n, { initI18n } from "../i18n";
import type { DocxPreviewData, PptxPreviewData } from "../api/officePreview";
import { OfficeDocumentPreview } from "./OfficeDocumentPreview";
import { ArtifactViewer } from "./RightRail";

initI18n();

const SAMPLE_DOCX: DocxPreviewData = {
  ok: true,
  kind: "docx",
  filename: "季度复盘.docx",
  blocks: [
    { type: "heading", level: 1, text: "季度产品复盘" },
    { type: "paragraph", text: "核心预览体验已实现零重依赖加载。" },
    { type: "heading", level: 2, text: "交付清单" },
    { type: "list_item", level: 0, ordered: false, text: "轻量语法高亮" },
    { type: "list_item", level: 0, ordered: false, text: "Office 结构化预览" },
    {
      type: "table",
      rows: [
        ["模块", "依赖", "状态"],
        ["DOCX 预览", "标准库", "已完成"],
        ["PPTX 预览", "标准库", "已完成"],
      ],
    },
  ],
  stats: { paragraphs: 5, tables: 1, characters: 88 },
  truncated: false,
};

const SAMPLE_PPTX: PptxPreviewData = {
  ok: true,
  kind: "pptx",
  filename: "路线图汇报.pptx",
  slide_count: 3,
  truncated: false,
  slides: [
    {
      index: 1,
      title: "开场概览",
      body_lines: ["交付物即开即阅", "严守工作区安全边界"],
      tables: [],
      notes: "第一页演讲者备注：先介绍整体设计原则。",
    },
    {
      index: 2,
      title: "关键指标",
      body_lines: ["零外部重型依赖"],
      tables: [[["指标", "数值"], ["压缩包上限", "25 MB"]]],
      notes: "第二页备注：强调 Zip Bomb 与 XXE 拦截。",
    },
    {
      index: 3,
      title: "下一步计划",
      body_lines: ["接入主路由并验收"],
      tables: [],
      notes: "",
    },
  ],
};

beforeEach(async () => {
  await i18n.changeLanguage("zh");
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("OfficeDocumentPreview", () => {
  it("renders DOCX headings, paragraphs, lists, tables, stats, and open-original action", async () => {
    const fetcher = vi.fn().mockResolvedValue(SAMPLE_DOCX);
    const onOpenOriginal = vi.fn();

    render(
      <OfficeDocumentPreview
        sessionId="sess-1"
        path="reports/季度复盘.docx"
        name="季度复盘.docx"
        canOpenOriginal
        onOpenOriginal={onOpenOriginal}
        fetcher={fetcher}
      />,
    );

    await screen.findByTestId("office-docx-preview");
    expect(fetcher).toHaveBeenCalledWith(
      expect.objectContaining({ sessionId: "sess-1", path: "reports/季度复盘.docx" }),
    );
    expect(screen.getByRole("heading", { level: 1, name: "季度产品复盘" })).toBeTruthy();
    expect(screen.getByRole("heading", { level: 2, name: "交付清单" })).toBeTruthy();
    expect(screen.getByText("核心预览体验已实现零重依赖加载。")).toBeTruthy();
    expect(screen.getByText("轻量语法高亮")).toBeTruthy();
    expect(screen.getByText("DOCX 预览")).toBeTruthy();
    expect(screen.getByTestId("office-docx-stats").textContent).toContain("5 段");
    expect(screen.getByTestId("office-docx-stats").textContent).toContain("1 张表");

    fireEvent.click(screen.getByTestId("office-open-original"));
    expect(onOpenOriginal).toHaveBeenCalledTimes(1);
  });

  it("renders PPTX slide navigation via buttons, pills, and arrow keys plus collapsible speaker notes", async () => {
    const fetcher = vi.fn().mockResolvedValue(SAMPLE_PPTX);

    render(
      <OfficeDocumentPreview
        sessionId="sess-1"
        path="decks/路线图汇报.pptx"
        name="路线图汇报.pptx"
        fetcher={fetcher}
      />,
    );

    const deck = await screen.findByTestId("office-pptx-preview");
    expect(screen.getByTestId("office-pptx-counter").textContent).toContain("1 / 3");
    expect(screen.getByTestId("office-pptx-title").textContent).toBe("开场概览");
    expect(screen.getByText("交付物即开即阅")).toBeTruthy();

    // Speaker notes collapsed by default, toggle expands and collapses cleanly.
    expect(screen.queryByTestId("office-pptx-notes-body")).toBeNull();
    fireEvent.click(screen.getByTestId("office-pptx-notes-toggle"));
    expect(screen.getByTestId("office-pptx-notes-body").textContent).toContain("第一页演讲者备注");
    fireEvent.click(screen.getByTestId("office-pptx-notes-toggle"));
    expect(screen.queryByTestId("office-pptx-notes-body")).toBeNull();

    // Keyboard ArrowRight switches to slide 2 with its table.
    fireEvent.keyDown(deck, { key: "ArrowRight" });
    expect(screen.getByTestId("office-pptx-counter").textContent).toContain("2 / 3");
    expect(screen.getByTestId("office-pptx-title").textContent).toBe("关键指标");
    expect(screen.getByText("25 MB")).toBeTruthy();

    // Direct pill click jumps to slide 3 (no speaker notes).
    fireEvent.click(screen.getByTestId("office-pptx-pill-3"));
    expect(screen.getByTestId("office-pptx-counter").textContent).toContain("3 / 3");
    expect(screen.getByTestId("office-pptx-title").textContent).toBe("下一步计划");
    expect(screen.queryByTestId("office-pptx-notes")).toBeNull();

    // Keyboard ArrowLeft moves back to slide 2.
    fireEvent.keyDown(deck, { key: "ArrowLeft" });
    expect(screen.getByTestId("office-pptx-counter").textContent).toContain("2 / 3");
  });

  it("falls back gracefully on corrupt/blocked backend errors and supports retry + open original", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce({
        ok: false,
        code: "corrupt_office_file",
        error: "Unable to open Office archive",
        status: 422,
      })
      .mockResolvedValueOnce(SAMPLE_DOCX);
    const onOpenOriginal = vi.fn();

    render(
      <OfficeDocumentPreview
        sessionId="sess-1"
        path="broken.docx"
        name="broken.docx"
        canOpenOriginal
        onOpenOriginal={onOpenOriginal}
        fetcher={fetcher}
      />,
    );

    await screen.findByTestId("office-fallback-prompt");
    expect(screen.getByTestId("office-error-detail").textContent).toContain("损坏");

    fireEvent.click(screen.getByTestId("office-fallback-open"));
    expect(onOpenOriginal).toHaveBeenCalledTimes(1);

    // Retry re-fetches and renders when recovered.
    fireEvent.click(screen.getByTestId("office-fallback-retry"));
    await waitFor(() => expect(screen.getByTestId("office-docx-preview")).toBeTruthy());
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it("does not fetch for legacy .doc/.ppt binaries and immediately shows fallback", () => {
    const fetcher = vi.fn();
    render(
      <OfficeDocumentPreview
        sessionId="sess-1"
        path="legacy.doc"
        name="legacy.doc"
        fetcher={fetcher}
      />,
    );

    expect(screen.getByTestId("office-fallback-prompt")).toBeTruthy();
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("wires OfficeDocumentPreview inside ArtifactViewer and hides native open for protected sessions", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => SAMPLE_DOCX,
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ArtifactViewer
        sessionId="protected-sess"
        artifact={{ name: "季度复盘.docx", path: "reports/季度复盘.docx", kind: "office", size: 1024, modified_at: 0 }}
        content={{ ok: true, path: "reports/季度复盘.docx", kind: "office" }}
        protectedSession
        onBack={() => {}}
        onReload={async () => {}}
      />,
    );

    await screen.findByTestId("office-docx-preview");
    expect(screen.getByRole("heading", { level: 1, name: "季度产品复盘" })).toBeTruthy();
    expect(screen.queryByTestId("office-open-original")).toBeNull();
    vi.unstubAllGlobals();
  });
});
