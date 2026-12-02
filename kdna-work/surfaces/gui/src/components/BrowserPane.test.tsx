import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import * as native from "../tauri";
import { BrowserPane, getVoidedApprovalCount, type SharedBrowserState } from "./BrowserPane";

initI18n();

const LEGACY_OPEN_STATE: SharedBrowserState = {
  open: true,
  url: "https://example.com/pricing",
  title: "Example — Pricing",
  status: "open",
  last_action: "browser_open_url",
  last_result: "ok",
  last_error: "",
  screenshot_data_url: "data:image/png;base64,iVBORw0KGgo=",
  updated_at: "2026-11-30T10:00:00Z",
  controls: [],
};

const SHARED_AGENT_STATE: SharedBrowserState = {
  ...LEGACY_OPEN_STATE,
  session_state: "agent-driving",
  surface_id: "surf-01ab",
  owner: "agent",
  pending_approval_count: 2,
  voided_approvals: 0,
  recent_events: [
    { id: "s0001", seq: 1, kind: "open", body: "共享浏览器会话已开", at: 1790000000 },
    { id: "s0002", seq: 2, kind: "navigate", body: "打开新地址：https://example.com/pricing", at: 1790000010 },
  ],
};

beforeEach(async () => {
  await i18n.changeLanguage("zh");
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.restoreAllMocks();
});

describe("BrowserPane", () => {
  it("preserves all legacy BrowserView data-testids and backward-compatible rendering", async () => {
    vi.spyOn(native, "systemOpenChannel").mockReturnValue("window");
    const openSpy = vi.spyOn(native, "openExternal").mockImplementation(() => {});
    const getState = vi.fn().mockResolvedValue(LEGACY_OPEN_STATE);
    const onTakeScreenshot = vi.fn().mockResolvedValue(LEGACY_OPEN_STATE);
    const onClose = vi.fn().mockResolvedValue({ ok: true });

    render(
      <BrowserPane
        visible
        getState={getState}
        onTakeScreenshot={onTakeScreenshot}
        onClose={onClose}
      />,
    );

    expect(await screen.findByTestId("browser-view")).toBeTruthy();
    expect(screen.getByTestId("browser-status").textContent).toBe("浏览中");
    expect(screen.getByTestId("browser-title").textContent).toBe("Example — Pricing");
    expect(screen.getByTestId("browser-url").textContent).toBe("https://example.com/pricing");
    expect(screen.getByTestId("browser-shot")).toBeTruthy();
    expect(screen.getByTestId("browser-last-action").textContent).toContain("browser_open_url");
    expect(screen.getByTestId("browser-shot-now")).toBeTruthy();
    expect(screen.getByTestId("browser-close")).toBeTruthy();
    expect(screen.getByTestId("browser-address")).toBeTruthy();
    expect(screen.getByTestId("browser-open-external")).toBeTruthy();
    expect(screen.getByTestId("browser-channel").textContent).toContain("标签页");

    fireEvent.click(screen.getByTestId("browser-shot-now"));
    await waitFor(() => expect(onTakeScreenshot).toHaveBeenCalledTimes(1));

    fireEvent.change(screen.getByTestId("browser-address"), {
      target: { value: "example.com/docs" },
    });
    fireEvent.click(screen.getByTestId("browser-open-external"));
    expect(openSpy).toHaveBeenCalledWith("https://example.com/docs");

    fireEvent.click(screen.getByTestId("browser-close"));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });

  it("preserves browser-copy-address when system open channel is unavailable", async () => {
    vi.spyOn(native, "systemOpenChannel").mockReturnValue("none");
    const writeText = vi.fn().mockResolvedValue(undefined);
    const prevClipboard = Object.getOwnPropertyDescriptor(navigator, "clipboard");
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    try {
      render(<BrowserPane visible getState={vi.fn().mockResolvedValue(LEGACY_OPEN_STATE)} />);
      await screen.findByTestId("browser-title");

      fireEvent.change(screen.getByTestId("browser-address"), {
        target: { value: "example.com/copy-me" },
      });
      fireEvent.click(screen.getByTestId("browser-copy-address"));
      await waitFor(() => expect(writeText).toHaveBeenCalledWith("https://example.com/copy-me"));
    } finally {
      if (prevClipboard) Object.defineProperty(navigator, "clipboard", prevClipboard);
      else Reflect.deleteProperty(navigator, "clipboard");
    }
  });

  it("renders SharedBrowserSession metadata and supports take-over, human navigation, hand-back, and pause/resume", async () => {
    vi.spyOn(native, "systemOpenChannel").mockReturnValue("window");
    let currentState: SharedBrowserState = { ...SHARED_AGENT_STATE };
    const getState = vi.fn(async () => ({ ...currentState }));
    const onTakeOver = vi.fn(async () => {
      currentState = {
        ...currentState,
        session_state: "human-driving",
        owner: "human",
        pending_approval_count: 0,
        voided_approvals: 2,
      };
      return { ok: true, state: { ...currentState }, voided_approvals: 2 };
    });
    const onNavigate = vi.fn(async (url: string) => {
      currentState = { ...currentState, url, title: "Target Page" };
      return { ok: true, state: { ...currentState } };
    });
    const onHandBack = vi.fn(async () => {
      currentState = { ...currentState, session_state: "agent-driving", owner: "agent" };
      return { ok: true, state: { ...currentState } };
    });
    const onPause = vi.fn(async () => {
      currentState = { ...currentState, session_state: "paused", owner: "" };
      return { ok: true, state: { ...currentState } };
    });
    const onResume = vi.fn(async () => {
      currentState = { ...currentState, session_state: "agent-driving", owner: "agent" };
      return { ok: true, state: { ...currentState } };
    });

    render(
      <BrowserPane
        visible
        getState={getState}
        onTakeOver={onTakeOver}
        onHandBack={onHandBack}
        onPause={onPause}
        onResume={onResume}
        onNavigate={onNavigate}
      />,
    );

    await screen.findByTestId("browser-takeover");
    expect(screen.getByTestId("browser-status").textContent).toContain("浏览中");
    expect(screen.getByTestId("browser-status").textContent).toContain("助手操控中");
    expect(screen.getByTestId("browser-surface-id").textContent).toBe("surf-01ab");
    expect(screen.getByTestId("browser-pending-approvals").textContent).toContain("2");
    expect(screen.getByTestId("browser-recent-events").textContent).toContain("共享浏览器会话已开");

    // Take over -> invokes onTakeOver and surfaces the stopped/voided notice.
    fireEvent.click(screen.getByTestId("browser-takeover"));
    await waitFor(() => expect(onTakeOver).toHaveBeenCalledTimes(1));
    const takeoverNotice = await screen.findByTestId("browser-takeover-notice");
    expect(takeoverNotice.textContent).toContain("助手已停手，待批动作已作废");
    expect(screen.getByTestId("browser-status").textContent).toContain("你正在接管");
    expect(screen.getByTestId("browser-voided-approvals").textContent).toContain("2");

    // In human-driving mode, invalid URLs are rejected and valid URLs call onNavigate directly.
    const input = screen.getByTestId("browser-address");
    fireEvent.change(input, { target: { value: "javascript:alert(1)" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.getByTestId("browser-address-error")).toBeTruthy();
    expect(onNavigate).not.toHaveBeenCalled();

    fireEvent.change(input, { target: { value: "example.com/checkout" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(onNavigate).toHaveBeenCalledWith("https://example.com/checkout"));
    expect(screen.getByTestId("browser-url").textContent).toBe("https://example.com/checkout");

    // Hand back -> invokes onHandBack and returns to agent-driving.
    fireEvent.click(screen.getByTestId("browser-handback"));
    await waitFor(() => expect(onHandBack).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId("browser-status").textContent).toContain("助手操控中");
    expect(screen.queryByTestId("browser-takeover-notice")).toBeNull();

    // Pause -> Resume cycle.
    fireEvent.click(screen.getByTestId("browser-pause"));
    await waitFor(() => expect(onPause).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId("browser-status").textContent).toContain("已暂停");
    expect(screen.getByTestId("browser-resume")).toBeTruthy();

    fireEvent.click(screen.getByTestId("browser-resume"));
    await waitFor(() => expect(onResume).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId("browser-status").textContent).toContain("助手操控中");
  });

  it("speeds up polling to 1.2s while agent-driving and pauses polling when hidden", async () => {
    const activeTimers = new Map<number, number>();
    let seq = 800000;
    const realSetInterval = window.setInterval.bind(window);
    const realClearInterval = window.clearInterval.bind(window);

    vi.spyOn(window, "setInterval").mockImplementation(((cb: TimerHandler, delay?: number, ...args: unknown[]) => {
      if (delay === 1200 || delay === 4000) {
        const id = ++seq;
        activeTimers.set(id, delay);
        return id;
      }
      return realSetInterval(cb, delay, ...args);
    }) as typeof window.setInterval);
    vi.spyOn(window, "clearInterval").mockImplementation((id) => {
      if (!activeTimers.delete(Number(id))) realClearInterval(id);
    });

    const getState = vi.fn().mockResolvedValue(SHARED_AGENT_STATE);
    const view = render(<BrowserPane visible getState={getState} />);

    // Once agent-driving state resolves, the active interval switches to 1200ms.
    await screen.findByTestId("browser-takeover");
    await waitFor(() => expect([...activeTimers.values()]).toEqual([1200]));

    // Hiding the pane clears the polling interval immediately.
    view.rerender(<BrowserPane visible={false} getState={getState} />);
    expect(activeTimers.size).toBe(0);

    // Re-showing with a legacy (non-agent-driving) payload polls at 4000ms.
    getState.mockResolvedValue(LEGACY_OPEN_STATE);
    view.rerender(<BrowserPane visible getState={getState} />);
    await waitFor(() => expect([...activeTimers.values()]).toEqual([4000]));
  });

  it("displays voided approval count from backend string[] voided_approvals in takeover banner and badge", async () => {
    vi.spyOn(native, "systemOpenChannel").mockReturnValue("window");
    let currentState: SharedBrowserState = {
      ...SHARED_AGENT_STATE,
      pending_approval_count: 2,
      voided_approvals: [],
    };
    const getState = vi.fn(async () => ({ ...currentState }));
    const onTakeOver = vi.fn(async () => {
      // Exact backend shape from runtime.py: no nested `state`, voided_approvals is string[].
      currentState = {
        ...currentState,
        session_state: "human-driving",
        owner: "human",
        pending_approval_count: 0,
        voided_approvals: ["act-1", "act-2"],
      };
      return {
        ok: true,
        session_state: "human-driving" as const,
        pending_approval_count: 0,
        voided_approvals: ["act-1", "act-2"],
      };
    });

    render(<BrowserPane visible getState={getState} onTakeOver={onTakeOver} />);
    await screen.findByTestId("browser-takeover");

    fireEvent.click(screen.getByTestId("browser-takeover"));
    await waitFor(() => expect(onTakeOver).toHaveBeenCalledTimes(1));

    const notice = await screen.findByTestId("browser-takeover-notice");
    expect(notice.textContent).toContain("共 2 项");
    const badge = screen.getByTestId("browser-voided-approvals");
    expect(badge.textContent).toContain("2");

    // Subsequent poll returning only string[] voided_approvals (no voided_approval_count) keeps count 2.
    fireEvent.click(screen.getByTestId("browser-refresh"));
    await waitFor(() => expect(getState).toHaveBeenCalledTimes(2));
    expect(screen.getByTestId("browser-voided-approvals").textContent).toContain("2");

    // Explicit voided_approval_count takes precedence when supplied by backend.
    currentState = {
      ...currentState,
      voided_approvals: ["act-1"],
      voided_approval_count: 3,
    };
    fireEvent.click(screen.getByTestId("browser-refresh"));
    await waitFor(() => expect(screen.getByTestId("browser-voided-approvals").textContent).toContain("3"));

    // Helper contract checks.
    expect(getVoidedApprovalCount({ voided_approval_count: 4, voided_approvals: ["act-1"] })).toBe(4);
    expect(getVoidedApprovalCount({ voided_approvals: ["act-1", "act-2"] })).toBe(2);
    expect(getVoidedApprovalCount({ voided_approvals: 5 })).toBe(5);
    expect(getVoidedApprovalCount({})).toBe(0);
    expect(getVoidedApprovalCount(null)).toBe(0);
    expect(getVoidedApprovalCount(undefined)).toBe(0);
  });
});
