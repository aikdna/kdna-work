// 历史 (step 12 / D22, 2026-09-17) + 轮次 Checkpoint 回退.
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

vi.mock("../api/turnCheckpoints", () => ({
  listTurnCheckpoints: vi.fn(),
  previewTurnCheckpointRewind: vi.fn(),
  rewindTurnCheckpoint: vi.fn(),
}));

import {
  previewTurnCheckpointRewind,
  rewindTurnCheckpoint,
  type TurnCheckpoint,
} from "../api/turnCheckpoints";
import { TurnHistoryMenu, buildTurnIndex, type TurnEntry } from "./TurnHistoryMenu";
import { initI18n } from "../i18n";
import type { Item } from "../types";

initI18n();
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const user = (text: string, ts?: number): Item => ({ kind: "user", text, ts });
const assistant = (text: string, ts?: number): Item => ({ kind: "assistant", text, ts });
const tool = (name: string): Item => ({ kind: "tool", id: name, name, args: {}, status: "done" });

describe("buildTurnIndex", () => {
  it("is empty when nothing was asked — the header then draws no button", () => {
    expect(buildTurnIndex([])).toEqual([]);
    expect(buildTurnIndex([assistant("unsolicited")])).toEqual([]);
  });

  it("makes one turn per user message, anchored on that message's own index", () => {
    const items = [
      user("第一件事"), // 0
      tool("read_file"), // 1
      assistant("工具旁白"), // 2 — narration, not the answer
      assistant("这是第一条回答。"), // 3 — the answer
      user("第二件事"), // 4
      assistant("这是第二条回答。"), // 5
    ];
    const turns = buildTurnIndex(items);
    expect(turns.map((t) => t.itemIndex)).toEqual([0, 4]);
    expect(turns[0].answer).toBe("这是第一条回答。");
    expect(turns[1].answer).toBe("这是第二条回答。");
  });

  it("keeps the user's words verbatim and clamps only what is displayed", () => {
    const long = "要".repeat(400);
    const [turn] = buildTurnIndex([user(long)]);
    expect(turn.text.length).toBeLessThan(long.length);
    expect(turn.text.endsWith("…")).toBe(true);
    const [wrapped] = buildTurnIndex([user("第一行\n第二行")]);
    expect(wrapped.text).toBe("第一行 第二行");
  });

  it("leaves the answer empty (never a stand-in) when the turn has no reply yet", () => {
    const [turn] = buildTurnIndex([user("还没回答")]);
    expect(turn.answer).toBe("");
  });
});

describe("TurnHistoryMenu", () => {
  const turns: TurnEntry[] = [
    { itemIndex: 0, text: "把三份材料整理成一份可继续编辑的稿子", answer: "已经整理好了。", ts: 1_760_000_000 },
    { itemIndex: 4, text: "再补一段复盘", answer: "" },
  ];

  it("lists every turn and jumps to the item index it anchors on", () => {
    const onJump = vi.fn();
    const onClose = vi.fn();
    render(<TurnHistoryMenu turns={turns} onJump={onJump} onClose={onClose} />);
    expect(screen.getByTestId("turn-history").textContent).toContain("本会话历史");
    expect(screen.getByTestId("turn-history-row-0").textContent).toContain("第 1 轮");
    expect(screen.getByTestId("turn-history-row-4").textContent).toContain("第 2 轮");
    expect(screen.getByTestId("turn-history-row-4").textContent).toContain("还没有回答");
    fireEvent.click(screen.getByTestId("turn-history-row-4"));
    expect(onJump).toHaveBeenCalledWith(4);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("closes on Escape and on a click outside", () => {
    const onClose = vi.fn();
    render(<TurnHistoryMenu turns={turns} onJump={vi.fn()} onClose={onClose} />);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByTestId("turn-history-scrim"));
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("shows turn checkpoint file badge, previews dry-run with honest scope, and executes rewind", async () => {
    const checkpoint: TurnCheckpoint = {
      turn_checkpoint_id: "chk-turn-1",
      run: "turn-1",
      session_id: "sess-1",
      turn_index: 1,
      created_at: 1_760_000_010,
      reverted_at: null,
      backup_checkpoint_id: null,
      file_count: 2,
      restorable: true,
      modified_files: [
        {
          snapshot_id: "s1",
          path: "/Users/me/work/brief.md",
          bytes: 120,
          sha256: "abc",
          current_exists: true,
          current_bytes: 200,
          current_sha256: "def",
          will_change: true,
          is_dir: false,
          source: "write_file",
          at: 1_760_000_010,
          payload_available: true,
        },
      ],
    };

    vi.mocked(previewTurnCheckpointRewind).mockResolvedValue({
      ok: true,
      dry_run: true,
      turn_checkpoint_id: "chk-turn-1",
      turn_index: 1,
      can_rewind: true,
      files: [
        {
          snapshot_id: "s1",
          path: "/Users/me/work/brief.md",
          source: "write_file",
          reason: "pre-modification",
          at: 1_760_000_010,
          is_dir: false,
          bytes: 120,
          snapshot_bytes: 120,
          snapshot_sha256: "abc",
          current_exists: true,
          current_bytes: 200,
          current_sha256: "def",
          bytes_delta: -80,
          payload_available: true,
          will_change: true,
          action: "restore",
          issue: "",
        },
      ],
      summary: {
        total_files: 1,
        will_restore: 1,
        already_matching: 0,
        blocked: 0,
        total_snapshot_bytes: 120,
        total_current_bytes: 200,
      },
      scope_notice: "仅覆盖经 KDNA Work 文件工具执行的修改，不覆盖外部终端修改。",
    });
    vi.mocked(rewindTurnCheckpoint).mockResolvedValue({
      ok: true,
      dry_run: false,
      turn_checkpoint_id: "chk-turn-1",
      reverted_at: 1_760_000_500,
      backup_checkpoint_id: "chk-rewind-backup-1",
      summary: { restored_count: 1, backup_count: 1, total_restored_bytes: 120 },
      scope_notice: "仅覆盖经 KDNA Work 文件工具执行的修改，不覆盖外部终端修改。",
    });

    const onRewindComplete = vi.fn();
    render(
      <TurnHistoryMenu
        turns={turns}
        onJump={vi.fn()}
        onClose={vi.fn()}
        checkpoints={[checkpoint]}
        onRewindComplete={onRewindComplete}
      />,
    );

    expect(screen.getByTestId("turn-checkpoint-badge-chk-turn-1").textContent).toContain("2 个文件改动");
    fireEvent.click(screen.getByTestId("turn-history-rewind-chk-turn-1"));

    const previewBox = await screen.findByTestId("turn-rewind-preview");
    expect(previewBox.textContent).toContain("brief.md");
    expect(screen.getByTestId("turn-rewind-scope-notice").textContent).toContain("外部终端");

    fireEvent.click(screen.getByTestId("turn-rewind-confirm"));
    await waitFor(() => expect(rewindTurnCheckpoint).toHaveBeenCalledWith("chk-turn-1"));
    expect(onRewindComplete).toHaveBeenCalledTimes(1);
    expect((await screen.findByTestId("turn-rewind-feedback")).textContent).toContain("反向保护快照");
  });
});
