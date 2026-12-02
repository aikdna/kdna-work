import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import { getSessionChanges, type TurnChangesResponse } from "../api/turnChanges";
import { TurnChangesPanel, type TurnChangesApi } from "./TurnChangesPanel";

initI18n();

function makeLastTurnResponse(overrides: Partial<TurnChangesResponse> = {}): TurnChangesResponse {
  return {
    ok: true,
    scope: "last_turn",
    session_id: "sess-1",
    turn_checkpoint_id: "cp-turn-4",
    turn_index: 4,
    can_restore: true,
    can_restore_conversation: true,
    truncated: false,
    files: [
      {
        path: "src/report.md",
        change_kind: "modified",
        added_lines: 1,
        removed_lines: 1,
        unified_diff: [
          "--- a/src/report.md",
          "+++ b/src/report.md",
          "@@ -1,2 +1,2 @@",
          " # Summary",
          "-Old metric: 10%",
          "+New metric: 18%",
        ].join("\n"),
      },
      {
        path: "deliverables/q3-budget.xlsx",
        change_kind: "added",
        is_binary: true,
        bytes_before: 0,
        bytes_after: 24576,
      },
      {
        path: "old-draft.txt",
        change_kind: "deleted",
        truncated: true,
        added_lines: 0,
        removed_lines: 42,
      },
    ],
    ...overrides,
  };
}

function makeMockApi(overrides: Partial<TurnChangesApi> = {}): TurnChangesApi {
  return {
    getSessionChanges: vi.fn(async (_sid, scope) =>
      scope === "session"
        ? makeLastTurnResponse({
            scope: "session",
            files: [
              ...makeLastTurnResponse().files,
              { path: "notes/extra.md", change_kind: "added", added_lines: 3, removed_lines: 0 },
            ],
          })
        : makeLastTurnResponse(),
    ),
    getTurnCheckpointDiff: vi.fn(async () => makeLastTurnResponse()),
    rewindTurnCheckpoint: vi.fn(async (checkpointId, opts) => ({
      ok: true,
      turn_checkpoint_id: checkpointId,
      restore_mode: opts?.restoreMode ?? "files_only",
      scope_notice: "",
    })),
    ...overrides,
  };
}

describe("TurnChangesPanel", () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    await i18n.changeLanguage("zh");
  });

  afterEach(() => {
    cleanup();
  });

  it("renders +, M, - files, binary & truncated badges, and expands TextDiffView", async () => {
    const api = makeMockApi();
    render(<TurnChangesPanel sessionId="sess-1" api={api} />);

    await screen.findByTestId("turn-change-file-src/report.md");
    expect(screen.getByTestId("turn-change-binary-deliverables/q3-budget.xlsx")).toBeTruthy();
    expect(screen.getByTestId("turn-change-truncated-old-draft.txt")).toBeTruthy();

    // Expand modified text file -> renders reused TextDiffView
    fireEvent.click(screen.getByTestId("turn-change-toggle-src/report.md"));
    expect(await screen.findByTestId("text-diff-view")).toBeTruthy();
    expect(screen.getByText("New metric: 18%")).toBeTruthy();

    // Switch scope to session changes
    fireEvent.click(screen.getByTestId("turn-changes-tab-session"));
    await screen.findByTestId("turn-change-file-notes/extra.md");
    expect(api.getSessionChanges).toHaveBeenCalledWith("sess-1", "session");
  });

  it("shows honest scan truncation banner when backend reports truncated: true", async () => {
    const api = makeMockApi({
      getSessionChanges: vi.fn(async () => makeLastTurnResponse({ truncated: true })),
    });
    render(<TurnChangesPanel sessionId="sess-1" api={api} />);

    expect(await screen.findByTestId("turn-changes-truncated-banner")).toBeTruthy();
  });

  it("supports dual-mode restore confirmation for files_only and files_and_conversation", async () => {
    const api = makeMockApi();
    const onRestored = vi.fn();
    render(<TurnChangesPanel sessionId="sess-1" api={api} onRestored={onRestored} />);

    await screen.findByTestId("turn-changes-restore-files-only");

    // Mode 1: files_only
    fireEvent.click(screen.getByTestId("turn-changes-restore-files-only"));
    expect(screen.getByTestId("turn-changes-restore-confirm")).toBeTruthy();
    fireEvent.click(screen.getByTestId("turn-changes-restore-confirm-btn"));

    await waitFor(() =>
      expect(api.rewindTurnCheckpoint).toHaveBeenCalledWith("cp-turn-4", {
        restoreMode: "files_only",
        dryRun: false,
      }),
    );
    expect(onRestored).toHaveBeenCalledWith(expect.objectContaining({ ok: true }), "files_only");

    // Mode 2: files_and_conversation
    fireEvent.click(screen.getByTestId("turn-changes-restore-both"));
    fireEvent.click(screen.getByTestId("turn-changes-restore-confirm-btn"));

    await waitFor(() =>
      expect(api.rewindTurnCheckpoint).toHaveBeenCalledWith("cp-turn-4", {
        restoreMode: "files_and_conversation",
        dryRun: false,
      }),
    );
    expect(onRestored).toHaveBeenCalledWith(
      expect.objectContaining({ ok: true }),
      "files_and_conversation",
    );
  });

  it("disables files_and_conversation restore while session is running", async () => {
    const api = makeMockApi();
    render(<TurnChangesPanel sessionId="sess-1" sessionRunning={true} api={api} />);

    const bothBtn = (await screen.findByTestId(
      "turn-changes-restore-both",
    )) as HTMLButtonElement;
    expect(bothBtn.disabled).toBe(true);
  });

  it("hides restore bar when backend reports can_restore: false", async () => {
    const api = makeMockApi({
      getSessionChanges: vi.fn(async () => makeLastTurnResponse({ can_restore: false })),
    });
    render(<TurnChangesPanel sessionId="sess-1" api={api} />);

    await screen.findByTestId("turn-change-file-src/report.md");
    expect(screen.queryByTestId("turn-changes-restore-bar")).toBeNull();
    expect(screen.getByTestId("turn-changes-not-restorable-hint")).toBeTruthy();
  });

  it("hides single-turn restore bar on scope=session tab and offers honest switch to last_turn", async () => {
    const api = makeMockApi();
    render(<TurnChangesPanel sessionId="sess-1" api={api} />);

    await screen.findByTestId("turn-changes-restore-bar");

    fireEvent.click(screen.getByTestId("turn-changes-tab-session"));
    await screen.findByTestId("turn-change-file-notes/extra.md");
    expect(screen.queryByTestId("turn-changes-restore-bar")).toBeNull();
    expect(screen.getByTestId("turn-changes-session-restore-hint")).toBeTruthy();

    fireEvent.click(screen.getByTestId("turn-changes-switch-to-last-turn"));
    expect(await screen.findByTestId("turn-changes-restore-bar")).toBeTruthy();
  });

  it("maps machine truncation enums (max_files, max_scan_ms, max_bytes) to localized human copy", async () => {
    for (const reason of ["max_files", "max_scan_ms", "max_bytes"] as const) {
      const api = makeMockApi({
        getSessionChanges: vi.fn(async () =>
          makeLastTurnResponse({ truncated: true, truncated_reason: reason }),
        ),
      });
      render(<TurnChangesPanel sessionId="sess-1" api={api} />);
      const banner = await screen.findByTestId("turn-changes-truncated-banner");
      expect(banner.textContent || "").not.toContain(reason);
      expect((banner.textContent || "").length).toBeGreaterThan(8);
      cleanup();
    }
  });

  it("getSessionChanges honors backend can_restore: false and never claims restorable on session scope", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const s = String(url);
        if (s.includes("scope=session")) {
          return {
            ok: true,
            status: 200,
            text: async () =>
              JSON.stringify({
                ok: true,
                scope: "session",
                turn_checkpoint_id: "cp-9",
                files: [{ path: "a.txt", change_kind: "modified" }],
              }),
          } as Response;
        }
        return {
          ok: true,
          status: 200,
          text: async () =>
            JSON.stringify({
              ok: true,
              scope: "last_turn",
              turn_checkpoint_id: "cp-9",
              can_restore: false,
              files: [{ path: "a.txt", change_kind: "modified" }],
            }),
        } as Response;
      }),
    );
    try {
      const lastTurn = await getSessionChanges("sess-1", "last_turn");
      expect(lastTurn.can_restore).toBe(false);

      const session = await getSessionChanges("sess-1", "session");
      expect(session.can_restore).toBe(false);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("only claims conversation was rewound when backend confirms conversation_truncated: true", async () => {
    // Case 1: mode is files_and_conversation, but backend reports conversation_truncated: false
    const apiNotTruncated = makeMockApi({
      rewindTurnCheckpoint: vi.fn(async (checkpointId) => ({
        ok: true,
        turn_checkpoint_id: checkpointId,
        restore_mode: "files_and_conversation" as const,
        conversation_truncated: false,
        scope_notice: "",
      })),
    });
    render(<TurnChangesPanel sessionId="sess-1" api={apiNotTruncated} />);
    await screen.findByTestId("turn-changes-restore-both");
    fireEvent.click(screen.getByTestId("turn-changes-restore-both"));
    fireEvent.click(screen.getByTestId("turn-changes-restore-confirm-btn"));

    const noticeFalse = await screen.findByTestId("turn-changes-restore-notice");
    expect(noticeFalse.textContent || "").toContain("对话记录保持不变");
    expect(noticeFalse.textContent || "").not.toContain("对话回退");

    cleanup();

    // Case 2: mode is files_and_conversation and backend reports conversation_truncated: true
    const apiTruncated = makeMockApi({
      rewindTurnCheckpoint: vi.fn(async (checkpointId) => ({
        ok: true,
        turn_checkpoint_id: checkpointId,
        restore_mode: "files_and_conversation" as const,
        conversation_truncated: true,
        scope_notice: "",
      })),
    });
    render(<TurnChangesPanel sessionId="sess-1" api={apiTruncated} />);
    await screen.findByTestId("turn-changes-restore-both");
    fireEvent.click(screen.getByTestId("turn-changes-restore-both"));
    fireEvent.click(screen.getByTestId("turn-changes-restore-confirm-btn"));

    const noticeTrue = await screen.findByTestId("turn-changes-restore-notice");
    expect(noticeTrue.textContent || "").toContain("将对话回退至本轮之前");
  });
});
