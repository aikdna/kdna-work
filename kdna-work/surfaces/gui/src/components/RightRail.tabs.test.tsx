// RightRail as a WORK SURFACE (owner decisions 2026-09-16 D6 rev, 2026-09-21 17n).
//
// Contract under test (opening behaviour revised by step 5 / D14, 2026-09-16; reshaped by
// 阶段 17m and again by 17n, 2026-09-21):
//   · the panel OPENS WITH CONTENT — a FACE (17n: 产物 by default, 文件 for the personas with no
//     deliverables list) — so it is never a blank room asking the user to build the furniture;
//   · the panel carries NO state (17n): 待审 / 运行中 / 产物 and the 进度 line left this panel for
//     the top-right HUD, and the section stack they used to head is gone with them. What is left is
//     the tab strip, the active face, and — with nothing open — a set of visible doors;
//   · closing every face lands on those doors (not on a blank panel, and not back on a face the
//     person just closed);
//   · the strip carries ☰ (the open views, switch or close) beside `+`, and the width switch /
//     close pair at its right end, each with an aria-label AND a title;
//   · `+` lists every view the panel can open; opening an already-open view switches to it;
//   · a closed view disappears and the panel falls back to a neighbour (never a blank panel);
//   · switching tabs makes NO backend call and keeps the other tab mounted;
//   · 产物 carries real content (the artifacts list) with 打开 / 在访达显示 per row, and its count
//     is worn by the tab AND by the door in the empty state — one number (D13), one source;
//   · an artifact row states where the file IS and offers 接着做 (prefill) + 在文件中查看
//     (the same path in the file tree, not a name match);
//   · 文件 reads the SPACE tree, one directory per expansion, and opens a file in the viewer;
//   · 终端 says it is not wired instead of faking a console, while 浏览器 (step 17, D31) renders
//     the state of the browser this product really runs — not a placeholder, and not a fake page.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useState } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { RightRail } from "./RightRail";
import i18n, { initI18n } from "../i18n";
import * as api from "../api";
import * as native from "../tauri";
import type { PlanSnapshot } from "../planHistory";

initI18n();

vi.mock("./SpaceSection", () => ({
  SpaceSection: () => <div data-testid="space-section-stub">space scope</div>,
}));
vi.mock("./KdnaRailSection", () => ({ KdnaRailSection: () => <div data-testid="kdna-view-stub" /> }));
vi.mock("./AccessSection", () => ({ AccessSection: () => <div data-testid="access-view-stub" /> }));
vi.mock("./PdfPreview", () => ({ PdfPreview: () => <div>PDF pages</div> }));
vi.mock("../api", async () => ({
  ...(await vi.importActual<Record<string, unknown>>("../api")),
  getArtifacts: vi.fn(),
  readArtifact: vi.fn(),
  revealArtifact: vi.fn(),
  getBrowserState: vi.fn(),
}));

const artifact = (name: string, kind = "text"): api.ArtifactInfo => ({
  name,
  path: name,
  kind,
  size: 10,
  modified_at: 0,
});

beforeEach(async () => {
  await i18n.changeLanguage("zh");
  localStorage.clear(); // the open-tab set is remembered per device — start every case clean
  vi.mocked(api.getArtifacts).mockResolvedValue([artifact("报告.md", "markdown")]);
  vi.mocked(api.readArtifact).mockImplementation(async (_s, path) =>
    path === ""
      ? { ok: true, path: "", kind: "folder", entries: [
          { name: "src", dir: true, size: 0 },
          { name: "报告.md", dir: false, size: 10 },
        ] }
      : path === "src"
        ? { ok: true, path: "src", kind: "folder", entries: [{ name: "main.py", dir: false, size: 4 }] }
        : { ok: true, path, kind: "markdown", content: `正文：${path}` },
  );
  vi.mocked(api.revealArtifact).mockResolvedValue({ ok: true });
  // 浏览器 reads the LIVE state (`/v1/browser/state`) on mount and then polls it. Pinned here so
  // the case asserts the rendering, not whatever this machine's browser happens to be doing.
  vi.mocked(api.getBrowserState).mockResolvedValue({
    open: true,
    url: "https://example.com/pricing",
    title: "Example — Pricing",
    status: "open",
    last_action: "browser_open_url",
    last_result: "ok",
    last_error: "",
    screenshot_data_url: "",
    updated_at: null,
    controls: [],
  });
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const resizePointer = (type: string, clientX = 600, pointerId = 7) => {
  const event = new MouseEvent(type, { bubbles: true, button: 0, clientX });
  Object.defineProperty(event, "pointerId", { value: pointerId });
  return event;
};

const props = {
  active: true,
  sessionId: "S",
  refreshKey: 0,
  toolNames: [],
  running: false,
  kdnaLoad: { state: "ready" as const, record: null },
  // The panel's own top strip (D14): the app hands these in; without them the two buttons are
  // simply not drawn (asserted below).
  onToggleMaximized: () => {},
  onResizeWidth: () => {},
  onClosePanel: () => {},
};

describe("side panel as a work surface", () => {
  it("opens on a FACE (产物) with no state of its own, and a strip of ☰, +, maximize and close", async () => {
    render(<RightRail {...props} />);
    await screen.findByTestId("rail-tabbar");
    // 17n: the panel opens on the 产物 face. Not a blank room (D14) — and not a section stack
    // either: 成果's list is rendered by the same view the tab renders, and it is already there.
    expect(screen.getByTestId("rail-tab-artifacts").getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByTestId("rail-view-artifacts")).toBeTruthy();
    expect(screen.queryByTestId("rail-no-tabs")).toBeNull();
    await screen.findByText("报告.md");
    expect(screen.queryByText(/来自当前会话的工作目录/)).toBeNull();
    expect(screen.queryByText("本任务")).toBeNull();
    expect(screen.queryByTestId("artifacts-refresh")).toBeNull();
    // …and NOTHING in the panel states the work's status: no docked head, no status rows, no
    // overview section. Those facts live in the HUD (see HudPanel.test.tsx's 17n section, which
    // pins the same absence from the other side).
    const aside = document.querySelector(".right-rail")!;
    expect(aside.querySelectorAll('[data-testid^="rail-dock"]').length).toBe(0);
    expect(screen.queryByTestId("rail-home-overview")).toBeNull();
    expect(screen.queryByTestId("rail-home")).toBeNull();
    expect(screen.queryByTestId("rail-doors")).toBeNull();

    // Every strip control is nameable: an icon nobody can name is a decoration (owner ask).
    for (const id of ["rail-view-list", "rail-add-view", "rail-maximize-toggle", "rail-close-panel"]) {
      const button = screen.getByTestId(id);
      expect(button.getAttribute("aria-label"), `${id} needs an aria-label`).toBeTruthy();
      expect(button.getAttribute("title"), `${id} needs a title`).toBeTruthy();
    }
    // ☰ lists the OPEN views; the default face is one of them.
    fireEvent.click(screen.getByTestId("rail-view-list"));
    expect(screen.getByTestId("rail-list-artifacts")).toBeTruthy();
    expect(within(screen.getByTestId("rail-view-list-menu")).getByTestId("artifacts-refresh")).toBeTruthy();
    fireEvent.click(screen.getByTestId("rail-view-list"));

    fireEvent.click(screen.getByTestId("rail-add-view"));
    const menu = screen.getByTestId("rail-add-menu");
    for (const view of ["artifacts", "files", "kdna", "plan", "terminal", "browser", "review"]) {
      expect(within(menu).getByTestId(`rail-add-${view}`)).toBeTruthy();
    }
    // The face that is already open is marked, so `+` cannot open a duplicate of it.
    expect(within(menu).getByTestId("rail-add-artifacts").textContent).toContain("已打开");
  });

  // 17n: the panel with nothing open is a set of tools, not a blank room. The 17m adversarial
  // audit's finding was "0 visible entrances" on the first screen — the fix the owner picked for
  // THIS half of it is that the rail's own empty state is a visible, clickable door per face.
  it("with nothing open it offers a visible door per face, and a door opens that face", async () => {
    // "Stored, and the answer is nothing" is the state a person reaches by closing the last face —
    // and it is the only state that shows the doors (a fresh device opens on the default face).
    localStorage.setItem("openwork-rail-tabs:S", JSON.stringify({ tabs: [], active: null }));
    render(<RightRail {...props} />);
    await screen.findByTestId("rail-tabbar");
    expect(screen.getByTestId("rail-doors")).toBeTruthy();
    expect(screen.queryByTestId("rail-view-artifacts")).toBeNull();
    // Every face the panel can open has a door, named with the SAME word the `+` menu uses for it
    // (one vocabulary: a door says what the surface it opens says).
    fireEvent.click(screen.getByTestId("rail-add-view"));
    for (const id of ["artifacts", "files", "kdna", "plan", "terminal", "browser", "review"]) {
      const door = screen.getByTestId(`rail-door-${id}`);
      const entry = screen.getByTestId(`rail-add-${id}`);
      expect(door.textContent?.replace(/\d+$/, "")).toBe(entry.textContent?.replace(/已打开$/, ""));
    }
    fireEvent.click(screen.getByTestId("rail-add-view"));
    // The doors are real buttons (a door that is not clickable is a sign, and a sign is what D14
    // deleted): click one and the face it names is the face that renders.
    fireEvent.click(screen.getByTestId("rail-door-files"));
    expect(await screen.findByTestId("rail-view-files")).toBeTruthy();
    expect(screen.getByTestId("rail-tab-files").getAttribute("aria-pressed")).toBe("true");
    expect(screen.queryByTestId("rail-doors")).toBeNull();
  });

  it("a persona with no deliverables list opens on 文件, not on a face that would say 不可用", async () => {
    render(<RightRail {...props} showArtifacts={false} />);
    await screen.findByTestId("rail-tabbar");
    expect(screen.getByTestId("rail-tab-files").getAttribute("aria-pressed")).toBe("true");
    expect(screen.queryByTestId("rail-tab-artifacts")).toBeNull();
    // …and its door set does not offer 产物 either (the same rule the tab follows).
    localStorage.setItem("openwork-rail-tabs:S", JSON.stringify({ tabs: [], active: null }));
    cleanup();
    render(<RightRail {...props} showArtifacts={false} />);
    await screen.findByTestId("rail-doors");
    expect(screen.queryByTestId("rail-door-artifacts")).toBeNull();
    expect(screen.getByTestId("rail-door-files")).toBeTruthy();
  });

  // 17n found this the hard way: with several faces open in a narrow panel the tab strip scrolls,
  // and the ACTIVE tab could sit scrolled out of sight (the journey gate measured its right edge
  // past the window). An active tab nobody can see is a defect, so the strip brings it into view.
  it("keeps the ACTIVE tab in view without scrolling any vertical ancestor", async () => {
    const descriptor = Object.getOwnPropertyDescriptor(Element.prototype, "scrollIntoView");
    const scrollAncestors = vi.fn();
    Object.defineProperty(Element.prototype, "scrollIntoView", { configurable: true, value: scrollAncestors });
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
      if (this.classList.contains("rail-tabs")) return { left: 100, right: 220, width: 120 } as DOMRect;
      const strip = this.closest<HTMLElement>(".rail-tabs");
      if (strip && (this.classList.contains("rail-tab-btn") || this.classList.contains("rail-tab"))) {
        const button = this.classList.contains("rail-tab") ? this.querySelector(".rail-tab-btn") : this;
        const index = [...strip.querySelectorAll(".rail-tab-btn")].indexOf(button!);
        const left = 100 + index * 120 - strip.scrollLeft;
        const width = this.classList.contains("rail-tab") ? 112 : 90;
        return { left, right: left + width, width } as DOMRect;
      }
      return { left: 0, right: 0, width: 0 } as DOMRect;
    });
    try {
      render(<RightRail {...props} />);
      const first = await screen.findByTestId("rail-tab-artifacts");
      const rail = first.closest("aside")!, strip = first.closest<HTMLElement>(".rail-tabs")!;
      rail.scrollTop = 137;
      for (const view of ["files", "review"]) {
        fireEvent.click(screen.getByTestId("rail-add-view"));
        fireEvent.click(screen.getByTestId(`rail-add-${view}`));
        const tab = screen.getByTestId(`rail-tab-${view}`).getBoundingClientRect();
        expect(tab.left).toBeGreaterThanOrEqual(100);
        expect(tab.right).toBeLessThanOrEqual(220);
        const fullTab = screen.getByTestId(`rail-tab-${view}`).closest(".rail-tab")!.getBoundingClientRect();
        expect(fullTab.left).toBeGreaterThanOrEqual(100);
        expect(fullTab.right).toBeLessThanOrEqual(220);
      }
      expect(strip.scrollLeft).toBeGreaterThan(0);
      expect(rail.scrollTop).toBe(137);
      expect(scrollAncestors).not.toHaveBeenCalled();
    } finally {
      if (descriptor) Object.defineProperty(Element.prototype, "scrollIntoView", descriptor);
      else delete (Element.prototype as Partial<Element>).scrollIntoView;
    }
  });

  // Step 12 (D23, 2026-09-17): the two-stop width switch is RETIRED (owner: "宽度是用户自由
  // 决策"). The strip's one button is the maximize, and the width itself is dragged at the panel's
  // left edge. Both halves are asserted here: the button's semantics and the handle's.
  it("the strip's width button is a MAXIMIZE that reports its state (D23)", async () => {
    const onToggleMaximized = vi.fn();
    const view = render(<RightRail {...props} onToggleMaximized={onToggleMaximized} />);
    const button = await screen.findByTestId("rail-maximize-toggle");
    expect(button.getAttribute("aria-pressed")).toBe("false");
    expect(button.getAttribute("aria-label")).toContain("最大化");
    // An icon nobody can name is a decoration: the label says what the CLICK does, in Chinese.
    expect(button.getAttribute("title")).toContain("最大化");
    fireEvent.click(button);
    expect(onToggleMaximized).toHaveBeenCalledTimes(1);
    // Maximized: the same control flips to "put it back" (the width itself stays the app's).
    view.rerender(
      <RightRail {...props} onToggleMaximized={onToggleMaximized} railMaximized />,
    );
    const restored = screen.getByTestId("rail-maximize-toggle");
    expect(restored.getAttribute("aria-pressed")).toBe("true");
    expect(restored.getAttribute("aria-label")).toContain("还原");
    // …and while it IS maximized there is nothing to drag, so the handle is not drawn.
    expect(screen.queryByTestId("rail-resize-handle")).toBeNull();
  });

  it("the panel's left edge is a drag handle that reports width and resizes (D23)", async () => {
    const onResizeWidth = vi.fn();
    render(<RightRail {...props} onResizeWidth={onResizeWidth} railWidth={332} />);
    const handle = await screen.findByTestId("rail-resize-handle");
    // A separator with the full ARIA value set: a pointer-only resize would be unreachable by
    // keyboard, and a separator without values is not one.
    expect(handle.getAttribute("role")).toBe("separator");
    expect(handle.getAttribute("aria-orientation")).toBe("vertical");
    expect(handle.getAttribute("aria-valuenow")).toBe("332");
    expect(handle.getAttribute("aria-label")).toBeTruthy();
    // Arrow keys move the divider: LEFT grows the panel (it is pinned to the window's right edge).
    fireEvent.keyDown(handle, { key: "ArrowLeft" });
    expect(onResizeWidth).toHaveBeenLastCalledWith(348);
    fireEvent.keyDown(handle, { key: "ArrowRight" });
    expect(onResizeWidth).toHaveBeenLastCalledWith(316);
    fireEvent.keyDown(handle, { key: "ArrowRight", shiftKey: true });
    expect(onResizeWidth).toHaveBeenLastCalledWith(284);
    // Home / End preserve boundary intent so the host can resolve its live bounds.
    fireEvent.keyDown(handle, { key: "Home" });
    expect(onResizeWidth).toHaveBeenLastCalledWith(280, "min");
    fireEvent.keyDown(handle, { key: "End" });
    const lastCall = onResizeWidth.mock.calls[onResizeWidth.mock.calls.length - 1];
    expect(lastCall[0]).toBeGreaterThan(280);
    expect(lastCall[1]).toBe("max");
  });

  it("keeps preview resizing, maximize, close and back in the shared panel", async () => {
    const onResizeWidth = vi.fn(), onToggleMaximized = vi.fn(), onClosePanel = vi.fn();
    const view = render(<RightRail {...props} railWidth={520} railMaxWidth={710} onResizeWidth={onResizeWidth}
      onToggleMaximized={onToggleMaximized} onClosePanel={onClosePanel}/>);
    fireEvent.click(await screen.findByTestId("artifact-row"));
    await screen.findByText("正文：报告.md");
    const handle = screen.getByTestId("rail-resize-handle");
    expect(handle.getAttribute("aria-valuenow")).toBe("520");
    expect(handle.getAttribute("aria-valuemax")).toBe("710");
    fireEvent.keyDown(handle, {key:"ArrowLeft"});
    expect(onResizeWidth).toHaveBeenLastCalledWith(536);
    fireEvent.click(screen.getByTestId("rail-maximize-toggle"));
    expect(onToggleMaximized).toHaveBeenCalledOnce();
    view.rerender(<RightRail {...props} railWidth={520} railMaximized onResizeWidth={onResizeWidth}
      onToggleMaximized={onToggleMaximized} onClosePanel={onClosePanel}/>);
    expect(screen.queryByTestId("rail-resize-handle")).toBeNull();
    expect(screen.getByTestId("rail-maximize-toggle").getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(screen.getByTestId("rail-close-panel"));
    expect(onClosePanel).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole("button", {name:"返回工作文件"}));
    expect(await screen.findByTestId("rail-tabbar")).toBeTruthy();
  });

  it("reports only the visible preview while keeping its file for reopening", async () => {
    const onPreviewChange = vi.fn();
    const view = render(<RightRail {...props} onPreviewChange={onPreviewChange}/>);
    fireEvent.click(await screen.findByTestId("artifact-row"));
    await screen.findByText("正文：报告.md");
    expect(onPreviewChange).toHaveBeenLastCalledWith(true);
    view.rerender(<RightRail {...props} active={false} onPreviewChange={onPreviewChange}/>);
    expect(onPreviewChange).toHaveBeenLastCalledWith(false);
    expect(screen.getByText("正文：报告.md").closest("aside")).toHaveProperty("hidden",true);
    view.rerender(<RightRail {...props} onPreviewChange={onPreviewChange}/>);
    expect(await screen.findByText("正文：报告.md")).toBeTruthy();
    expect(onPreviewChange).toHaveBeenLastCalledWith(true);
  });

  it("does not replay preview auto-collapse when the parent changes its callback after a manual navigation toggle", async () => {
    const original = vi.fn(), afterManualNavigation = vi.fn();
    const view = render(<RightRail {...props} onPreviewChange={original}/>);
    fireEvent.click(await screen.findByTestId("artifact-row"));
    await screen.findByText("正文：报告.md");
    expect(original).toHaveBeenLastCalledWith(true);
    view.rerender(<RightRail {...props} onPreviewChange={afterManualNavigation}/>);
    expect(afterManualNavigation).not.toHaveBeenCalled();
    view.rerender(<RightRail {...props} active={false} onPreviewChange={afterManualNavigation}/>);
    expect(afterManualNavigation).toHaveBeenLastCalledWith(false);
    view.rerender(<RightRail {...props} onPreviewChange={afterManualNavigation}/>);
    expect(afterManualNavigation.mock.calls.map(call => call[0])).toEqual([false, true]);
  });

  it("draws no width/close button when the host supplies neither (nothing is faked)", async () => {
    render(
      <RightRail
        {...props}
        onToggleMaximized={undefined}
        onClosePanel={undefined}
      />,
    );
    await screen.findByTestId("rail-tabbar");
    expect(screen.queryByTestId("rail-maximize-toggle")).toBeNull();
    expect(screen.queryByTestId("rail-close-panel")).toBeNull();
  });

  // The files remain reachable; their count is not repeated in the tab label.
  it("shows every returned file without adding a count to its tab", async () => {
    vi.mocked(api.getArtifacts).mockResolvedValue([
      artifact("报告.md", "markdown"),
      artifact("数据.csv", "csv"),
      artifact("图.png", "image"),
    ]);
    render(<RightRail {...props} />);
    await screen.findByText("报告.md");
    expect(screen.getAllByTestId("artifact-row")).toHaveLength(3);
    expect(screen.queryByTestId("rail-tab-artifacts-count")).toBeNull();
    expect(screen.getByTestId("rail-tab-artifacts").textContent).toBe("任务文件");
  });

  it("an empty 成果 tab carries no count (no misleading 成果 0)", async () => {
    vi.mocked(api.getArtifacts).mockResolvedValue([]);
    render(<RightRail {...props} />);
    const tab = await screen.findByTestId("rail-tab-artifacts");
    expect(tab.textContent).toBe("任务文件");
    expect(screen.queryByTestId("rail-tab-artifacts-count")).toBeNull();
    // …and the door in the empty state follows the same rule.
    localStorage.setItem("openwork-rail-tabs:S", JSON.stringify({ tabs: [], active: null }));
    cleanup();
    render(<RightRail {...props} />);
    await screen.findByTestId("rail-door-artifacts");
    expect(screen.queryByTestId("rail-door-artifacts-count")).toBeNull();
  });

  it("adds a second tab, keeps both mounted, and switches without a new backend call", async () => {
    render(<RightRail {...props} />);
    await screen.findByText("报告.md");
    const callsAfterFirstPaint = vi.mocked(api.getArtifacts).mock.calls.length;

    fireEvent.click(screen.getByTestId("rail-add-view"));
    fireEvent.click(screen.getByTestId("rail-add-files"));
    await screen.findByTestId("file-tree");
    expect(screen.getByTestId("space-section-stub")).toBeTruthy();
    await screen.findByText("src");

    // Back to 成果: the list is still there (mounted, not refetched) and no extra list call ran.
    fireEvent.click(screen.getByTestId("rail-tab-artifacts"));
    expect(screen.getByTestId("rail-view-artifacts").hasAttribute("hidden")).toBe(false);
    expect(screen.getByTestId("rail-view-files").hasAttribute("hidden")).toBe(true);
    expect(within(screen.getByTestId("rail-view-artifacts")).getByText("报告.md")).toBeTruthy();
    expect(vi.mocked(api.getArtifacts).mock.calls.length).toBe(callsAfterFirstPaint);
  });

  it("closing a tab falls back to a neighbour and closing everything offers +", async () => {
    render(<RightRail {...props} />);
    await screen.findByTestId("rail-tabbar");
    fireEvent.click(screen.getByTestId("rail-add-view"));
    fireEvent.click(screen.getByTestId("rail-add-plan"));
    fireEvent.click(screen.getByTestId("rail-tab-close-plan"));
    expect(screen.queryByTestId("rail-tab-plan")).toBeNull();
    expect(screen.getByTestId("rail-tab-artifacts").getAttribute("aria-pressed")).toBe("true");

    fireEvent.click(screen.getByTestId("rail-tab-close-artifacts"));
    // Closing the last face lands on the doors — the faces are one click away, and the panel does
    // NOT re-open the face the person just closed (17n: that would be the panel arguing with them).
    expect(screen.queryByTestId("rail-no-tabs")).toBeNull();
    expect(screen.getByTestId("rail-doors")).toBeTruthy();
    expect(screen.queryByTestId("rail-view-artifacts")).toBeNull();
    fireEvent.click(screen.getByTestId("rail-add-view"));
    expect(screen.getByTestId("rail-add-menu")).toBeTruthy();
  });

  it("成果 rows carry preview, 打开 and 在访达显示", async () => {
    render(<RightRail {...props} />);
    const row = await screen.findByTestId("artifact-row");
    fireEvent.click(row);
    await screen.findByText("正文：报告.md");
    fireEvent.click(screen.getByRole("button", { name: "返回工作文件" }));

    fireEvent.click(screen.getByTestId("artifact-menu-报告.md"));
    fireEvent.click(screen.getByTestId("artifact-open-报告.md"));
    await waitFor(() => expect(api.revealArtifact).toHaveBeenCalledWith("S", "报告.md", "open"));
    fireEvent.click(screen.getByTestId("artifact-menu-报告.md"));
    fireEvent.click(screen.getByTestId("artifact-reveal-报告.md"));
    await waitFor(() => expect(api.revealArtifact).toHaveBeenCalledWith("S", "报告.md", "reveal"));
  });

  // Step 5 (D16): the row states WHERE the file is (relative to the space), offers 接着做
  // (the deliverable as the next job's input, through the ONE prefill channel), and 在文件中查看
  // resolves by PATH — a same-named file in another folder must not be the thing that lights up.
  it("a product row states its place in the space, and 在文件中查看 lands on THAT path", async () => {
    vi.mocked(api.getArtifacts).mockResolvedValue([
      { name: "报告.md", path: "drafts/报告.md", kind: "markdown", size: 10, modified_at: 0 },
      { name: "报告.md", path: "archive/报告.md", kind: "markdown", size: 10, modified_at: 0 },
    ]);
    vi.mocked(api.readArtifact).mockImplementation(async (_s, path) =>
      path === "drafts" || path === "archive"
        ? { ok: true, path, kind: "folder", entries: [{ name: "报告.md", dir: false, size: 10 }] }
        : { ok: true, path: "", kind: "folder", entries: [
            { name: "drafts", dir: true, size: 0 },
            { name: "archive", dir: true, size: 0 },
          ] },
    );
    const onPrefill = vi.fn();
    render(<RightRail {...props} onPrefill={onPrefill} />);

    // The row says which folder inside the space it lives in.
    expect((await screen.findByTestId("artifact-dir-drafts/报告.md")).textContent).toBe("drafts");
    // 接着做 sends the product forward as the next job's input — the prompt names file + path.
    fireEvent.click(screen.getByTestId("artifact-menu-archive/报告.md"));
    fireEvent.click(screen.getByTestId("artifact-continue-archive/报告.md"));
    expect(onPrefill).toHaveBeenCalledTimes(1);
    expect(onPrefill.mock.calls[0][0]).toContain("archive/报告.md");

    // 在文件中查看 opens 文件, expands the ancestor, and marks the row with the SAME path.
    fireEvent.click(screen.getByTestId("artifact-menu-archive/报告.md"));
    fireEvent.click(screen.getByTestId("artifact-in-files-archive/报告.md"));
    const tree = await screen.findByTestId("file-tree");
    await waitFor(() => expect(tree.querySelector('[data-revealed="true"]')).toBeTruthy());
    expect(tree.querySelector('[data-revealed="true"]')?.getAttribute("data-tree-path")).toBe(
      "archive/报告.md",
    );
    expect(
      [...tree.querySelectorAll("[data-tree-path]")].filter((el) => el.getAttribute("data-revealed") === "true"),
    ).toHaveLength(1);
  });

  it("disambiguates matching filenames across pages and opens the chosen path", async () => {
    vi.mocked(api.getArtifacts).mockResolvedValue([
      { ...artifact("报告.md", "markdown"), path: "drafts/报告.md" },
      ...Array.from({ length: 15 }, (_, index) => ({
        ...artifact(`note-${index}.md`, "markdown"), path: `notes/note-${index}.md`,
      })),
      { ...artifact("报告.md", "markdown"), path: "archive/报告.md" },
    ]);
    render(<RightRail {...props} />);
    // Only one report is on this page, but its name collides with a later page.
    expect((await screen.findByTestId("artifact-dir-drafts/报告.md")).textContent).toBe("drafts");
    expect(screen.queryByTestId("artifact-dir-notes/note-0.md")).toBeNull();
    expect(screen.queryByTestId("artifact-dir-archive/报告.md")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: i18n.t("rail.nextFiles") }));
    const archive = screen.getByTestId("artifact-dir-archive/报告.md");
    expect(archive.textContent).toBe("archive");
    fireEvent.click(archive.closest("button")!);
    await screen.findByText("正文：archive/报告.md");
    expect(api.readArtifact).toHaveBeenCalledWith("S", "archive/报告.md");
    expect(api.readArtifact).not.toHaveBeenCalledWith("S", "drafts/报告.md");
  });

  it("file details state Office preview limits and point at a same-named PDF", async () => {
    vi.mocked(api.getArtifacts).mockResolvedValue([
      artifact("汇报.pptx", "office"),
      artifact("汇报.pdf", "pdf"),
      artifact("草稿.docx", "office"),
    ]);
    render(<RightRail {...props} />);
    await screen.findByText("汇报.pptx");
    expect(screen.queryByTestId("artifact-ppt-汇报.pptx")).toBeNull();
    fireEvent.click(screen.getByTestId("artifact-menu-汇报.pptx"));
    expect(screen.getByTestId("artifact-ppt-汇报.pptx").textContent).toContain("同名 PDF");
    fireEvent.keyDown(screen.getByTestId("artifact-menu-panel-汇报.pptx"), { key: "Escape" });
    fireEvent.click(screen.getByTestId("artifact-menu-草稿.docx"));
    expect(screen.getByTestId("artifact-ppt-草稿.docx").textContent).toContain("逐页预览不可用");
  });

  it("文件 reads the space tree lazily and opens a file in the viewer", async () => {
    render(<RightRail {...props} />);
    fireEvent.click(screen.getByTestId("rail-add-view"));
    fireEvent.click(screen.getByTestId("rail-add-files"));
    const tree = await screen.findByTestId("file-tree");
    // The root listing only: the subfolder is NOT read until it is expanded.
    expect(within(tree).getByText("src")).toBeTruthy();
    expect(vi.mocked(api.readArtifact).mock.calls.map((c) => c[1])).toEqual([""]);

    fireEvent.click(within(tree).getAllByTestId("tree-row")[0]);
    await within(tree).findByText("main.py");
    expect(vi.mocked(api.readArtifact).mock.calls.map((c) => c[1])).toEqual(["", "src"]);

    // The file row opens the SAME viewer the 成果 tab uses.
    fireEvent.click(within(tree).getByText("报告.md").closest("button")!);
    await screen.findByText("正文：报告.md");
  });

  it("浏览器 shows the browser's real state (step 17, D31)", async () => {
    render(<RightRail {...props} />);
    fireEvent.click(screen.getByTestId("rail-add-view"));
    fireEvent.click(screen.getByTestId("rail-add-browser"));
    // 浏览器 left the placeholder list in step 17 — it reads `/v1/browser/state` (the state the
    // agent's own `browser_open_url` publishes) instead of saying 待接入.
    expect(screen.queryByTestId("rail-view-placeholder-browser")).toBeNull();
    expect(screen.getByTestId("browser-view")).toBeTruthy();
    expect((await screen.findByTestId("browser-url")).textContent).toContain("example.com/pricing");
    expect(screen.getByTestId("browser-status").textContent).toContain("浏览中");
  });

  it("a deep link opens its own tab, even on the panel's first mount", async () => {
    render(<RightRail {...props} focusTab={{ tab: "review", key: 3 }} />);
    expect(await screen.findByTestId("access-view-stub")).toBeTruthy();
    expect(screen.getByTestId("rail-tab-review").getAttribute("aria-pressed")).toBe("true");
  });
});

// **F-10 ①（Owner 口径 #3，2026-09-27）**：最右「计划」面＝**历史计划记录**——读 `planHistory`
// （本会话转录里历次 `todo_write` 的只读投影），**不再读那份活的 `todo`**（那一件事的家＝内容区那行）。
describe("F-10 ①：「计划」面＝历史（不再与内容区那行同读一份活的 todo）", () => {
  const history: PlanSnapshot[] = [
    { todos: [{ content: "起草大纲", status: "done" }, { content: "写第一章", status: "pending" }], done: 1, total: 2 },
    { todos: [{ content: "写第一章", status: "done" }, { content: "写第二章", status: "in_progress" }], done: 1, total: 2 },
  ];

  it("逐份列出**历次**快照（含更早那份独有的待办），每份一行「计划 d/t」", async () => {
    render(<RightRail {...props} planHistory={history} />);
    await screen.findByTestId("rail-tabbar");
    fireEvent.click(screen.getByTestId("rail-add-view"));
    fireEvent.click(screen.getByTestId("rail-add-plan"));
    const face = await screen.findByTestId("rail-plan-history");
    expect(face.querySelectorAll('[data-testid^="rail-plan-snapshot-"]').length).toBe(2);
    expect(face.textContent).toContain("起草大纲");        // 只属于**更早那一步**的证据
    expect(face.textContent).toContain("计划 1/2");
    expect(face.textContent).not.toContain("✓");           // 两份都没做完 ⇒ 不带勾（F-05 同一口径）
  });

  it("**负向**：没有历史时**不编**（沿用既有那句提示，而不是把「本轮」那份活的东西借过来）", async () => {
    render(<RightRail {...props} planHistory={[]} />);
    await screen.findByTestId("rail-tabbar");
    fireEvent.click(screen.getByTestId("rail-add-view"));
    fireEvent.click(screen.getByTestId("rail-add-plan"));
    expect(screen.queryByTestId("rail-plan-history")).toBeNull();
    expect(await screen.findByText(i18n.t("rail.progressEmpty"))).toBeTruthy();
  });
});
it("an explicit readonly artifact source opens even when the active chat is unavailable",async()=>{
 render(<RightRail {...props} sessionId="" sessionAvailable={false} artifactIntent={{sessionId:"p#A#conversation",path:"report.md",key:1}}/>);
 await waitFor(()=>expect(api.readArtifact).toHaveBeenCalledWith("p#A#conversation","report.md"));
 expect(api.getArtifacts).not.toHaveBeenCalled();
});
it("an explicit project deep link replaces a same-context preview and retires its late read",async()=>{
 let resolve!:(value:api.ArtifactContent)=>void;vi.mocked(api.readArtifact).mockReturnValueOnce(new Promise(done=>{resolve=done;}));
 const common={...props,contextKey:"same-member",projectTitle:"Project A",projectFace:<div data-testid="project-home-fixture"><input aria-label="Reading note" defaultValue="retain"/></div>};
 const view=render(<RightRail {...common} artifactIntent={{sessionId:"old-attempt",path:"old.md",key:1}}/>);
 await waitFor(()=>expect(api.readArtifact).toHaveBeenCalledWith("old-attempt","old.md"));
 view.rerender(<RightRail {...common} artifactIntent={{sessionId:"old-attempt",path:"old.md",key:1}} focusTab={{tab:"project",key:2}}/>);
 await waitFor(()=>expect(screen.getByTestId("project-home-fixture").closest("section")?.hidden).toBe(false));
 await act(async()=>resolve({ok:true,path:"old.md",kind:"text",content:"LATE OLD FILE"}));
 await waitFor(()=>expect(screen.queryByText("LATE OLD FILE")).toBeNull());
 expect(screen.getByRole("textbox",{name:"Reading note"})).toHaveProperty("value","retain");
});

describe("restoring only available rail views", () => {
  it("does not carry project tabs into a new task and preserves the previous task selection", async () => {
    localStorage.setItem("coworker:preview-width", "656");
    localStorage.setItem("coworker:rail-width:v1", "332");
    const previous = render(<RightRail {...props} sessionId="project-A#editor#conversation"
      projectFace={<div>Project A team</div>} focusTab={{ tab: "project", key: 1 }} />);
    expect(screen.getByTestId("rail-tab-project").getAttribute("aria-pressed")).toBe("true");
    await waitFor(() => expect(JSON.parse(localStorage.getItem("openwork-rail-tabs:project-A#editor#conversation")!)).toEqual({
      tabs: ["artifacts", "project"], active: "project",
    }));
    previous.unmount();
    vi.mocked(api.getArtifacts).mockClear();
    vi.mocked(api.readArtifact).mockClear();

    render(<RightRail {...props} sessionId="new-welcome-session" />);
    expect(screen.getByTestId("rail-tab-artifacts").getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByTestId("rail-view-artifacts").hasAttribute("hidden")).toBe(false);
    expect(screen.queryByTestId("rail-tab-project")).toBeNull();
    expect(screen.queryByText("Project A team")).toBeNull();
    await screen.findByText("报告.md");
    expect(api.getArtifacts).toHaveBeenCalledWith("new-welcome-session");
    expect(api.readArtifact).not.toHaveBeenCalled();
    expect(JSON.parse(localStorage.getItem("openwork-rail-tabs:new-welcome-session")!)).toEqual({ tabs: ["artifacts"], active: "artifacts" });
    // The project/preview width and ordinary width remain independent preferences.
    expect(localStorage.getItem("coworker:preview-width")).toBe("656");
    expect(localStorage.getItem("coworker:rail-width:v1")).toBe("332");
  });

  it("keeps a restored project active only when the host supplies its current project face", () => {
    localStorage.setItem("openwork-rail-tabs:S", JSON.stringify({ tabs: ["artifacts", "project"], active: "project" }));
    const onProjectViewChange = vi.fn();
    render(<RightRail {...props} projectFace={<div>Current project team</div>}
      onProjectViewChange={onProjectViewChange} railWidth={656} />);
    expect(screen.getByTestId("rail-tab-project").getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByTestId("rail-view-project").hasAttribute("hidden")).toBe(false);
    expect(onProjectViewChange).toHaveBeenLastCalledWith(true);
    expect(screen.getByTestId("rail-resize-handle").getAttribute("aria-valuenow")).toBe("656");
  });

  it("falls back when the project becomes unavailable without remounting and does not revive it later", () => {
    const onProjectViewChange = vi.fn();
    const common = { ...props, contextKey: "same-reader", onProjectViewChange };
    const view = render(<RightRail {...common} projectFace={<div>Project A team</div>}
      focusTab={{ tab: "project", key: 1 }} />);
    view.rerender(<RightRail {...common} focusTab={{ tab: "project", key: 1 }} />);
    expect(screen.queryByTestId("rail-tab-project")).toBeNull();
    expect(screen.getByTestId("rail-tab-artifacts").getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByTestId("rail-view-artifacts").hasAttribute("hidden")).toBe(false);
    expect(onProjectViewChange).toHaveBeenLastCalledWith(false);
    view.rerender(<RightRail {...common} projectFace={<div>Project B team</div>}
      focusTab={{ tab: "project", key: 1 }} />);
    expect(screen.queryByTestId("rail-tab-project")).toBeNull();
    expect(screen.queryByText("Project B team")).toBeNull();
    // Opening a newly supplied project still requires a new explicit intent.
    view.rerender(<RightRail {...common} projectFace={<div>Project B team</div>}
      focusTab={{ tab: "project", key: 2 }} />);
    expect(screen.getByTestId("rail-tab-project").getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByText("Project B team")).toBeTruthy();
  });

  it("ignores an unavailable project deep link and does not offer it in the add menu", () => {
    const view = render(<RightRail {...props} focusTab={{ tab: "project", key: 1 }} />);
    expect(screen.queryByTestId("rail-tab-project")).toBeNull();
    expect(screen.getByTestId("rail-tab-artifacts").getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(screen.getByTestId("rail-add-view"));
    expect(screen.queryByTestId("rail-add-project")).toBeNull();
    view.rerender(<RightRail {...props} focusTab={{ tab: "project", key: 2 }} />);
    expect(screen.queryByTestId("rail-tab-project")).toBeNull();
    expect(screen.getByTestId("rail-tab-artifacts").getAttribute("aria-pressed")).toBe("true");
  });

  it("offers doors when the only stored view is unavailable, preserving the explicit empty choice", () => {
    localStorage.setItem("openwork-rail-tabs:S", JSON.stringify({ tabs: ["project"], active: "project" }));
    const view = render(<RightRail {...props} />);
    expect(screen.getByTestId("rail-doors")).toBeTruthy();
    expect(screen.queryByTestId("rail-door-project")).toBeNull();
    expect(screen.queryByTestId("rail-tab-artifacts")).toBeNull();
    view.unmount();
    render(<RightRail {...props} projectFace={<div>Another project</div>} />);
    expect(screen.getByTestId("rail-doors")).toBeTruthy();
    expect(screen.queryByTestId("rail-tab-project")).toBeNull();
    expect(screen.queryByTestId("rail-tab-artifacts")).toBeNull();
  });
});

describe("session local preview in the shared viewer", () => {
  const preview = (url="http://127.0.0.1:4300/") => ({url,onStop:vi.fn(),onHide:vi.fn()});

  it("filters old preview preferences and unavailable doors/menu without borrowing a URL", () => {
    localStorage.setItem("openwork-rail-tabs:S",JSON.stringify({tabs:["browser","preview"],active:"preview"}));
    const view=render(<RightRail {...props} focusTab={{tab:"preview",key:1}}/>);
    expect(screen.queryByTestId("rail-tab-preview")).toBeNull();
    expect(screen.queryByTestId("session-preview-frame")).toBeNull();
    expect(screen.getByTestId("rail-tab-browser").getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(screen.getByTestId("rail-add-view"));
    expect(screen.queryByTestId("rail-add-preview")).toBeNull();
    view.rerender(<RightRail {...props} localPreview={preview()} focusTab={{tab:"preview",key:1}}/>);
    expect(screen.getByTestId("rail-add-preview").textContent).toBe(i18n.t("shell.preview"));
    expect(screen.queryByTestId("rail-tab-preview")).toBeNull();
    view.unmount();
    localStorage.setItem("openwork-rail-tabs:S",JSON.stringify({tabs:["preview"],active:"preview"}));
    render(<RightRail {...props}/>);
    expect(screen.getByTestId("rail-doors")).toBeTruthy();
    expect(screen.queryByTestId("rail-door-preview")).toBeNull();
  });

  it("uses one existing viewer with the original iframe restrictions and separate browser capability", async () => {
    const localPreview=preview();
    render(<RightRail {...props} localPreview={localPreview} focusTab={{tab:"preview",key:1}}/>);
    expect(document.querySelectorAll(".right-rail")).toHaveLength(1);
    expect(screen.queryByRole("dialog")).toBeNull();
    const frame=screen.getByTestId("session-preview-frame");
    expect(frame.getAttribute("src")).toBe(localPreview.url);
    expect(frame.getAttribute("sandbox")).toBe("allow-scripts allow-forms");
    expect(frame.getAttribute("referrerpolicy")).toBe("no-referrer");
    expect(frame.closest('[data-testid="rail-view-preview"]')).toBeTruthy();
    expect(screen.getByTestId("session-preview-panel").classList.contains("session-local-preview")).toBe(true);
    fireEvent.click(screen.getByTestId("session-preview-stop"));
    expect(localPreview.onStop).toHaveBeenCalledOnce();
    expect(localPreview.onHide).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("rail-add-view"));
    fireEvent.click(screen.getByTestId("rail-add-browser"));
    await screen.findByTestId("browser-url");
    expect(api.getBrowserState).toHaveBeenCalled();
    expect(frame.closest("section")).toHaveProperty("hidden",true);
    fireEvent.click(screen.getByTestId("rail-tab-preview"));
    expect(screen.getByTestId("session-preview-frame")).toBe(frame);
  });

  it.each(["rail-tab-close-preview","session-preview-hide"])("%s closes first and a repeated poll does not reopen it",control=>{
    const localPreview=preview();
    const view=render(<RightRail {...props} localPreview={localPreview} focusTab={{tab:"preview",key:1}}/>);
    fireEvent.click(screen.getByTestId(control));
    expect(localPreview.onHide).toHaveBeenCalledOnce();
    expect(localPreview.onStop).not.toHaveBeenCalled();
    expect(screen.queryByTestId("rail-tab-preview")).toBeNull();
    expect(screen.queryByTestId("session-preview-frame")).toBeNull();
    expect(JSON.parse(localStorage.getItem("openwork-rail-tabs:S")!).tabs).not.toContain("preview");
    view.rerender(<RightRail {...props} localPreview={{...localPreview}} focusTab={{tab:"preview",key:1}}/>);
    expect(screen.queryByTestId("session-preview-frame")).toBeNull();
    view.rerender(<RightRail {...props} localPreview={localPreview} focusTab={{tab:"preview",key:2}}/>);
    expect(screen.getByTestId("session-preview-frame")).toBeTruthy();
  });

  it("removes a vanished preview from active/tab/menu and does not revive it on the next poll",()=>{
    const localPreview=preview();
    const onLocalPreviewViewChange=vi.fn();
    const common={...props,contextKey:"same-reader",onLocalPreviewViewChange};
    const view=render(<RightRail {...common} localPreview={localPreview} focusTab={{tab:"preview",key:1}}/>);
    fireEvent.click(screen.getByTestId("rail-add-view"));
    view.rerender(<RightRail {...common} focusTab={{tab:"preview",key:1}}/>);
    expect(screen.queryByTestId("rail-add-preview")).toBeNull();
    expect(screen.queryByTestId("rail-tab-preview")).toBeNull();
    expect(screen.queryByTestId("session-preview-frame")).toBeNull();
    expect(screen.getByTestId("rail-tab-artifacts").getAttribute("aria-pressed")).toBe("true");
    expect(onLocalPreviewViewChange).toHaveBeenLastCalledWith(false);
    view.rerender(<RightRail {...common} localPreview={localPreview} focusTab={{tab:"preview",key:1}}/>);
    expect(screen.queryByTestId("rail-tab-preview")).toBeNull();
    expect(localPreview.onHide).not.toHaveBeenCalled();
  });

  it("a session change in the same reader cannot adopt another session's preview tab",()=>{
    const a=preview(),b=preview("http://127.0.0.1:4400/");
    const view=render(<RightRail {...props} contextKey="reader" sessionId="A" localPreview={a} focusTab={{tab:"preview",key:1}}/>);
    view.rerender(<RightRail {...props} contextKey="reader" sessionId="B" localPreview={b} focusTab={{tab:"preview",key:1}}/>);
    expect(screen.queryByTestId("session-preview-frame")).toBeNull();
    expect(screen.queryByTestId("rail-tab-preview")).toBeNull();
    expect(a.onHide).not.toHaveBeenCalled();expect(b.onHide).not.toHaveBeenCalled();
    view.rerender(<RightRail {...props} contextKey="reader" sessionId="B" localPreview={b} focusTab={{tab:"preview",key:2}}/>);
    expect(screen.getByTestId("session-preview-frame").getAttribute("src")).toBe(b.url);
  });

  it("reports visibility transitions without a new callback replaying preview selection",async()=>{
    const localPreview=preview(),first=vi.fn(),latest=vi.fn();
    const view=render(<RightRail {...props} localPreview={localPreview} focusTab={{tab:"preview",key:1}} onLocalPreviewViewChange={first}/>);
    expect(first).toHaveBeenLastCalledWith(true);
    view.rerender(<RightRail {...props} localPreview={localPreview} focusTab={{tab:"preview",key:1}} onLocalPreviewViewChange={latest}/>);
    expect(latest).not.toHaveBeenCalled();
    view.rerender(<RightRail {...props} active={false} localPreview={localPreview} focusTab={{tab:"preview",key:1}} onLocalPreviewViewChange={latest}/>);
    expect(latest).toHaveBeenLastCalledWith(false);
    view.rerender(<RightRail {...props} localPreview={localPreview} focusTab={{tab:"preview",key:1}} onLocalPreviewViewChange={latest}
      artifactIntent={{sessionId:"S",path:"报告.md",key:1}}/>);
    await screen.findByText("正文：报告.md");
    expect(latest).toHaveBeenLastCalledWith(false);
    expect(screen.getByTestId("session-preview-frame").closest("section")).toHaveProperty("hidden",true);
  });
});

describe("retaining a closed browsing area",()=>{
  it("keeps the file header at the rail top and restores the prior list position on Back",async()=>{
    const view=render(<RightRail {...props}/>);
    const row=await screen.findByTestId("artifact-row");
    const rail=row.closest("aside")!;
    rail.scrollTop=137;
    fireEvent.click(row);
    await screen.findByText("正文：报告.md");
    expect(rail.scrollTop).toBe(0);
    expect(screen.getByTestId("rail-tabbar")).toHaveProperty("hidden",false);
    expect(screen.getByTestId("rail-tab-file").textContent).toContain("报告.md");
    const body=rail.querySelector<HTMLElement>(".artifact-preview")!;
    body.scrollTop=41;
    view.rerender(<RightRail {...props} active={false}/>);
    view.rerender(<RightRail {...props}/>);
    expect(rail.querySelector(".artifact-preview")).toBe(body);
    expect(body.scrollTop).toBe(41);
    fireEvent.click(screen.getByRole("button",{name:"返回工作文件"}));
    expect(rail.scrollTop).toBe(137);
    expect(screen.getByTestId("rail-tabbar")).toHaveProperty("hidden",false);
  });

  it("opening an original-record file leaves the retained project reader position intact",async()=>{
    const projectFace=<div className="page-scroll" data-testid="retained-project-reader">Project body</div>;
    const common={...props,projectFace,focusTab:{tab:"project" as const,key:1}};
    const view=render(<RightRail {...common}/>);
    const project=screen.getByTestId("retained-project-reader"),rail=project.closest("aside")!;
    project.scrollTop=480;rail.scrollTop=53;
    view.rerender(<RightRail {...common} artifactIntent={{sessionId:"original-attempt",path:"报告.md",key:1}}/>);
    await screen.findByText("正文：报告.md");
    expect(api.readArtifact).toHaveBeenCalledWith("original-attempt","报告.md");
    expect(rail.scrollTop).toBe(0);
    expect(project.scrollTop).toBe(480);
    fireEvent.click(screen.getByRole("button",{name:"返回工作文件"}));
    expect(screen.getByTestId("retained-project-reader")).toBe(project);
    expect(project.scrollTop).toBe(480);
    expect(rail.scrollTop).toBe(0);
  });

  it("does not mount remembered subviews before first opening and retains visited file expansion across hiding and preview",async()=>{
    localStorage.setItem("openwork-rail-tabs:S",JSON.stringify({tabs:["files","browser","terminal"],active:"files"}));
    const view=render(<RightRail {...props} active={false}/>);
    expect(screen.queryByTestId("file-tree")).toBeNull();
    expect(api.readArtifact).not.toHaveBeenCalled();expect(api.getBrowserState).not.toHaveBeenCalled();
    view.rerender(<RightRail {...props}/>);
    const tree=await screen.findByTestId("file-tree");
    await within(tree).findByText("src");
    fireEvent.click(within(tree).getAllByTestId("tree-row")[0]);
    await within(tree).findByText("main.py");
    const calls=vi.mocked(api.readArtifact).mock.calls.length;
    expect(api.getBrowserState).not.toHaveBeenCalled();
    expect(screen.queryByTestId("terminal-view")).toBeNull();
    view.rerender(<RightRail {...props} active={false}/>);
    expect(tree.closest("aside")).toHaveProperty("hidden",true);
    expect(tree.closest("aside")).toHaveProperty("inert",true);
    view.rerender(<RightRail {...props}/>);
    expect(screen.getByTestId("file-tree")).toBe(tree);
    expect(within(tree).getByText("main.py")).toBeTruthy();
    expect(api.readArtifact).toHaveBeenCalledTimes(calls);
    fireEvent.click(within(tree).getByText("报告.md").closest("button")!);
    await screen.findByText("正文：报告.md");
    expect(screen.getByTestId("file-tree")).toBe(tree);
    expect(tree.closest("section")).toHaveProperty("hidden",true);
    fireEvent.click(screen.getByRole("button",{name:"返回工作文件"}));
    expect(within(tree).getByText("main.py")).toBeTruthy();
  });

  it("preserves project subtree identity and does not publish its chrome outside the hidden area",async()=>{
    const {PageShell,PageTitle}=await import("./PageShell");
    const projectFace=<PageShell><PageTitle>Retained project</PageTitle><input aria-label="Project note" defaultValue="Original"/></PageShell>;
    const view=render(<RightRail {...props} projectFace={projectFace} focusTab={{tab:"project",key:1}}/>);
    const input=screen.getByRole("textbox",{name:"Project note"});
    fireEvent.change(input,{target:{value:"Unsubmitted reading note"}});input.focus();
    view.rerender(<RightRail {...props} active={false} projectFace={projectFace} focusTab={{tab:"project",key:1}}/>);
    expect(screen.queryByRole("textbox",{name:"Project note"})).toBeNull();
    expect(document.activeElement).not.toBe(input);
    expect(screen.getByText("Retained project").closest("aside")).toHaveProperty("hidden",true);
    view.rerender(<RightRail {...props} projectFace={projectFace} focusTab={{tab:"project",key:1}}/>);
    expect(screen.getByRole("textbox",{name:"Project note"})).toBe(input);
    expect(input).toHaveProperty("value","Unsubmitted reading note");
  });

  it("polls browser state only while that view is visible and keeps its address draft",async()=>{
    const callbacks=new Map<number,()=>void>();let timer=700000;
    const realInterval=window.setInterval.bind(window),realClear=window.clearInterval.bind(window);
    vi.spyOn(window,"setInterval").mockImplementation(((callback:TimerHandler,delay?:number,...args:unknown[])=>{
      if(delay!==4000)return realInterval(callback,delay,...args);
      callbacks.set(++timer,callback as ()=>void);return timer;
    }) as typeof window.setInterval);
    vi.spyOn(window,"clearInterval").mockImplementation(id=>{if(!callbacks.delete(Number(id)))realClear(id);});
    const view=render(<RightRail {...props} focusTab={{tab:"browser",key:1}}/>);
    const address=await screen.findByTestId("browser-address");
    fireEvent.change(address,{target:{value:"https://example.com/retained"}});
    expect(callbacks.size).toBe(1);
    view.rerender(<RightRail {...props} active={false} focusTab={{tab:"browser",key:1}}/>);
    expect(callbacks.size).toBe(0);
    const reads=vi.mocked(api.getBrowserState).mock.calls.length;
    view.rerender(<RightRail {...props} active={false} focusTab={{tab:"browser",key:1}}/>);
    expect(api.getBrowserState).toHaveBeenCalledTimes(reads);
    view.rerender(<RightRail {...props} focusTab={{tab:"browser",key:1}}/>);
    expect(screen.getByTestId("browser-address")).toBe(address);
    expect(address).toHaveProperty("value","https://example.com/retained");
    await waitFor(()=>expect(api.getBrowserState).toHaveBeenCalledTimes(reads+1));
    expect(callbacks.size).toBe(1);
    fireEvent.click(screen.getByTestId("rail-tab-artifacts"));
    expect(callbacks.size).toBe(0);
  });
});

describe("browser address capability", () => {
  const clipboardDescriptor = Object.getOwnPropertyDescriptor(navigator, "clipboard");
  const clipboard = (writeText: (text: string) => Promise<void>) =>
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  afterEach(() => {
    if (clipboardDescriptor) Object.defineProperty(navigator, "clipboard", clipboardDescriptor);
    else Reflect.deleteProperty(navigator, "clipboard");
  });

  it("copies the normalized URL when native opening is unavailable, without pretending to open it", async () => {
    vi.spyOn(native, "systemOpenChannel").mockReturnValue("none");
    const open = vi.spyOn(native, "openExternal").mockImplementation(() => {});
    const write = vi.fn().mockResolvedValue(undefined); clipboard(write);
    render(<RightRail {...props} focusTab={{ tab: "browser", key: 1 }} />);
    const input = await screen.findByTestId("browser-address");
    fireEvent.change(input, { target: { value: " example.com/plan " } });
    expect(screen.getByTestId("browser-no-channel").textContent).toBe("暂不能从此处打开链接，可复制地址到浏览器");
    expect(screen.queryByRole("button", { name: "打开" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "复制地址" }));
    await waitFor(() => expect(write).toHaveBeenCalledWith("https://example.com/plan"));
    expect((await screen.findByTestId("browser-address-note")).textContent).toContain("已复制地址");
    expect(open).not.toHaveBeenCalled();
  });

  it("Enter copies too, reports a clipboard failure honestly, and still rejects invalid addresses", async () => {
    vi.spyOn(native, "systemOpenChannel").mockReturnValue("none");
    const open = vi.spyOn(native, "openExternal").mockImplementation(() => {});
    const write = vi.fn().mockRejectedValueOnce(new Error("Denied")).mockResolvedValue(undefined); clipboard(write);
    render(<RightRail {...props} focusTab={{ tab: "browser", key: 1 }} />);
    const input = await screen.findByTestId("browser-address");
    for (const value of ["", "javascript:alert(1)", "https://["]) {
      fireEvent.change(input, { target: { value } });
      fireEvent.keyDown(input, { key: "Enter" });
      expect(screen.getByTestId("browser-address-error").textContent).toContain("http/https");
    }
    expect(write).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: "http://example.com/plan" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(screen.getByTestId("browser-address-error").textContent).toContain("复制失败"));
    expect(screen.queryByTestId("browser-address-note")).toBeNull();
    fireEvent.keyDown(input, { key: "Enter" });
    expect((await screen.findByTestId("browser-address-note")).textContent).toContain("已复制地址");
    expect(write).toHaveBeenLastCalledWith("http://example.com/plan");
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
    fireEvent.change(input, { target: { value: "example.com/no-clipboard" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.getByTestId("browser-address-error").textContent).toContain("复制失败");
    expect(screen.queryByTestId("browser-address-note")).toBeNull();
    expect(write).toHaveBeenCalledTimes(2);
    expect(open).not.toHaveBeenCalled();
  });

  it("does not claim a pending old copy succeeded for an edited address", async () => {
    vi.spyOn(native, "systemOpenChannel").mockReturnValue("none");
    let finish!: () => void;
    const write = vi.fn(() => new Promise<void>(resolve => { finish = resolve; })); clipboard(write);
    render(<RightRail {...props} focusTab={{ tab: "browser", key: 1 }} />);
    const input = await screen.findByTestId("browser-address");
    fireEvent.change(input, { target: { value: "example.com/first" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(write).toHaveBeenCalledWith("https://example.com/first");
    expect(screen.queryByTestId("browser-address-note")).toBeNull();
    fireEvent.change(input, { target: { value: "example.com/second" } });
    await act(async () => finish());
    expect(screen.queryByTestId("browser-address-note")).toBeNull();
    expect(input).toHaveProperty("value", "example.com/second");
  });

  it.each(["opener", "window"] as const)("keeps the existing %s open action and does not copy", async channel => {
    vi.spyOn(native, "systemOpenChannel").mockReturnValue(channel);
    const open = vi.spyOn(native, "openExternal").mockImplementation(() => {});
    const write = vi.fn().mockResolvedValue(undefined); clipboard(write);
    render(<RightRail {...props} focusTab={{ tab: "browser", key: 1 }} />);
    const input = await screen.findByTestId("browser-address");
    fireEvent.change(input, { target: { value: "example.com/available" } });
    fireEvent.click(screen.getByRole("button", { name: "打开" }));
    expect(open).toHaveBeenCalledWith("https://example.com/available");
    expect(write).not.toHaveBeenCalled();
    expect(screen.queryByTestId("browser-no-channel")).toBeNull();
  });
});

describe("shared viewer resizing", () => {
  it("keeps a narrow employee viewer nonmodal and uses the shell's bounds for keyboard and ARIA", () => {
    vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({ width: 700 } as DOMRect);
    const onResizeWidth = vi.fn();
    const viewer = (min: number, max: number) => <div className="main-workspace">
      <div className="employee-chat"><textarea aria-label="Conversation draft" defaultValue="Keep this draft" /></div>
      <RightRail {...props} railWidth={300} railMinWidth={min} railMaxWidth={max} onResizeWidth={onResizeWidth} />
    </div>;
    const view = render(viewer(180, 470));
    const handle = screen.getByRole("separator");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.querySelector(".rail-overlay-backdrop")).toBeNull();
    expect((document.querySelector(".employee-chat") as HTMLElement).inert).toBeFalsy();
    const draft = screen.getByRole("textbox", { name: "Conversation draft" });
    draft.focus();
    expect(document.activeElement).toBe(draft);
    expect(draft).toHaveProperty("value", "Keep this draft");
    expect(handle.getAttribute("aria-valuemin")).toBe("180");
    expect(handle.getAttribute("aria-valuemax")).toBe("470");
    fireEvent.keyDown(handle, { key: "Home" });
    expect(onResizeWidth).toHaveBeenLastCalledWith(180, "min");
    fireEvent.keyDown(handle, { key: "End" });
    expect(onResizeWidth).toHaveBeenLastCalledWith(470, "max");
    view.rerender(viewer(160, 390));
    expect(handle.getAttribute("aria-valuemin")).toBe("160");
    expect(handle.getAttribute("aria-valuemax")).toBe("390");
    fireEvent.keyDown(handle, { key: "End" });
    expect(onResizeWidth).toHaveBeenLastCalledWith(390, "max");
  });

  it("captures one pointer and keeps iframe-crossing moves in the viewer until release", () => {
    const firstResize = vi.fn(), currentResize = vi.fn();
    const viewer = (onResizeWidth: (width: number) => void) => <>
      <iframe title="Existing file preview" />
      <RightRail {...props} railWidth={400} railMaxWidth={650} onResizeWidth={onResizeWidth} />
    </>;
    const view = render(viewer(firstResize));
    const handle = screen.getByRole("separator");
    const capture = vi.fn(), release = vi.fn();
    Object.defineProperties(handle, {
      setPointerCapture: { value: capture, configurable: true },
      hasPointerCapture: { value: () => true, configurable: true },
      releasePointerCapture: { value: release, configurable: true },
    });
    fireEvent(handle, resizePointer("pointerdown"));
    expect(capture).toHaveBeenCalledWith(7);
    const shield = screen.getByTestId("rail-resize-shield");
    expect(shield.parentElement).toBe(document.body);
    expect(shield.style.position).toBe("fixed");
    expect(screen.getByTitle("Existing file preview")).toBeTruthy();
    fireEvent(shield, resizePointer("pointermove", 550));
    expect(firstResize).toHaveBeenLastCalledWith(450);
    view.rerender(viewer(currentResize));
    fireEvent(shield, resizePointer("pointermove", 500));
    expect(currentResize).toHaveBeenLastCalledWith(500);
    // Another contact must neither resize nor release this drag.
    fireEvent(shield, resizePointer("pointermove", 300, 8));
    fireEvent(window, resizePointer("pointerup", 300, 8));
    expect(currentResize).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("rail-resize-shield")).toBeTruthy();
    fireEvent(window, resizePointer("pointerup", 500));
    expect(release).toHaveBeenCalledWith(7);
    expect(screen.queryByTestId("rail-resize-shield")).toBeNull();
    expect(document.body.classList.contains("rail-resizing")).toBe(false);
    fireEvent(window, resizePointer("pointermove", 400));
    expect(currentResize).toHaveBeenCalledTimes(1);
  });

  it.each(["pointercancel", "lostpointercapture", "blur", "hidden", "closed", "maximized", "unmount"] as const)(
    "ends an active drag on %s without leaving a shield or resize listener",
    reason => {
      const onResizeWidth = vi.fn();
      const view = render(<RightRail {...props} railWidth={400} onResizeWidth={onResizeWidth} />);
      const handle = screen.getByRole("separator");
      fireEvent(handle, resizePointer("pointerdown"));
      expect(screen.getByTestId("rail-resize-shield")).toBeTruthy();
      if (reason === "pointercancel") fireEvent(window, resizePointer("pointercancel"));
      else if (reason === "lostpointercapture") fireEvent(handle, resizePointer("lostpointercapture"));
      else if (reason === "blur") fireEvent(window, new Event("blur"));
      else if (reason === "hidden") {
        vi.spyOn(document, "hidden", "get").mockReturnValue(true);
        fireEvent(document, new Event("visibilitychange"));
      } else if (reason === "closed") view.rerender(<RightRail {...props} active={false} onResizeWidth={onResizeWidth} />);
      else if (reason === "maximized") view.rerender(<RightRail {...props} railMaximized onResizeWidth={onResizeWidth} />);
      else view.unmount();
      expect(screen.queryByTestId("rail-resize-shield")).toBeNull();
      expect(document.body.classList.contains("rail-resizing")).toBe(false);
      fireEvent(window, resizePointer("pointermove", 400));
      expect(onResizeWidth).not.toHaveBeenCalled();
    },
  );
});

// Owner 2026-10-03: task navigation owns its tabs; a fresh task has no inherited files.
describe("task-owned reader start page", () => {
  it("starts a new task on tools without fetching or exposing the previous task's files", async () => {
    localStorage.setItem("openwork-rail-tabs", JSON.stringify({tabs:["artifacts","terminal"],active:"artifacts"}));
    const view=render(<RightRail {...props} sessionId="old-task" />);
    await screen.findByText("报告.md");
    fireEvent.click(screen.getByTestId("rail-add-view"));
    fireEvent.click(screen.getByTestId("rail-add-plan"));
    vi.mocked(api.getArtifacts).mockClear();
    view.rerender(<RightRail {...props} sessionId="new-task" startOnTools />);
    expect(screen.getByTestId("rail-doors")).toBeTruthy();
    expect(screen.queryByTestId("rail-tab-artifacts")).toBeNull();
    expect(screen.queryByText("报告.md")).toBeNull();
    expect(screen.queryByTestId("rail-door-artifacts-count")).toBeNull();
    expect(api.getArtifacts).not.toHaveBeenCalled();
    expect(screen.queryByTestId("rail-doors-note")).toBeNull();
    view.rerender(<RightRail {...props} sessionId="old-task" />);
    expect(screen.getByTestId("rail-tab-plan").getAttribute("aria-pressed")).toBe("true");
    expect(screen.queryByTestId("rail-doors")).toBeNull();
  });

  it("loads task files only after that tool is explicitly opened, and keeps an error distinct from empty", async () => {
    vi.mocked(api.getArtifacts).mockRejectedValueOnce(new Error("files unavailable"));
    render(<RightRail {...props} startOnTools />);
    expect(api.getArtifacts).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("rail-door-artifacts"));
    await screen.findByText(/files unavailable/);
    expect(screen.queryByText("暂无任务文件")).toBeNull();
    vi.mocked(api.getArtifacts).mockResolvedValueOnce([]);
    fireEvent.click(screen.getByRole("button",{name:"重试"}));
    await screen.findByText("暂无任务文件");
    expect(screen.queryByText(/files unavailable/)).toBeNull();
  });

  it("keeps the shared strip usable during a source-bound preview and can return to another view", async () => {
    render(<RightRail {...props} artifactIntent={{sessionId:"original-source",path:"报告.md",key:1}} />);
    await screen.findByText("正文：报告.md");
    expect(api.readArtifact).toHaveBeenCalledWith("original-source","报告.md");
    expect(screen.getByTestId("rail-tabbar")).toHaveProperty("hidden",false);
    expect(screen.getByTestId("rail-tab-file")).toBeTruthy();
    fireEvent.click(screen.getByTestId("rail-add-view"));
    fireEvent.click(screen.getByTestId("rail-add-plan"));
    expect(screen.getByTestId("rail-tab-plan").getAttribute("aria-pressed")).toBe("true");
    expect(screen.queryByTestId("rail-tab-file")).toBeNull();
    expect(screen.queryByText("正文：报告.md")).toBeNull();
  });
});


describe("reader navigation commands and keyboard return", () => {
  it("consumes a focus request once and keeps a closed view closed after task navigation", async () => {
    function Host() {
      const [sid,setSid]=useState("A");
      const [intent,setIntent]=useState<{tab:"plan";key:number}|undefined>({tab:"plan",key:1});
      return <><button onClick={()=>setSid(sid==="A"?"B":"A")}>Switch task</button>
        <RightRail {...props} sessionId={sid} startOnTools focusTab={sid==="A"?intent:undefined}
          onFocusTabConsumed={()=>setIntent(undefined)} /></>;
    }
    render(<Host/>);
    expect(screen.getByTestId("rail-tab-plan")).toBeTruthy();
    fireEvent.click(screen.getByTestId("rail-tab-close-plan"));
    expect(document.activeElement).toBe(screen.getByTestId("rail-add-view"));
    fireEvent.click(screen.getByText("Switch task"));
    fireEvent.click(screen.getByText("Switch task"));
    expect(screen.queryByTestId("rail-tab-plan")).toBeNull();
    expect(screen.getByTestId("rail-doors")).toBeTruthy();
  });
  it("returns direct-file focus to the launcher when there is no source row", async () => {
    render(<RightRail {...props} startOnTools artifactIntent={{sessionId:"source",path:"direct.md",key:1}} />);
    await screen.findByText("正文：direct.md");
    fireEvent.click(screen.getByRole("button",{name:i18n.t("rail.closeView",{view:"direct.md"})}));
    expect(document.activeElement).toBe(screen.getByTestId("rail-add-view"));
  });
  it("keeps an explicitly visible project pinned to its original source across conversation changes", () => {
    const view=render(<RightRail {...props} sessionId="member-A" projectFace={<p>Project A</p>} projectViewVisible />);
    expect(screen.getByTestId("rail-tab-project").getAttribute("aria-pressed")).toBe("true");
    view.rerender(<RightRail {...props} sessionId="member-B" projectFace={<p>Project A</p>} projectViewVisible />);
    expect(screen.getByTestId("rail-tab-project").getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByText("Project A")).toBeTruthy();
  });
});

describe("reopening a retained source file", () => {
  it.each([false, true])("keeps the same file selected after hiding and reopening (concurrent tool focus: %s)", async (withToolFocus) => {
    const source = "original-task-source";
    const path = "retained-report.md";
    const initialIntent = { sessionId: source, path, key: 1 };
    vi.mocked(api.readArtifact).mockResolvedValueOnce({
      ok: true, path, kind: "markdown", content: "Original retained report",
    });
    const view = render(<RightRail {...props} startOnTools artifactIntent={initialIntent} />);
    await screen.findByText("Original retained report");
    expect(screen.getByTestId("rail-tab-file").getAttribute("aria-pressed")).toBe("true");

    view.rerender(<RightRail {...props} startOnTools active={false} artifactIntent={initialIntent} />);
    expect(view.container.querySelector(".right-rail")).toHaveProperty("hidden", true);
    expect(api.readArtifact).toHaveBeenCalledTimes(1);

    // Hold the refresh so a transient preview before passive effects cannot satisfy the test.
    // App now sends only the file intent; the second case protects against a simultaneous
    // tool command queuing selected=null before the same-file refresh handles the intent.
    let finishRead!: (content: api.ArtifactContent) => void;
    vi.mocked(api.readArtifact).mockReturnValueOnce(new Promise(resolve => { finishRead = resolve; }));
    view.rerender(<RightRail {...props} startOnTools artifactIntent={{ ...initialIntent, key: 2 }}
      focusTab={withToolFocus ? { tab: "artifacts", key: 2 } : undefined} />);
    await waitFor(() => expect(api.readArtifact).toHaveBeenCalledTimes(2));
    expect(view.container.querySelector(".right-rail")).toHaveProperty("hidden", false);
    expect(screen.getByTestId("rail-tab-file").getAttribute("aria-pressed")).toBe("true");
    expect(view.container.querySelector(".artifact-viewer")).not.toBeNull();

    await act(async () => finishRead({ ok: true, path, kind: "markdown", content: "Refreshed retained report" }));
    await screen.findByText("Refreshed retained report");
    expect(screen.getByTestId("rail-tab-file").textContent).toContain(path);
    expect(screen.queryByText("Original retained report")).toBeNull();
    expect(vi.mocked(api.readArtifact).mock.calls).toEqual([[source, path], [source, path]]);
  });
});
