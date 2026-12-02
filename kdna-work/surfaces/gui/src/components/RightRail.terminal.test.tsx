// 终端 as a right-rail view (step 18, D32) — the two states a user can actually meet.
//
//   · a window with NO pty (jsdom here, and every browser window in production) says
//     "这个窗口没有终端" and never draws a console that could not run anything;
//   · with the harness seam (`__KDNAWORK_TERMINAL__`) the REAL view mounts the REAL emulator
//     against an injected shell, and the status line states the shell and cwd the session
//     reported — the panel's facts come from the session, never from a hard-coded "zsh".
//
// What these cases deliberately do NOT prove: that a real shell runs. That is Rust's job
// (`src-tauri/tests/terminal_pty.rs`), because a jsdom page has no pty to talk to.
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { RightRail } from "./RightRail";
import i18n, { initI18n } from "../i18n";
import * as api from "../api";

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

const props = {
  active: true,
  sessionId: "S",
  refreshKey: 0,
  toolNames: [],
  todo: [],
  running: false,
  workspace: "/tmp/kdnawork-terminal-space",
  kdnaLoad: { state: "ready" as const, record: null },
  onToggleMaximized: () => {},
  onResizeWidth: () => {},
  onClosePanel: () => {},
};

// A fake pty with the shape of the real one: it spawns, records what was typed, and can push
// output back down the same subscription the Tauri events use.
function injectedShell() {
  const handlers: { onData?: (chunk: { session_id: string; data: string }) => void } = {};
  const api = {
    spawn: vi.fn(async (_opts: { cols: number; rows: number; cwd?: string }) => ({
      session_id: "T-1",
      // Deliberately NOT a shell name the UI could have hard-coded: if the panel ever printed
      // "zsh" of its own accord, this assertion would fail.
      shell: "/opt/kdna-gate/fake-shell",
      cwd: "/opt/kdna-gate/space",
      pid: 4242,
    })),
    write: vi.fn(async (_id: string, _data: string) => {}),
    resize: vi.fn(async (_id: string, _cols: number, _rows: number) => {}),
    kill: vi.fn(async (_id: string) => {}),
    subscribe: vi.fn((h: typeof handlers) => {
      handlers.onData = h.onData;
      return () => {};
    }),
  };
  return {
    api,
    push: (text: string) =>
      handlers.onData?.({ session_id: "T-1", data: btoa(text) }),
  };
}

beforeEach(async () => {
  await i18n.changeLanguage("zh");
  localStorage.clear();
  vi.mocked(api.getArtifacts).mockResolvedValue([]);
  vi.mocked(api.getBrowserState).mockResolvedValue({
    open: false,
    url: "",
    title: "",
    status: "closed",
    last_action: "",
    last_result: "",
    last_error: "",
    screenshot_data_url: "",
    updated_at: null,
    controls: [],
  });
});

// The panel loads the emulator ON DEMAND — xterm is the app's heaviest dependency and a user who
// never opens this tab should never pay for it. That import is genuinely unbounded on a loaded
// box: on the runner this file used to fail with `spawn` never called inside the default 1s
// `waitFor` budget, with the DOM still in 正在启动 and an empty `terminal-host` (i.e. the import
// had not even resolved). It is warmed here, once, so the cases below measure WIRING — that the
// panel asks the session for a shell at the emulator's real size and prints only the session's
// own facts — instead of measuring how fast a cold module graph loads under CI load. Nothing
// below is relaxed: every assertion, and the default `waitFor` budget, stays as it was.
beforeAll(async () => {
  await Promise.all([
    import("@xterm/xterm"),
    import("@xterm/addon-fit"),
    import("@xterm/xterm/css/xterm.css"),
  ]);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  delete (globalThis as any).__KDNAWORK_TERMINAL__;
});

async function openTerminalTab() {
  fireEvent.click(screen.getByTestId("rail-add-view"));
  fireEvent.click(screen.getByTestId("rail-add-terminal"));
}

describe("终端 in the side panel", () => {
  it("a window with no pty says so instead of drawing a console", async () => {
    render(<RightRail {...props} />);
    await openTerminalTab();
    const panel = await screen.findByTestId("terminal-unavailable");
    expect(panel.textContent).toContain("这个窗口没有终端");
    // Not the old "待接入" placeholder, and above all not a console that cannot run anything.
    expect(screen.queryByTestId("rail-view-placeholder-terminal")).toBeNull();
    expect(screen.queryByTestId("terminal-host")).toBeNull();
    expect(screen.queryByTestId("terminal-view")).toBeNull();
  });

  it("the injected seam drives the real view: session facts, output, and kill", async () => {
    const shell = injectedShell();
    (globalThis as any).__KDNAWORK_TERMINAL__ = shell.api;
    render(<RightRail {...props} />);
    await openTerminalTab();
    expect(await screen.findByTestId("terminal-view")).toBeTruthy();

    // The shell starts in the space the panel was handed, at the emulator's real size.
    await waitFor(() => expect(shell.api.spawn).toHaveBeenCalledTimes(1));
    const spawnArgs = shell.api.spawn.mock.calls[0][0];
    expect(spawnArgs.cwd).toBe("/tmp/kdnawork-terminal-space");
    expect(spawnArgs.cols).toBeGreaterThan(0);
    expect(spawnArgs.rows).toBeGreaterThan(0);

    // The two facts on screen are the session's, not ours.
    await waitFor(() =>
      expect(screen.getByTestId("terminal-shell").textContent).toBe("/opt/kdna-gate/fake-shell"),
    );
    expect(screen.getByTestId("terminal-cwd").textContent).toBe("/opt/kdna-gate/space");
    expect(screen.getByTestId("terminal-state").textContent).toContain("运行中");

    // A real emulator is mounted on the host (not a styled empty box): xterm draws its own tree.
    expect(document.querySelector('[data-testid="terminal-host"] .xterm')).toBeTruthy();
    // Output from the shell is handed to that emulator as bytes, and nothing throws on the way.
    shell.push("kdna-terminal-marker\r\n");

    expect(screen.getByTestId("terminal-notice").textContent).toContain("没有沙箱");
    expect(screen.getByTestId("terminal-notice").textContent).toContain(
      "不继承启动应用时的密钥类变量",
    );
    expect(screen.getByTestId("terminal-boundary").textContent).toContain("不写进仓库");
    expect(screen.getByTestId("terminal-boundary").textContent).toContain("系统终端口径");

    fireEvent.click(screen.getByTestId("terminal-kill"));
    await waitFor(() => expect(shell.api.kill).toHaveBeenCalledWith("T-1"));
  });

  it("closing the tab ends the session rather than leaving a shell behind", async () => {
    const shell = injectedShell();
    (globalThis as any).__KDNAWORK_TERMINAL__ = shell.api;
    render(<RightRail {...props} />);
    await openTerminalTab();
    // The claim is about a session that EXISTS, so wait for the panel to report the one it got
    // (the status line's own state) instead of racing the fetch: on the runner this case failed
    // because the tab was closed before `terminal_spawn` had answered, so there was no session
    // for the close to end.
    await waitFor(() => expect(screen.getByTestId("terminal-state").textContent).toContain("运行中"));
    expect(shell.api.kill).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("rail-tab-close-terminal"));
    await waitFor(() => expect(shell.api.kill).toHaveBeenCalledWith("T-1"));
  });

  it("a tab closed while the shell is still starting ends the session that arrives anyway", async () => {
    // The window between "the tab is open" and "the session answers" is real: the emulator import
    // and `terminal_spawn` are both async, so a person who opens 终端 and closes it again a moment
    // later closes it in exactly that window. The shell that then arrives has an owner — nobody —
    // so it must be ended, not left running where the panel can no longer reach it.
    const shell = injectedShell();
    let answer!: (spawned: Awaited<ReturnType<typeof shell.api.spawn>>) => void;
    const inFlight = new Promise<Awaited<ReturnType<typeof shell.api.spawn>>>((resolve) => {
      answer = resolve;
    });
    shell.api.spawn.mockImplementation(() => inFlight);
    (globalThis as any).__KDNAWORK_TERMINAL__ = shell.api;
    render(<RightRail {...props} />);
    await openTerminalTab();
    await waitFor(() => expect(shell.api.spawn).toHaveBeenCalledTimes(1)); // …still in flight

    fireEvent.click(screen.getByTestId("rail-tab-close-terminal"));
    answer({
      session_id: "T-late",
      shell: "/opt/kdna-gate/fake-shell",
      cwd: "/opt/kdna-gate/space",
      pid: 4243,
    });

    await waitFor(() => expect(shell.api.kill).toHaveBeenCalledWith("T-late"));
  });
});
