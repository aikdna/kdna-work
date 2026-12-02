// Settings ▸ 通用 — the recovery block (Track G · G2 + 轮次 Checkpoint 回退).
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

vi.mock("../api", () => ({
  getRecoveryStatus: vi.fn(),
  restoreRecoveryTrash: vi.fn(),
  restoreRecoverySnapshot: vi.fn(),
}));
vi.mock("../api/turnCheckpoints", () => ({
  listTurnCheckpoints: vi.fn(),
  previewTurnCheckpointRewind: vi.fn(),
  rewindTurnCheckpoint: vi.fn(),
}));
vi.mock("./LegacyArchiveSection", () => ({ LegacyArchiveSection: () => null }));

import { getRecoveryStatus, restoreRecoverySnapshot, restoreRecoveryTrash } from "../api";
import {
  listTurnCheckpoints,
  previewTurnCheckpointRewind,
  rewindTurnCheckpoint,
} from "../api/turnCheckpoints";
import { initI18n } from "../i18n";
import { RecoverySection } from "./RecoverySection";

initI18n(); // zh default — the product's primary voice

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(listTurnCheckpoints).mockResolvedValue({
    ok: true,
    session_id: "",
    checkpoints: [],
    total: 0,
    truncated: 0,
    scope_notice: "",
  });
});

afterEach(cleanup);

const STATUS = {
  entries: {
    trash: [
      {
        id: "t1",
        kind: "trash",
        path: "/Users/someone/notes/a.md",
        bytes: 12,
        at: 1_790_000_000,
        reason: "delete",
        dst: "/state/payloads/secret",
      },
      { id: "t2", kind: "trash", path: "/Users/someone/notes/b.md", bytes: 3, at: 1_790_000_100 },
    ],
    snapshots: [
      { id: "s1", kind: "snapshot", path: "/Users/someone/notes/c.md", bytes: 7, at: 1_790_000_200 },
    ],
    truncated: { trash: 3, snapshots: 0 },
  },
  trash_never_auto_pruned: true,
};

describe("RecoverySection", () => {
  it.each([
    { language: "zh", label: "恢复前保存的版本" },
    { language: "en", label: "Version saved before restoring" },
  ])("identifies the outgoing version in $language", async ({ language, label }) => {
    const read = vi.mocked(getRecoveryStatus);
    const original = STATUS.entries.snapshots[0];
    read.mockResolvedValue({
      ...STATUS,
      entries: {
        ...STATUS.entries,
        snapshots: [
          { ...original, id: "s2", reason: "pre-restore" },
          original,
        ],
      },
    } as Awaited<ReturnType<typeof getRecoveryStatus>>);
    await initI18n().changeLanguage(language);
    try {
      render(<RecoverySection />);
      const saved = await screen.findByText(new RegExp(label));
      expect(saved.textContent).toContain(original.path);
      expect(screen.queryByText(/pre-restore/)).toBeNull();
    } finally {
      cleanup();
      await initI18n().changeLanguage("zh");
    }
  });

  it("renders exactly the rows the interface returned, and says how many are hidden", async () => {
    (getRecoveryStatus as unknown as { mockResolvedValue: (v: unknown) => void }).mockResolvedValue(
      STATUS,
    );

    render(<RecoverySection />);

    await waitFor(() => expect(screen.getAllByText("放回").length).toBe(3));
    expect(screen.getByText(/a\.md/)).toBeTruthy();
    expect(screen.getByText("还有 3 条未列出。")).toBeTruthy();
    expect(screen.queryByText(/payloads/)).toBeNull();
  });

  it("gives a way back when the first read fails, and takes it", async () => {
    const read = getRecoveryStatus as unknown as {
      mockRejectedValue: (v: unknown) => void;
      mockResolvedValue: (v: unknown) => void;
    };
    read.mockRejectedValue(new Error("no answer"));

    render(<RecoverySection />);

    expect(await screen.findByText(/读不到可恢复的内容/)).toBeTruthy();
    const retry = screen.getByRole("button", { name: "重试" });

    read.mockResolvedValue(STATUS);
    fireEvent.click(retry);

    await waitFor(() => expect(screen.getAllByText("放回").length).toBe(3));
    expect(screen.queryByText(/读不到可恢复的内容/)).toBeNull();
  });

  it("puts one row back through its own route, then re-reads", async () => {
    const read = getRecoveryStatus as unknown as { mockResolvedValue: (v: unknown) => void };
    const trashBack = restoreRecoveryTrash as unknown as {
      mockResolvedValue: (v: unknown) => void;
      mock: { calls: unknown[][] };
    };
    const snapBack = restoreRecoverySnapshot as unknown as { mock: { calls: unknown[][] } };
    read.mockResolvedValue(STATUS);
    trashBack.mockResolvedValue({ ok: true });

    render(<RecoverySection />);

    const buttons = await screen.findAllByText("放回");
    fireEvent.click(buttons[0]);

    await waitFor(() => expect(trashBack.mock.calls.length).toBe(1));
    expect(trashBack.mock.calls[0][0]).toBe("t1");
    expect(snapBack.mock.calls.length).toBe(0);
    await waitFor(() =>
      expect((getRecoveryStatus as unknown as { mock: { calls: unknown[][] } }).mock.calls.length).toBeGreaterThanOrEqual(2),
    );
  });

  it("says the put-back is in flight on that row, and only that row", async () => {
    const read = getRecoveryStatus as unknown as { mockResolvedValue: (v: unknown) => void };
    const trashBack = restoreRecoveryTrash as unknown as { mockReturnValue: (v: unknown) => void };
    read.mockResolvedValue(STATUS);
    let release: (v: unknown) => void = () => {};
    trashBack.mockReturnValue(
      new Promise((resolve) => {
        release = resolve;
      }),
    );

    render(<RecoverySection />);

    const buttons = await screen.findAllByText("放回");
    expect(buttons.length).toBe(3);
    fireEvent.click(buttons[0]);

    await waitFor(() => expect(screen.getByText("放回中…")).toBeTruthy());
    expect((screen.getByText("放回中…") as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getAllByText("放回").length).toBe(2);

    release({ ok: true });
    await waitFor(() => expect(screen.queryByText("放回中…")).toBeNull());
    expect(screen.getAllByText("放回").length).toBe(3);
  });

  it("renders turn-level checkpoints with dry-run preview, honest scope disclosure, and rewind", async () => {
    vi.mocked(getRecoveryStatus).mockResolvedValue(STATUS as Awaited<ReturnType<typeof getRecoveryStatus>>);
    vi.mocked(listTurnCheckpoints).mockResolvedValue({
      ok: true,
      session_id: "",
      checkpoints: [
        {
          turn_checkpoint_id: "chk-r1",
          run: "r1",
          session_id: "sess-1",
          turn_index: 2,
          created_at: 1_790_000_300,
          reverted_at: null,
          backup_checkpoint_id: null,
          file_count: 2,
          restorable: true,
          modified_files: [
            {
              snapshot_id: "s1",
              path: "/Users/someone/notes/c.md",
              bytes: 7,
              sha256: "aaa",
              current_exists: true,
              current_bytes: 20,
              current_sha256: "bbb",
              will_change: true,
              is_dir: false,
              source: "write_file",
              at: 1_790_000_300,
              payload_available: true,
            },
          ],
        },
      ],
      total: 1,
      truncated: 0,
      scope_notice: "仅覆盖经 KDNA Work 文件工具改动的快照，不覆盖外部终端修改。",
    });
    vi.mocked(previewTurnCheckpointRewind).mockResolvedValue({
      ok: true,
      dry_run: true,
      turn_checkpoint_id: "chk-r1",
      turn_index: 2,
      can_rewind: true,
      files: [
        {
          snapshot_id: "s1",
          path: "/Users/someone/notes/c.md",
          source: "write_file",
          reason: "pre-modification",
          at: 1_790_000_300,
          is_dir: false,
          bytes: 7,
          snapshot_bytes: 7,
          snapshot_sha256: "aaa",
          current_exists: true,
          current_bytes: 20,
          current_sha256: "bbb",
          bytes_delta: -13,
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
        total_snapshot_bytes: 7,
        total_current_bytes: 20,
      },
      scope_notice: "仅覆盖经 KDNA Work 文件工具改动的快照，不覆盖外部终端修改。",
    });
    vi.mocked(rewindTurnCheckpoint).mockResolvedValue({
      ok: true,
      dry_run: false,
      turn_checkpoint_id: "chk-r1",
      reverted_at: 1_790_000_400,
      summary: { restored_count: 1, backup_count: 1, total_restored_bytes: 7 },
      scope_notice: "仅覆盖经 KDNA Work 文件工具改动的快照，不覆盖外部终端修改。",
    });

    render(<RecoverySection />);

    const block = await screen.findByTestId("recovery-turn-checkpoints");
    expect(block.textContent).toContain("第 2 轮");
    expect(block.textContent).toContain("2 个文件改动");
    expect(screen.getByTestId("recovery-turn-scope").textContent).toContain("外部终端");

    fireEvent.click(screen.getByTestId("recovery-checkpoint-preview-chk-r1"));
    const previewPanel = await screen.findByTestId("recovery-checkpoint-preview-panel");
    expect(previewPanel.textContent).toContain("/Users/someone/notes/c.md");

    fireEvent.click(screen.getByTestId("recovery-checkpoint-confirm"));
    await waitFor(() => expect(rewindTurnCheckpoint).toHaveBeenCalledWith("chk-r1"));
    expect((await screen.findByTestId("recovery-checkpoint-note")).textContent).toContain("反向保护快照");
  });
});
