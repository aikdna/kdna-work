import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import type { TaskWorktreeRecord } from "../api/projectWorktrees";
import { TaskWorktreePanel, type TaskWorktreeApi } from "./TaskWorktreePanel";

initI18n();

const SAMPLE_WORKTREE: TaskWorktreeRecord = {
  task_id: "task-alpha",
  main_workspace: "/repo/main",
  path: "/repo/.main-worktrees/task-alpha",
  branch: "kdna/task-alpha",
  base_commit: "a1b2c3d4e5f67890",
  state: "ready",
  dirty: false,
};

function makeMockApi(overrides: Partial<TaskWorktreeApi> = {}): TaskWorktreeApi {
  return {
    listWorktrees: vi.fn(async () => ({ ok: true, worktrees: [] })),
    createWorktree: vi.fn(async () => ({ ok: true, worktree: SAMPLE_WORKTREE })),
    getDiff: vi.fn(async () => ({
      ok: true,
      task_id: "task-alpha",
      branch: "kdna/task-alpha",
      base_commit: "a1b2c3d4e5f67890",
      files: [
        {
          path: "src/feature.ts",
          change_kind: "modified" as const,
          added_lines: 2,
          removed_lines: 1,
          unified_diff: [
            "--- a/src/feature.ts",
            "+++ b/src/feature.ts",
            "@@ -1,2 +1,3 @@",
            "-export const v = 1;",
            "+export const v = 2;",
            "+export const ready = true;",
          ].join("\n"),
        },
      ],
    })),
    mergePreview: vi.fn(async () => ({
      ok: true,
      can_merge: false,
      has_conflicts: true,
      conflicts: ["src/feature.ts", "README.md"],
    })),
    forkWorktree: vi.fn(async () => ({
      ok: true,
      worktree: { ...SAMPLE_WORKTREE, forked_at_commit: "998877665544" },
      commit: "998877665544",
    })),
    rollbackWorktree: vi.fn(async () => ({
      ok: true,
      worktree: { ...SAMPLE_WORKTREE, state: "rolled_back" as const },
    })),
    deleteWorktree: vi.fn(async () => ({
      ok: true,
      worktree: { ...SAMPLE_WORKTREE, state: "removed" as const },
    })),
    ...overrides,
  };
}

describe("TaskWorktreePanel", () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    await i18n.changeLanguage("zh");
  });

  afterEach(() => {
    cleanup();
  });

  it("creates an isolated worktree branch with one click when none is active", async () => {
    const api = makeMockApi();
    const onWorktreeChange = vi.fn();

    render(
      <TaskWorktreePanel
        projectId="proj-1"
        taskId="task-alpha"
        api={api}
        onWorktreeChange={onWorktreeChange}
      />,
    );

    const createBtn = await screen.findByTestId("worktree-create-btn");
    fireEvent.click(createBtn);

    await waitFor(() => expect(api.createWorktree).toHaveBeenCalledWith("proj-1", "task-alpha"));
    expect(await screen.findByTestId("worktree-branch")).toBeTruthy();
    expect(screen.getByTestId("worktree-branch").textContent).toBe("kdna/task-alpha");
    expect(screen.getByTestId("worktree-base-commit").textContent).toBe("a1b2c3d4");
    expect(onWorktreeChange).toHaveBeenCalledWith(SAMPLE_WORKTREE);
  });

  it("renders relative-to-base diff via TextDiffView and read-only merge preview conflict list", async () => {
    const api = makeMockApi();
    render(
      <TaskWorktreePanel
        projectId="proj-1"
        taskId="task-alpha"
        initialWorktree={SAMPLE_WORKTREE}
        api={api}
      />,
    );

    // View diff vs base
    fireEvent.click(screen.getByTestId("worktree-diff-btn"));
    expect(await screen.findByTestId("text-diff-view")).toBeTruthy();
    expect(screen.getByText("export const ready = true;")).toBeTruthy();

    // Read-only merge preview showing conflicts
    fireEvent.click(screen.getByTestId("worktree-merge-preview-btn"));
    const conflicts = await screen.findByTestId("worktree-conflict-list");
    expect(conflicts.textContent).toContain("src/feature.ts");
    expect(conflicts.textContent).toContain("README.md");
  });

  it("supports safe merge (fork) and handles dirty worktree deletion refusal with explicit force option", async () => {
    const deleteMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: false,
        dirty: true,
        code: "worktree_dirty",
        error: "隔离区存在未提交改动，已拒绝删除",
      })
      .mockResolvedValueOnce({
        ok: true,
        worktree: { ...SAMPLE_WORKTREE, state: "removed" },
      });

    const api = makeMockApi({ deleteWorktree: deleteMock });
    render(
      <TaskWorktreePanel
        projectId="proj-1"
        taskId="task-alpha"
        initialWorktree={SAMPLE_WORKTREE}
        api={api}
      />,
    );

    // Safe merge (fork)
    fireEvent.click(screen.getByTestId("worktree-fork-btn"));
    fireEvent.click(screen.getByTestId("worktree-confirm-execute"));
    await waitFor(() => expect(api.forkWorktree).toHaveBeenCalledWith("proj-1", "task-alpha"));
    expect(await screen.findByTestId("worktree-status")).toBeTruthy();

    // Discard -> dirty refusal -> force confirm
    fireEvent.click(screen.getByTestId("worktree-delete-btn"));
    fireEvent.click(screen.getByTestId("worktree-confirm-execute"));
    expect(await screen.findByTestId("worktree-error")).toBeTruthy();
    expect(deleteMock).toHaveBeenCalledWith("proj-1", "task-alpha", { force: false });

    // Confirm force delete
    fireEvent.click(screen.getByTestId("worktree-confirm-execute"));
    await waitFor(() =>
      expect(deleteMock).toHaveBeenCalledWith("proj-1", "task-alpha", { force: true }),
    );
    expect(await screen.findByTestId("worktree-create-btn")).toBeTruthy();
  });

  it("labels fork honestly as committing in worktree in both zh and en (never Safe merge / 安全合回)", async () => {
    const api = makeMockApi();
    const { container } = render(
      <TaskWorktreePanel
        projectId="proj-1"
        taskId="task-alpha"
        initialWorktree={SAMPLE_WORKTREE}
        api={api}
      />,
    );

    const forkBtn = screen.getByTestId("worktree-fork-btn");
    expect(forkBtn.textContent).toBe("在隔离分支提交");
    expect(container.textContent || "").not.toContain("安全合回");

    fireEvent.click(forkBtn);
    const confirmBox = screen.getByTestId("worktree-confirm-box");
    expect(confirmBox.textContent || "").toContain("隔离分支");
    expect(confirmBox.textContent || "").not.toContain("安全合回");

    fireEvent.click(screen.getByTestId("worktree-confirm-execute"));
    const status = await screen.findByTestId("worktree-status");
    expect(status.textContent || "").toContain("已在隔离分支提交");
    expect(status.textContent || "").not.toContain("安全合回");

    cleanup();
    await i18n.changeLanguage("en");
    const enView = render(
      <TaskWorktreePanel
        projectId="proj-1"
        taskId="task-alpha"
        initialWorktree={SAMPLE_WORKTREE}
        api={makeMockApi()}
      />,
    );
    expect(screen.getByTestId("worktree-fork-btn").textContent).toBe("Commit in worktree");
    expect(enView.container.textContent || "").not.toContain("Safe merge");
  });
});
