import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { initI18n } from "../i18n";
import type { TurnCheckpoint } from "../api/turnCheckpoints";
import type { SessionInfo } from "../types";
import {
  CommandPalette,
  fuzzyScore,
  useCommandPaletteShortcut,
  type WorkspaceAutonomyMode,
} from "./CommandPalette";

initI18n();
afterEach(cleanup);

const SESSIONS: SessionInfo[] = [
  {
    session_id: "sess-1",
    title: "整理 Q4 复盘材料",
    workspace: "/Users/me/docs/q4-review",
    agent: "cowork",
    model: "openai:gpt-4.1",
    mode: "interactive",
    updated_at: "2026-11-30T00:00:00Z",
    messages: 4,
  },
  {
    session_id: "sess-2",
    title: "审阅合作协议条款",
    workspace: "/Users/me/legal/contracts",
    agent: "cowork",
    model: "anthropic:claude-sonnet-4",
    mode: "interactive",
    updated_at: "2026-11-29T23:00:00Z",
    messages: 2,
  },
  {
    session_id: "__internal_run",
    title: "internal",
    workspace: "/tmp",
    agent: "cowork",
    model: "openai:gpt-4.1",
    mode: "auto",
    updated_at: "2026-11-29T22:00:00Z",
    messages: 1,
  },
];

const CHECKPOINT: TurnCheckpoint = {
  turn_checkpoint_id: "chk-run-42",
  run: "run-42",
  session_id: "sess-1",
  turn_index: 3,
  created_at: 1_790_000_000,
  reverted_at: null,
  backup_checkpoint_id: null,
  file_count: 2,
  restorable: true,
  modified_files: [],
};

describe("fuzzyScore", () => {
  it("matches direct Chinese/English tokens and subsequences", () => {
    expect(fuzzyScore("设置", "打开设置 settings")).toBeGreaterThan(0);
    expect(fuzzyScore("rwnd", "rewind latest turn")).toBeGreaterThan(0);
    expect(fuzzyScore("回退", "回退最近一轮文件变更")).toBeGreaterThan(0);
    expect(fuzzyScore("不存在的词", "打开设置")).toBe(0);
  });
});

describe("CommandPalette", () => {
  it("renders all four grouped sections and executes actions via click or keyboard", () => {
    const onClose = vi.fn();
    const onNewTask = vi.fn();
    const onAttachJudgment = vi.fn();
    const onOpenWorkspace = vi.fn();
    const onRewindLatestTurn = vi.fn();
    const onSelectSession = vi.fn();
    const onSelectProject = vi.fn();
    const onChangeAutonomyMode = vi.fn();
    const onOpenSettings = vi.fn();

    render(
      <CommandPalette
        open
        onClose={onClose}
        sessions={SESSIONS}
        currentSessionId="sess-1"
        onSelectSession={onSelectSession}
        projects={[{ id: "proj-1", title: "旗舰发布项目", workspace: "/Users/me/flagship" }]}
        currentProjectId="proj-1"
        onSelectProject={onSelectProject}
        onNewTask={onNewTask}
        onAttachJudgment={onAttachJudgment}
        workspacePath="/Users/me/docs/q4-review"
        onOpenWorkspace={onOpenWorkspace}
        latestCheckpoint={CHECKPOINT}
        onRewindLatestTurn={onRewindLatestTurn}
        autonomyMode="interactive"
        onChangeAutonomyMode={onChangeAutonomyMode}
        onOpenSettings={onOpenSettings}
      />,
    );

    const dialog = screen.getByTestId("command-palette");
    expect(within(dialog).getByTestId("command-palette-group-actions")).toBeTruthy();
    expect(within(dialog).getByTestId("command-palette-group-switch")).toBeTruthy();
    expect(within(dialog).getByTestId("command-palette-group-autonomy")).toBeTruthy();
    expect(within(dialog).getByTestId("command-palette-group-settings")).toBeTruthy();

    // Internal __ sessions must never appear in the switch list.
    expect(screen.queryByTestId("cmdp-item-session:__internal_run")).toBeNull();
    expect(screen.getByTestId("cmdp-item-session:sess-1")).toBeTruthy();
    expect(screen.getByTestId("cmdp-item-project:proj-1")).toBeTruthy();

    // Active autonomy mode shows current badge.
    expect(screen.getByTestId("cmdp-item-autonomy:interactive").textContent).toContain("当前档");

    // Keyboard navigation: start at index 0 (new task), ArrowDown to index 1 (attach judgment), Enter runs it.
    fireEvent.keyDown(dialog, { key: "ArrowDown" });
    fireEvent.keyDown(dialog, { key: "Enter" });
    expect(onAttachJudgment).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);

    // Direct clicks trigger rewind, autonomy change, workspace open, project & session switch, settings.
    fireEvent.click(screen.getByTestId("cmdp-item-action:rewind-latest-turn"));
    expect(onRewindLatestTurn).toHaveBeenCalledWith(CHECKPOINT);

    fireEvent.click(screen.getByTestId("cmdp-item-autonomy:auto"));
    expect(onChangeAutonomyMode).toHaveBeenCalledWith("auto" as WorkspaceAutonomyMode);

    fireEvent.click(screen.getByTestId("cmdp-item-action:open-workspace"));
    expect(onOpenWorkspace).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("cmdp-item-project:proj-1"));
    expect(onSelectProject).toHaveBeenCalledWith("proj-1");

    fireEvent.click(screen.getByTestId("cmdp-item-session:sess-2"));
    expect(onSelectSession).toHaveBeenCalledWith("sess-2", "/Users/me/legal/contracts", "cowork");

    fireEvent.click(screen.getByTestId("cmdp-item-settings:open"));
    expect(onOpenSettings).toHaveBeenCalledTimes(1);
  });

  it("filters fuzzily across Chinese and English terms and shows empty state when unmatched", () => {
    const onRewind = vi.fn();
    render(
      <CommandPalette
        open
        onClose={vi.fn()}
        onNewTask={vi.fn()}
        latestCheckpoint={CHECKPOINT}
        onRewindLatestTurn={onRewind}
        onOpenSettings={vi.fn()}
      />,
    );

    const input = screen.getByTestId("command-palette-input");
    fireEvent.change(input, { target: { value: "rewind" } });
    expect(screen.getByTestId("cmdp-item-action:rewind-latest-turn")).toBeTruthy();
    expect(screen.queryByTestId("cmdp-item-settings:open")).toBeNull();

    // Enter executes the top filtered match immediately.
    fireEvent.keyDown(screen.getByTestId("command-palette"), { key: "Enter" });
    expect(onRewind).toHaveBeenCalledWith(CHECKPOINT);

    fireEvent.change(input, { target: { value: "完全不存在的指令xyz" } });
    expect(screen.getByTestId("command-palette-empty")).toBeTruthy();
  });

  it("disables rewind action honestly when no checkpoint exists, and closes on Escape / scrim", () => {
    const onClose = vi.fn();
    const onRewind = vi.fn();
    render(
      <CommandPalette
        open
        onClose={onClose}
        latestCheckpoint={null}
        onRewindLatestTurn={onRewind}
      />,
    );

    const rewindBtn = screen.getByTestId("cmdp-item-action:rewind-latest-turn") as HTMLButtonElement;
    expect(rewindBtn.disabled).toBe(true);
    fireEvent.click(rewindBtn);
    expect(onRewind).not.toHaveBeenCalled();

    fireEvent.keyDown(screen.getByTestId("command-palette"), { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("command-palette-scrim"));
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("useCommandPaletteShortcut toggles on Cmd+K and Ctrl+K", () => {
    const onToggle = vi.fn();
    function Harness() {
      useCommandPaletteShortcut(onToggle);
      return null;
    }
    render(<Harness />);
    fireEvent.keyDown(window, { key: "k", metaKey: true });
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    fireEvent.keyDown(window, { key: "k" }); // plain k ignored
    expect(onToggle).toHaveBeenCalledTimes(2);
  });
});
