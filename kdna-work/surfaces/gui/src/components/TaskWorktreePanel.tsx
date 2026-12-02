import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  createTaskWorktree,
  deleteTaskWorktree,
  forkTaskWorktree,
  getTaskWorktreeDiff,
  listProjectWorktrees,
  previewTaskWorktreeMerge,
  rollbackTaskWorktree,
  worktreeDiffToDeliverableDiff,
  type ProjectWorktreeListResponse,
  type TaskWorktreeRecord,
  type WorktreeActionResponse,
  type WorktreeDiffResponse,
  type WorktreeMergePreviewResponse,
  type WorktreeState,
} from "../api/projectWorktrees";
import { Icon } from "./Icon";
import { TextDiffView } from "./TextDiffView";
import "./TaskWorktreePanel.css";

export type WorktreeTranslateFn = (key: string, opts?: Record<string, unknown>) => string;

export interface TaskWorktreeApi {
  listWorktrees: (projectId: string) => Promise<ProjectWorktreeListResponse>;
  createWorktree: (
    projectId: string,
    taskId: string,
    opts?: { branch?: string },
  ) => Promise<WorktreeActionResponse>;
  getDiff: (projectId: string, taskId: string) => Promise<WorktreeDiffResponse>;
  mergePreview: (projectId: string, taskId: string) => Promise<WorktreeMergePreviewResponse>;
  forkWorktree: (
    projectId: string,
    taskId: string,
    opts?: { commitMessage?: string; targetBranch?: string },
  ) => Promise<WorktreeActionResponse>;
  rollbackWorktree: (projectId: string, taskId: string) => Promise<WorktreeActionResponse>;
  deleteWorktree: (
    projectId: string,
    taskId: string,
    opts?: { force?: boolean },
  ) => Promise<WorktreeActionResponse>;
}

export interface TaskWorktreePanelProps {
  projectId: string;
  taskId: string;
  taskTitle?: string;
  initialWorktree?: TaskWorktreeRecord | null;
  api?: Partial<TaskWorktreeApi>;
  onWorktreeChange?: (worktree: TaskWorktreeRecord | null) => void;
  t?: WorktreeTranslateFn;
  className?: string;
}

type ConfirmAction = "fork" | "rollback" | "delete" | "force_delete";

function interpolate(template: string, vars?: Record<string, string | number>): string {
  if (!vars) return template;
  return template.replace(/\{\{(\w+)\}\}/g, (match, key) =>
    key in vars ? String(vars[key]) : match,
  );
}

const DEFAULT_API: TaskWorktreeApi = {
  listWorktrees: listProjectWorktrees,
  createWorktree: createTaskWorktree,
  getDiff: getTaskWorktreeDiff,
  mergePreview: previewTaskWorktreeMerge,
  forkWorktree: forkTaskWorktree,
  rollbackWorktree: rollbackTaskWorktree,
  deleteWorktree: deleteTaskWorktree,
};

export function TaskWorktreePanel({
  projectId,
  taskId,
  taskTitle,
  initialWorktree,
  api: apiOverrides,
  onWorktreeChange,
  t: tProp,
  className = "",
}: TaskWorktreePanelProps) {
  const { t: i18nT, i18n } = useTranslation();
  const isEn = (i18n?.resolvedLanguage || i18n?.language || "zh").toLowerCase().startsWith("en");

  const copy = useCallback(
    (key: string, zhText: string, enText: string, vars?: Record<string, string | number>): string => {
      const fallback = interpolate(isEn ? enText : zhText, vars);
      if (tProp) {
        const resolved = tProp(key, { defaultValue: fallback, ...(vars ?? {}) });
        if (typeof resolved === "string" && resolved && resolved !== key) return resolved;
        return fallback;
      }
      if (i18n?.isInitialized && i18n.exists(key)) {
        return String(i18nT(key, vars));
      }
      return fallback;
    },
    [i18n, i18nT, isEn, tProp],
  );

  const client = useMemo<TaskWorktreeApi>(
    () => ({ ...DEFAULT_API, ...apiOverrides }),
    [apiOverrides],
  );

  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const [worktree, setWorktree] = useState<TaskWorktreeRecord | null>(initialWorktree ?? null);
  const [loading, setLoading] = useState<boolean>(initialWorktree === undefined);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState("");
  const [statusMsg, setStatusMsg] = useState("");
  const [diffData, setDiffData] = useState<WorktreeDiffResponse | null>(null);
  const [showDiff, setShowDiff] = useState(false);
  const [mergePreview, setMergePreview] = useState<WorktreeMergePreviewResponse | null>(null);
  const [confirmAction, setConfirmAction] = useState<ConfirmAction | null>(null);

  const refreshList = useCallback(async () => {
    setLoading(true);
    setErrorMsg("");
    try {
      const res = await client.listWorktrees(projectId);
      if (!alive.current) return;
      if (!res.ok) {
        setErrorMsg(
          res.error ||
            copy("worktree.loadFailed", "无法读取任务隔离分支状态。", "Could not load worktree status."),
        );
        return;
      }
      const match = res.worktrees.find((w) => w.task_id === taskId) ?? null;
      setWorktree(match);
    } catch {
      if (!alive.current) return;
      setErrorMsg(
        copy("worktree.loadFailed", "无法读取任务隔离分支状态。", "Could not load worktree status."),
      );
    } finally {
      if (alive.current) setLoading(false);
    }
  }, [client, copy, projectId, taskId]);

  useEffect(() => {
    if (initialWorktree !== undefined) {
      setWorktree(initialWorktree);
      setLoading(false);
      return;
    }
    void refreshList();
  }, [initialWorktree, refreshList]);

  const stateLabel = useCallback(
    (state: WorktreeState): string => {
      switch (state) {
        case "ready":
          return copy("worktree.stateReady", "隔离运行中", "Isolated & ready");
        case "rolled_back":
          return copy("worktree.stateRolledBack", "已回退到基线", "Rolled back");
        case "removed":
          return copy("worktree.stateRemoved", "已清理", "Removed");
        case "failed":
        default:
          return copy("worktree.stateFailed", "异常", "Failed");
      }
    },
    [copy],
  );

  const isActive = Boolean(worktree && worktree.state !== "removed");

  const handleCreate = async () => {
    if (busyAction) return;
    setBusyAction("create");
    setErrorMsg("");
    setStatusMsg("");
    try {
      const res = await client.createWorktree(projectId, taskId);
      if (!alive.current) return;
      if (!res.ok || !res.worktree) {
        setErrorMsg(
          res.error ||
            copy(
              "worktree.createFailed",
              "开启隔离分支失败，请确认主工作区是有效的 Git 仓库。",
              "Could not create isolated worktree. Ensure the project workspace is a valid Git repository.",
            ),
        );
        return;
      }
      setWorktree(res.worktree);
      setDiffData(null);
      setShowDiff(false);
      setMergePreview(null);
      setStatusMsg(
        copy("worktree.createdNotice", "已为该任务开启独立隔离分支。", "Isolated worktree branch created for this task."),
      );
      onWorktreeChange?.(res.worktree);
    } catch {
      if (!alive.current) return;
      setErrorMsg(
        copy("worktree.createFailed", "开启隔离分支失败。", "Could not create isolated worktree."),
      );
    } finally {
      if (alive.current) setBusyAction(null);
    }
  };

  const handleLoadDiff = async () => {
    if (busyAction) return;
    if (showDiff && diffData) {
      setShowDiff(false);
      return;
    }
    setBusyAction("diff");
    setErrorMsg("");
    try {
      const res = await client.getDiff(projectId, taskId);
      if (!alive.current) return;
      if (!res.ok) {
        setErrorMsg(
          res.error ||
            copy("worktree.diffFailed", "读取相对基线 Diff 失败。", "Could not load diff against base commit."),
        );
        return;
      }
      setDiffData(res);
      setShowDiff(true);
    } catch {
      if (!alive.current) return;
      setErrorMsg(
        copy("worktree.diffFailed", "读取相对基线 Diff 失败。", "Could not load diff against base commit."),
      );
    } finally {
      if (alive.current) setBusyAction(null);
    }
  };

  const handleMergePreview = async () => {
    if (busyAction) return;
    setBusyAction("preview");
    setErrorMsg("");
    setStatusMsg("");
    try {
      const res = await client.mergePreview(projectId, taskId);
      if (!alive.current) return;
      if (!res.ok) {
        setErrorMsg(
          res.error ||
            copy("worktree.previewFailed", "只读合回预览失败。", "Could not run read-only merge preview."),
        );
        return;
      }
      setMergePreview(res);
    } catch {
      if (!alive.current) return;
      setErrorMsg(
        copy("worktree.previewFailed", "只读合回预览失败。", "Could not run read-only merge preview."),
      );
    } finally {
      if (alive.current) setBusyAction(null);
    }
  };

  const executeConfirmed = async (action: ConfirmAction) => {
    if (busyAction) return;
    setBusyAction(action);
    setErrorMsg("");
    setStatusMsg("");
    try {
      if (action === "fork") {
        const res = await client.forkWorktree(projectId, taskId);
        if (!alive.current) return;
        if (!res.ok) {
          setErrorMsg(
            res.error ||
              copy(
                "worktree.forkFailed",
                "在隔离分支提交失败，隔离区保持原样。",
                "Commit in worktree failed. Worktree remains intact.",
              ),
          );
          return;
        }
        if (res.worktree) setWorktree(res.worktree);
        setConfirmAction(null);
        setStatusMsg(
          res.commit
            ? copy(
                "worktree.forkedWithCommit",
                "已在隔离分支提交（提交 {{commit}}，主分支未改动）。",
                "Committed in worktree (commit {{commit}}; main branch untouched).",
                {
                  commit: res.commit.slice(0, 8),
                },
              )
            : copy(
                "worktree.forkedNotice",
                "已在隔离分支提交该任务改动（主分支未改动）。",
                "Committed task changes in isolated worktree (main branch untouched).",
              ),
        );
        onWorktreeChange?.(res.worktree ?? worktree);
      } else if (action === "rollback") {
        const res = await client.rollbackWorktree(projectId, taskId);
        if (!alive.current) return;
        if (!res.ok) {
          setErrorMsg(
            res.error ||
              copy("worktree.rollbackFailed", "回退到基线提交失败。", "Could not roll back to base commit."),
          );
          return;
        }
        const nextWt = res.worktree ?? (worktree ? { ...worktree, state: "rolled_back" as const } : null);
        setWorktree(nextWt);
        setDiffData(null);
        setShowDiff(false);
        setMergePreview(null);
        setConfirmAction(null);
        setStatusMsg(
          copy("worktree.rolledBackNotice", "已将隔离分支回退至基线提交。", "Worktree rolled back to base commit."),
        );
        onWorktreeChange?.(nextWt);
      } else {
        const force = action === "force_delete";
        const res = await client.deleteWorktree(projectId, taskId, { force });
        if (!alive.current) return;
        if (!res.ok) {
          setErrorMsg(
            res.error ||
              copy("worktree.deleteFailed", "丢弃隔离区失败。", "Could not discard worktree."),
          );
          if (res.dirty && !force) {
            setConfirmAction("force_delete");
          }
          return;
        }
        const nextWt = res.worktree ?? (worktree ? { ...worktree, state: "removed" as const } : null);
        setWorktree(nextWt);
        setDiffData(null);
        setShowDiff(false);
        setMergePreview(null);
        setConfirmAction(null);
        setStatusMsg(
          copy("worktree.deletedNotice", "已清理并移除该任务隔离区。", "Task worktree discarded."),
        );
        onWorktreeChange?.(nextWt);
      }
    } catch {
      if (!alive.current) return;
      setErrorMsg(copy("worktree.actionFailed", "操作失败，请稍后重试。", "Operation failed. Please try again."));
    } finally {
      if (alive.current) setBusyAction(null);
    }
  };

  return (
    <section
      className={`twp-card ${className}`.trim()}
      data-testid="task-worktree-panel"
      aria-label={copy("worktree.aria", "任务并行隔离分支", "Task worktree isolation")}
    >
      <div className="twp-head">
        <div className="twp-head-main">
          <div className="twp-title-row">
            <Icon name="branch" size={14} />
            <h3 className="twp-title">
              {copy("worktree.title", "并行隔离分支", "Isolated worktree branch")}
            </h3>
            {isActive && worktree && (
              <span
                className="twp-state-pill"
                data-state={worktree.state}
                data-testid="worktree-state-pill"
              >
                {stateLabel(worktree.state)}
              </span>
            )}
          </div>
          <p className="twp-sub">
            {isActive
              ? copy(
                  "worktree.activeSub",
                  "本任务在独立 Git 工作树目录内执行，主工作区保持干净；可先只读预览冲突，并在隔离分支提交保存改动。",
                  "This task runs in its own Git worktree directory so the main checkout stays clean. Preview conflicts read-only and commit changes in the worktree.",
                )
              : copy(
                  "worktree.idleSub",
                  "开启后会在主工作区外创建独立分支与工作目录，便于多任务并行修改且不互相覆盖。",
                  "Creates an isolated branch and directory outside the main checkout so parallel tasks never collide.",
                )}
          </p>
        </div>

        {!isActive && (
          <button
            type="button"
            className="twp-btn twp-btn-primary"
            disabled={loading || busyAction !== null}
            data-testid="worktree-create-btn"
            onClick={() => void handleCreate()}
          >
            {busyAction === "create"
              ? copy("worktree.creating", "正在创建…", "Creating…")
              : copy("worktree.createBtn", "开启隔离分支", "Enable isolated branch")}
          </button>
        )}
      </div>

      {errorMsg && (
        <p className="twp-notice twp-notice-error" role="alert" data-testid="worktree-error">
          {errorMsg}
        </p>
      )}

      {statusMsg && !errorMsg && (
        <p className="twp-notice twp-notice-ok" role="status" data-testid="worktree-status">
          {statusMsg}
        </p>
      )}

      {isActive && worktree && (
        <>
          <div className="twp-meta" data-testid="worktree-meta">
            <div className="twp-meta-cell">
              <span className="twp-meta-label">
                {copy("worktree.branchLabel", "隔离分支", "Branch")}
              </span>
              <code className="twp-code" data-testid="worktree-branch" title={worktree.branch}>
                {worktree.branch}
              </code>
            </div>

            <div className="twp-meta-cell">
              <span className="twp-meta-label">
                {copy("worktree.baseCommitLabel", "基线提交", "Base commit")}
              </span>
              <code
                className="twp-code"
                data-testid="worktree-base-commit"
                title={worktree.base_commit}
              >
                {worktree.base_commit ? worktree.base_commit.slice(0, 8) : "—"}
              </code>
            </div>

            <div className="twp-meta-cell">
              <span className="twp-meta-label">
                {copy("worktree.pathLabel", "隔离目录", "Worktree path")}
              </span>
              <code className="twp-code" data-testid="worktree-path" title={worktree.path}>
                {worktree.path}
              </code>
            </div>
          </div>

          <div className="twp-actions">
            <button
              type="button"
              className="twp-btn twp-btn-ghost"
              disabled={busyAction !== null}
              data-testid="worktree-diff-btn"
              onClick={() => void handleLoadDiff()}
            >
              {busyAction === "diff"
                ? copy("worktree.loadingDiff", "读取中…", "Loading…")
                : showDiff
                  ? copy("worktree.hideDiff", "收起相对基线 Diff", "Hide base diff")
                  : copy("worktree.showDiff", "查看相对基线 Diff", "View diff vs base")}
            </button>

            <button
              type="button"
              className="twp-btn twp-btn-ghost"
              disabled={busyAction !== null}
              data-testid="worktree-merge-preview-btn"
              onClick={() => void handleMergePreview()}
            >
              {busyAction === "preview"
                ? copy("worktree.previewing", "模拟合回中…", "Checking…")
                : copy("worktree.mergePreviewBtn", "只读合回预览", "Read-only merge preview")}
            </button>

            <button
              type="button"
              className="twp-btn twp-btn-primary"
              disabled={busyAction !== null}
              data-testid="worktree-fork-btn"
              onClick={() => {
                setErrorMsg("");
                setConfirmAction("fork");
              }}
            >
              {copy("worktree.forkBtn", "在隔离分支提交", "Commit in worktree")}
            </button>

            <button
              type="button"
              className="twp-btn twp-btn-ghost"
              disabled={busyAction !== null}
              data-testid="worktree-rollback-btn"
              onClick={() => {
                setErrorMsg("");
                setConfirmAction("rollback");
              }}
            >
              {copy("worktree.rollbackBtn", "回退基线", "Rollback to base")}
            </button>

            <button
              type="button"
              className="twp-btn twp-btn-danger"
              disabled={busyAction !== null}
              data-testid="worktree-delete-btn"
              onClick={() => {
                setErrorMsg("");
                setConfirmAction("delete");
              }}
            >
              {copy("worktree.deleteBtn", "丢弃隔离区", "Discard worktree")}
            </button>
          </div>

          {mergePreview && (
            <div
              className="twp-preview-box"
              data-clean={mergePreview.can_merge && !mergePreview.has_conflicts ? "true" : "false"}
              data-testid="worktree-merge-preview-result"
              role="status"
            >
              <p className="twp-preview-title">
                {mergePreview.can_merge && !mergePreview.has_conflicts
                  ? copy(
                      "worktree.previewClean",
                      "只读预览通过：可安全合回主分支，未发现冲突（未改动主工作区）。",
                      "Read-only preview clean: safe to merge with zero conflicts (main checkout untouched).",
                    )
                  : copy(
                      "worktree.previewConflicts",
                      "只读预览发现 {{count}} 处潜在合回冲突（未改动主工作区）：",
                      "Read-only preview detected {{count}} potential conflict(s) (main checkout untouched):",
                      { count: mergePreview.conflicts.length },
                    )}
              </p>
              {mergePreview.conflicts.length > 0 && (
                <ul className="twp-conflict-list" data-testid="worktree-conflict-list">
                  {mergePreview.conflicts.map((path) => (
                    <li key={path}>{path}</li>
                  ))}
                </ul>
              )}
              {mergePreview.summary && <p className="twp-sub">{mergePreview.summary}</p>}
            </div>
          )}

          {confirmAction && (
            <div
              className="twp-confirm"
              role="alertdialog"
              aria-label={copy("worktree.confirmAria", "确认隔离分支操作", "Confirm worktree action")}
              data-testid="worktree-confirm-box"
            >
              <p className="twp-confirm-text">
                {confirmAction === "fork"
                  ? copy(
                      "worktree.confirmFork",
                      "确认将当前修改提交到隔离分支「{{branch}}」？（仅在隔离分支上提交，不会自动合回主分支）",
                      "Commit current changes to isolated branch {{branch}}? (Commits in the worktree branch only; main branch stays untouched.)",
                      { branch: worktree.branch },
                    )
                  : confirmAction === "rollback"
                    ? copy(
                        "worktree.confirmRollback",
                        "确认将隔离分支重置回基线提交 {{commit}}？隔离目录中的未合回修改将被回退。",
                        "Reset isolated branch back to base commit {{commit}}? Unmerged edits in the worktree will be reverted.",
                        { commit: worktree.base_commit.slice(0, 8) },
                      )
                    : confirmAction === "force_delete"
                      ? copy(
                          "worktree.confirmForceDelete",
                          "隔离目录内仍有未提交改动。确认强制丢弃该隔离区及其中未保存的修改？",
                          "This worktree has uncommitted changes. Force discard it and permanently drop unsaved edits?",
                        )
                      : copy(
                          "worktree.confirmDelete",
                          "确认移除任务{{title}}的隔离区与工作目录？如存在未保存修改，系统将先阻止删除。",
                          "Discard the isolated worktree for{{title}}? Dirty worktrees are blocked unless force-confirmed.",
                          { title: taskTitle ? `「${taskTitle}」` : "" },
                        )}
              </p>
              <div className="twp-confirm-actions">
                <button
                  type="button"
                  className="twp-btn twp-btn-ghost"
                  disabled={busyAction !== null}
                  data-testid="worktree-confirm-cancel"
                  onClick={() => setConfirmAction(null)}
                >
                  {copy("worktree.cancel", "取消", "Cancel")}
                </button>
                <button
                  type="button"
                  className={
                    confirmAction === "fork" ? "twp-btn twp-btn-primary" : "twp-btn twp-btn-danger"
                  }
                  disabled={busyAction !== null}
                  data-testid="worktree-confirm-execute"
                  onClick={() => void executeConfirmed(confirmAction)}
                >
                  {busyAction
                    ? copy("worktree.executing", "执行中…", "Working…")
                    : confirmAction === "force_delete"
                      ? copy("worktree.forceDeleteConfirm", "强制丢弃", "Force discard")
                      : copy("worktree.confirmBtn", "确认执行", "Confirm")}
                </button>
              </div>
            </div>
          )}

          {showDiff && diffData && (
            <div className="twp-diff-section" data-testid="worktree-diff-section">
              {diffData.files.length > 0 ? (
                <div className="twp-diff-files">
                  {diffData.files.map((file) => (
                    <div key={file.path} data-testid={`worktree-diff-file-${file.path}`}>
                      <div className="twp-diff-file-head">
                        <span>{file.path}</span>
                      </div>
                      <TextDiffView
                        diff={worktreeDiffToDeliverableDiff(
                          file,
                          diffData.base_commit || worktree.base_commit,
                          diffData.branch || worktree.branch,
                        )}
                      />
                    </div>
                  ))}
                </div>
              ) : (
                <TextDiffView
                  diff={worktreeDiffToDeliverableDiff(
                    diffData,
                    diffData.base_commit || worktree.base_commit,
                    diffData.branch || worktree.branch,
                  )}
                />
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}
