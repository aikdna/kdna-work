import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useState } from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import { QuickCaptureModal, useQuickCaptureShortcut } from "./QuickCaptureModal";

initI18n();

beforeEach(async () => {
  await i18n.changeLanguage("zh");
  delete (globalThis as Record<string, unknown>).__TAURI__;
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  delete (globalThis as Record<string, unknown>).__TAURI__;
});

describe("QuickCaptureModal", () => {
  it("mounts as an accessible dialog, defaults to fragmented note mode, and runs onSaveNote on Enter", async () => {
    const onClose = vi.fn();
    const onSaveNote = vi.fn().mockResolvedValue({ ok: true });
    const onSubmitTask = vi.fn().mockResolvedValue(undefined);
    const onSavePreference = vi.fn().mockResolvedValue(undefined);

    render(
      <QuickCaptureModal
        open
        onClose={onClose}
        onSaveNote={onSaveNote}
        onSubmitTask={onSubmitTask}
        onSavePreference={onSavePreference}
        workspaceLabel="q4-review"
      />,
    );

    const dialog = screen.getByTestId("quick-capture-modal");
    expect(dialog.getAttribute("role")).toBe("dialog");
    expect(dialog.getAttribute("aria-modal")).toBe("true");
    expect(screen.getByTestId("quick-capture-workspace").textContent).toBe("q4-review");

    const input = screen.getByTestId("quick-capture-input") as HTMLTextAreaElement;
    expect(document.activeElement).toBe(input);
    expect(screen.getByTestId("quick-capture-mode-note").getAttribute("aria-selected")).toBe("true");

    // Empty Enter is ignored.
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onSaveNote).not.toHaveBeenCalled();

    // Shift+Enter does not submit.
    fireEvent.change(input, { target: { value: "  评审前先核对可复现证据  " } });
    fireEvent.keyDown(input, { key: "Enter", shiftKey: true });
    expect(onSaveNote).not.toHaveBeenCalled();

    // Plain Enter submits trimmed fragmented note and closes modal.
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(onSaveNote).toHaveBeenCalledWith("评审前先核对可复现证据"));
    expect(onSubmitTask).not.toHaveBeenCalled();
    expect(onSavePreference).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("saves memory immediately on Cmd+Enter and supports switching to task & memory modes", async () => {
    const onClose = vi.fn();
    const onSaveNote = vi.fn().mockResolvedValue({ ok: true });
    const onSubmitTask = vi.fn().mockResolvedValue({ ok: true });
    const onSavePreference = vi.fn().mockResolvedValue({ ok: true });

    const view = render(
      <QuickCaptureModal
        open
        onClose={onClose}
        onSaveNote={onSaveNote}
        onSubmitTask={onSubmitTask}
        onSavePreference={onSavePreference}
      />,
    );

    const input = screen.getByTestId("quick-capture-input");
    fireEvent.change(input, { target: { value: "表格金额统一保留两位小数" } });
    fireEvent.keyDown(input, { key: "Enter", metaKey: true });

    await waitFor(() => expect(onSavePreference).toHaveBeenCalledWith("表格金额统一保留两位小数"));
    expect(onSubmitTask).not.toHaveBeenCalled();
    expect(onSaveNote).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalledTimes(1);

    // Reopen and switch tab to task mode, then submit with plain Enter.
    view.rerender(
      <QuickCaptureModal
        open={false}
        onClose={onClose}
        onSaveNote={onSaveNote}
        onSubmitTask={onSubmitTask}
        onSavePreference={onSavePreference}
      />,
    );
    view.rerender(
      <QuickCaptureModal
        open
        onClose={onClose}
        onSaveNote={onSaveNote}
        onSubmitTask={onSubmitTask}
        onSavePreference={onSavePreference}
      />,
    );

    fireEvent.click(screen.getByTestId("quick-capture-mode-task"));
    expect(screen.getByTestId("quick-capture-mode-task").getAttribute("aria-selected")).toBe("true");
    const taskInput = screen.getByTestId("quick-capture-input");
    expect(document.activeElement).toBe(taskInput);

    fireEvent.change(taskInput, { target: { value: "整理本周项目风险清单" } });
    fireEvent.keyDown(taskInput, { key: "Enter" });
    await waitFor(() => expect(onSubmitTask).toHaveBeenCalledWith("整理本周项目风险清单"));

    // Switch to memory mode
    fireEvent.click(screen.getByTestId("quick-capture-mode-memory"));
    expect(screen.getByTestId("quick-capture-mode-memory").getAttribute("aria-selected")).toBe("true");
  });

  it("closes on Escape without disturbing main page state and restores focus cleanly", () => {
    function Host() {
      const [open, setOpen] = useState(false);
      const [draft, setDraft] = useState("主页面未发送草稿");
      return (
        <div>
          <textarea
            aria-label="主页面输入框"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            data-testid="host-draft"
          />
          <button type="button" onClick={() => setOpen(true)} data-testid="host-open">
            打开浮窗
          </button>
          <QuickCaptureModal
            open={open}
            onClose={() => setOpen(false)}
            onSubmitTask={vi.fn()}
            onSavePreference={vi.fn()}
          />
        </div>
      );
    }

    render(<Host />);
    const hostDraft = screen.getByTestId("host-draft") as HTMLTextAreaElement;
    hostDraft.focus();
    expect(document.activeElement).toBe(hostDraft);

    fireEvent.click(screen.getByTestId("host-open"));
    const modal = screen.getByTestId("quick-capture-modal");
    expect(document.activeElement).toBe(screen.getByTestId("quick-capture-input"));

    fireEvent.keyDown(modal, { key: "Escape" });
    expect(screen.queryByTestId("quick-capture-modal")).toBeNull();
    expect(hostDraft.value).toBe("主页面未发送草稿");
    expect(document.activeElement).toBe(hostDraft);
  });

  it("traps Tab and Shift+Tab focus strictly inside the dialog", () => {
    render(
      <QuickCaptureModal
        open
        onClose={vi.fn()}
        onSubmitTask={vi.fn()}
        onSavePreference={vi.fn()}
      />,
    );

    const dialog = screen.getByTestId("quick-capture-modal");
    const closeBtn = screen.getByTestId("quick-capture-close");
    const cancelBtn = screen.getByTestId("quick-capture-cancel");
    closeBtn.focus();
    expect(document.activeElement).toBe(closeBtn);

    fireEvent.keyDown(dialog, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(cancelBtn);

    fireEvent.keyDown(dialog, { key: "Tab" });
    expect(document.activeElement).toBe(closeBtn);
  });

  it("surfaces errors inline without closing or losing typed text", async () => {
    const onClose = vi.fn();
    const onSavePreference = vi.fn().mockResolvedValue({
      ok: false,
      error: "记忆功能暂未开启",
    });

    render(
      <QuickCaptureModal
        open
        onClose={onClose}
        onSubmitTask={vi.fn()}
        onSavePreference={onSavePreference}
      />,
    );

    const input = screen.getByTestId("quick-capture-input") as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "保留这条输入" } });
    fireEvent.keyDown(input, { key: "Enter", metaKey: true });

    const alert = await screen.findByTestId("quick-capture-error");
    expect(alert.textContent).toContain("记忆功能暂未开启");
    expect(onClose).not.toHaveBeenCalled();
    expect(input.value).toBe("保留这条输入");
  });

  it("supports English fallback, custom t override, and global + Tauri native shortcut events", async () => {
    await i18n.changeLanguage("en");
    const customT = (key: string) => (key === "quickCapture.title" ? "Custom Quick Ask" : key);
    render(
      <QuickCaptureModal
        open
        onClose={vi.fn()}
        onSubmitTask={vi.fn()}
        onSavePreference={vi.fn()}
        t={customT}
      />,
    );

    expect(screen.getByText("Custom Quick Ask")).toBeTruthy();
    expect(screen.getByTestId("quick-capture-mode-note").textContent).toContain("Fragmented note");
    expect(screen.getByTestId("quick-capture-mode-task").textContent).toContain("Run with assistant");
    expect(screen.getByTestId("quick-capture-mode-memory").textContent).toContain("Save to memory");

    let tauriCallback: (() => void) | null = null;
    const unlisten = vi.fn();
    (globalThis as Record<string, unknown>).__TAURI__ = {
      event: {
        listen: vi.fn(async (eventName: string, cb: () => void) => {
          if (eventName === "coworker:quick-ask") tauriCallback = cb;
          return unlisten;
        }),
      },
    };

    const onOpen = vi.fn();
    function ShortcutHarness() {
      useQuickCaptureShortcut(onOpen);
      return null;
    }
    const mounted = render(<ShortcutHarness />);
    fireEvent.keyDown(window, { code: "Space", metaKey: true, shiftKey: true });
    window.dispatchEvent(new CustomEvent("coworker:quick-ask"));
    await waitFor(() => expect(tauriCallback).toBeTruthy());
    tauriCallback!();
    expect(onOpen).toHaveBeenCalledTimes(3);
    mounted.unmount();
    expect(unlisten).toHaveBeenCalledTimes(1);
  });
});
