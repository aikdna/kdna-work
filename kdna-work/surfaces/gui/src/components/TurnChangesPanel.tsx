import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  getSessionChanges,
  getTurnCheckpointDiff,
  rewindTurnCheckpointWithMode,
  toDeliverableDiff,
  type ChangeScope,
  type FileChangeKind,
  type RestoreMode,
  type TurnChangedFile,
  type TurnChangesResponse,
  type TurnCheckpointRewindWithModeResult,
} from "../api/turnChanges";
import { Icon } from "./Icon";
import { TextDiffView } from "./TextDiffView";
import "./TurnChangesPanel.css";

export type TurnChangesTranslateFn = (key: string, opts?: Record<string, unknown>) => string;

export interface TurnChangesApi {
  getSessionChanges: (sessionId: string, scope: ChangeScope) => Promise<TurnChangesResponse>;
  getTurnCheckpointDiff: (checkpointId: string) => Promise<TurnChangesResponse>;
  rewindTurnCheckpoint: (
    checkpointId: string,
    opts?: { restoreMode?: RestoreMode; dryRun?: boolean },
  ) => Promise<TurnCheckpointRewindWithModeResult>;
}

export interface TurnChangesPanelProps {
  sessionId?: string;
  /** Optional explicit checkpoint ID (e.g., opened from a specific turn row in Transcript). */
  checkpointId?: string | null;
  initialScope?: ChangeScope;
  sessionRunning?: boolean;
  api?: Partial<TurnChangesApi>;
  onRestored?: (result: TurnCheckpointRewindWithModeResult, mode: RestoreMode) => void;
  t?: TurnChangesTranslateFn;
  className?: string;
}

function interpolate(template: string, vars?: Record<string, string | number>): string {
  if (!vars) return template;
  return template.replace(/\{\{(\w+)\}\}/g, (match, key) =>
    key in vars ? String(vars[key]) : match,
  );
}

function changeSymbol(kind: FileChangeKind): string {
  if (kind === "added") return "+";
  if (kind === "deleted") return "-";
  return "M";
}

function formatBytesShort(bytes: number | null | undefined): string {
  if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

const DEFAULT_API: TurnChangesApi = {
  getSessionChanges,
  getTurnCheckpointDiff,
  rewindTurnCheckpoint: rewindTurnCheckpointWithMode,
};

export function TurnChangesPanel({
  sessionId,
  checkpointId,
  initialScope = "last_turn",
  sessionRunning = false,
  api: apiOverrides,
  onRestored,
  t: tProp,
  className = "",
}: TurnChangesPanelProps) {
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

  const client = useMemo<TurnChangesApi>(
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

  const [scope, setScope] = useState<ChangeScope>(initialScope);
  const [data, setData] = useState<TurnChangesResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [expandedPaths, setExpandedPaths] = useState<Record<string, boolean>>({});
  const [pendingMode, setPendingMode] = useState<RestoreMode | null>(null);
  const [restoring, setRestoring] = useState(false);
  const [restoreError, setRestoreError] = useState("");
  const [restoreNotice, setRestoreNotice] = useState("");

  const load = useCallback(
    async (targetScope: ChangeScope) => {
      if (!checkpointId && !sessionId) {
        setData(null);
        return;
      }
      setLoading(true);
      setLoadError("");
      try {
        const res =
          checkpointId && targetScope === "last_turn"
            ? await client.getTurnCheckpointDiff(checkpointId)
            : sessionId
              ? await client.getSessionChanges(sessionId, targetScope)
              : await client.getTurnCheckpointDiff(checkpointId!);
        if (!alive.current) return;
        if (!res.ok) {
          setLoadError(
            res.error ||
              copy("turnChanges.loadFailed", "无法读取文件变更记录。", "Could not load file changes."),
          );
          return;
        }
        setData(res);
        setExpandedPaths({});
      } catch {
        if (!alive.current) return;
        setLoadError(
          copy("turnChanges.loadFailed", "无法读取文件变更记录。", "Could not load file changes."),
        );
      } finally {
        if (alive.current) setLoading(false);
      }
    },
    [checkpointId, client, copy, sessionId],
  );

  useEffect(() => {
    setPendingMode(null);
    setRestoreError("");
    setRestoreNotice("");
    void load(scope);
  }, [load, scope]);

  const files: TurnChangedFile[] = data?.files ?? [];
  const counts = useMemo(() => {
    let added = 0;
    let modified = 0;
    let deleted = 0;
    for (const f of files) {
      if (f.change_kind === "added") added += 1;
      else if (f.change_kind === "deleted") deleted += 1;
      else modified += 1;
    }
    return { added, modified, deleted };
  }, [files]);

  const formatTruncatedBanner = useCallback(
    (reason?: string): string => {
      const code = String(reason || "").trim().toLowerCase();
      switch (code) {
        case "max_files":
          return copy(
            "turnChanges.truncatedMaxFiles",
            "工作区文件数量已达安全扫描上限，当前仅展示部分变更（其余文件已安全跳过）。",
            "Workspace file count reached the safe scan limit; only a subset of changes is shown.",
          );
        case "max_scan_ms":
          return copy(
            "turnChanges.truncatedMaxScanMs",
            "工作区扫描耗时已达安全上限，当前仅展示已扫描到的部分变更（避免页面卡顿）。",
            "Workspace scan reached its time limit; only changes scanned so far are shown.",
          );
        case "max_bytes":
          return copy(
            "turnChanges.truncatedMaxBytes",
            "工作区扫描体积已达安全上限，当前仅展示部分变更（超大文件已安全跳过）。",
            "Workspace scan reached its size limit; only a subset of changes is shown.",
          );
        default:
          return copy(
            "turnChanges.truncatedBanner",
            "工作区文件较多或扫描已达安全上限，当前仅展示部分变更（其余目录已安全跳过，不会卡死）。",
            "Workspace scan reached its safety bound; only a subset of file changes is shown.",
          );
      }
    },
    [copy],
  );

  const activeCheckpointId = data?.turn_checkpoint_id || checkpointId || null;
  const isSessionScope = scope === "session" || data?.scope === "session";
  const canRestoreFiles = Boolean(
    !isSessionScope && activeCheckpointId && data?.can_restore !== false && files.length > 0,
  );
  const canRestoreConversation = Boolean(
    canRestoreFiles && !sessionRunning && data?.can_restore_conversation !== false,
  );
  const showSessionScopeRestoreHint = Boolean(isSessionScope && files.length > 0);
  const showNotRestorableHint = Boolean(
    !isSessionScope && files.length > 0 && (!activeCheckpointId || data?.can_restore === false),
  );

  const toggleFile = (path: string) => {
    setExpandedPaths((prev) => ({ ...prev, [path]: !prev[path] }));
  };

  const executeRestore = async (mode: RestoreMode) => {
    if (!activeCheckpointId || restoring) return;
    setRestoring(true);
    setRestoreError("");
    setRestoreNotice("");
    try {
      const res = await client.rewindTurnCheckpoint(activeCheckpointId, {
        restoreMode: mode,
        dryRun: false,
      });
      if (!alive.current) return;
      if (!res.ok) {
        const msg =
          res.code === "session_running"
            ? copy(
                "turnChanges.errorRunning",
                "当前会话仍在运行中，请先停止当前轮次后再执行「连同对话回退」。",
                "This session is still running. Stop the active turn before restoring files and conversation.",
              )
            : res.error ||
              copy("turnChanges.restoreFailed", "回退操作未能完成，请重试。", "Restore failed. Please try again.");
        setRestoreError(msg);
        return;
      }
      setPendingMode(null);
      setRestoreNotice(
        mode === "files_and_conversation" && Boolean(res.conversation_truncated)
          ? copy(
              "turnChanges.restoredBoth",
              "已恢复本轮前的文件状态，并将对话回退至本轮之前（新建文件已移入可恢复回收站）。",
              "Restored files and rewound conversation to before this turn (newly created files were moved to recoverable trash).",
            )
          : copy(
              "turnChanges.restoredFiles",
              "已恢复本轮前的文件状态，对话记录保持不变（新建文件已移入可恢复回收站）。",
              "Restored files to their pre-turn state while keeping conversation history intact (newly created files were moved to recoverable trash).",
            ),
      );
      onRestored?.(res, mode);
      void load(scope);
    } catch {
      if (!alive.current) return;
      setRestoreError(
        copy("turnChanges.restoreFailed", "回退操作未能完成，请重试。", "Restore failed. Please try again."),
      );
    } finally {
      if (alive.current) setRestoring(false);
    }
  };

  return (
    <section
      className={`tcp-panel ${className}`.trim()}
      data-testid="turn-changes-panel"
      aria-label={copy("turnChanges.aria", "文件变更与回退审查", "File changes and restore review")}
    >
      <div className="tcp-head">
        <h3 className="tcp-title">
          {copy("turnChanges.title", "工作区变更", "Workspace changes")}
        </h3>

        <div className="tcp-controls">
          <div
            className="tcp-tabs"
            role="tablist"
            aria-label={copy("turnChanges.scopeAria", "切换变更查看范围", "Switch change scope")}
          >
            <button
              type="button"
              role="tab"
              className="tcp-tab"
              aria-selected={scope === "last_turn"}
              data-testid="turn-changes-tab-last-turn"
              onClick={() => setScope("last_turn")}
            >
              {copy("turnChanges.tabLastTurn", "本轮变更", "Last turn")}
            </button>
            <button
              type="button"
              role="tab"
              className="tcp-tab"
              aria-selected={scope === "session"}
              disabled={!sessionId}
              data-testid="turn-changes-tab-session"
              onClick={() => setScope("session")}
            >
              {copy("turnChanges.tabSession", "本会话变更", "Session changes")}
            </button>
          </div>

          <button
            type="button"
            className="tcp-btn tcp-btn-ghost"
            disabled={loading || restoring}
            data-testid="turn-changes-refresh"
            aria-label={copy("turnChanges.refreshAria", "刷新文件变更", "Refresh file changes")}
            onClick={() => void load(scope)}
          >
            <Icon name="refresh" size={12} />
            <span>{copy("turnChanges.refresh", "刷新", "Refresh")}</span>
          </button>
        </div>
      </div>

      {data?.truncated && (
        <p className="tcp-banner tcp-banner-warn" role="status" data-testid="turn-changes-truncated-banner">
          {formatTruncatedBanner(data.truncated_reason)}
        </p>
      )}

      {loadError && (
        <p className="tcp-banner tcp-banner-error" role="alert" data-testid="turn-changes-error">
          {loadError}
        </p>
      )}

      {restoreNotice && (
        <p className="tcp-banner tcp-banner-ok" role="status" data-testid="turn-changes-restore-notice">
          {restoreNotice}
        </p>
      )}

      {restoreError && (
        <p className="tcp-banner tcp-banner-error" role="alert" data-testid="turn-changes-restore-error">
          {restoreError}
        </p>
      )}

      {loading && !data ? (
        <p className="tcp-empty">
          {copy("turnChanges.loading", "正在比对工作区文件变更…", "Comparing workspace file changes…")}
        </p>
      ) : files.length === 0 ? (
        <p className="tcp-empty" data-testid="turn-changes-empty">
          {scope === "last_turn"
            ? copy("turnChanges.emptyLastTurn", "本轮没有检测到工作区文件变更。", "No workspace file changes detected in the last turn.")
            : copy("turnChanges.emptySession", "本会话目前没有检测到工作区文件变更。", "No workspace file changes detected in this session.")}
        </p>
      ) : (
        <>
          <div className="tcp-summary-bar" data-testid="turn-changes-summary">
            <span>
              {copy("turnChanges.fileCount", "共 {{count}} 个文件", "{{count}} files", {
                count: files.length,
              })}
            </span>
            <span className="tcp-counts">
              {counts.added > 0 && <span className="tcp-count-add">+{counts.added}</span>}
              {counts.modified > 0 && <span className="tcp-count-mod">M{counts.modified}</span>}
              {counts.deleted > 0 && <span className="tcp-count-del">-{counts.deleted}</span>}
            </span>
          </div>

          <ul className="tcp-file-list">
            {files.map((file) => {
              const isExpanded = Boolean(expandedPaths[file.path]);
              const diffObj = toDeliverableDiff(file);
              const sym = changeSymbol(file.change_kind);
              const showLineStats =
                !file.is_binary &&
                !file.baseline_unavailable &&
                ((file.added_lines ?? 0) > 0 || (file.removed_lines ?? 0) > 0);

              return (
                <li
                  key={file.path}
                  className="tcp-file-item"
                  data-testid={`turn-change-file-${file.path}`}
                  data-change-kind={file.change_kind}
                >
                  <button
                    type="button"
                    className="tcp-file-btn"
                    aria-expanded={isExpanded}
                    data-testid={`turn-change-toggle-${file.path}`}
                    onClick={() => toggleFile(file.path)}
                  >
                    <span className="tcp-file-left">
                      <Icon name={isExpanded ? "chevronDown" : "chevronRight"} size={12} />
                      <span
                        className="tcp-kind-tag"
                        data-kind={file.change_kind}
                        aria-label={file.change_kind}
                      >
                        {sym}
                      </span>
                      <span className="tcp-file-path" title={file.path}>
                        {file.path}
                      </span>
                    </span>

                    <span className="tcp-file-right">
                      {file.is_binary && (
                        <span className="tcp-badge" data-testid={`turn-change-binary-${file.path}`}>
                          {copy("turnChanges.badgeBinary", "二进制", "Binary")}
                        </span>
                      )}
                      {file.truncated && (
                        <span
                          className="tcp-badge tcp-badge-warn"
                          data-testid={`turn-change-truncated-${file.path}`}
                        >
                          {copy("turnChanges.badgeTruncated", "已截断", "Truncated")}
                        </span>
                      )}
                      {file.baseline_unavailable && (
                        <span
                          className="tcp-badge tcp-badge-warn"
                          data-testid={`turn-change-no-baseline-${file.path}`}
                        >
                          {copy("turnChanges.badgeNoBaseline", "无改前基线", "No baseline")}
                        </span>
                      )}
                      {showLineStats && (
                        <span className="tcp-line-stats">
                          <span className="tcp-count-add">+{file.added_lines ?? 0}</span>
                          <span className="tcp-count-del">-{file.removed_lines ?? 0}</span>
                        </span>
                      )}
                    </span>
                  </button>

                  {isExpanded && (
                    <div className="tcp-diff-wrap" data-testid={`turn-change-diff-${file.path}`}>
                      {file.is_binary ? (
                        <p className="tcp-diff-note">
                          {copy(
                            "turnChanges.binaryDetail",
                            "该文件为二进制内容，已追踪变更状态与校验摘要，不展示文本逐行差异。",
                            "Binary file tracked by size and checksum; line-level text diff is not applicable.",
                          )}
                          {file.bytes_before !== null || file.bytes_after !== null
                            ? ` (${formatBytesShort(file.bytes_before)} → ${formatBytesShort(file.bytes_after)})`
                            : ""}
                        </p>
                      ) : (
                        <TextDiffView diff={diffObj} />
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </>
      )}

      {showSessionScopeRestoreHint && (
        <div
          className="tcp-banner"
          role="status"
          data-testid="turn-changes-session-restore-hint"
        >
          <span>
            {copy(
              "turnChanges.sessionRestoreHint",
              "当前展示本会话累计变更；如需回退最近一轮改动，请切换到「本轮变更」标签页。",
              "Showing cumulative session changes. Switch to \"Last turn\" to restore the most recent turn.",
            )}
          </span>{" "}
          <button
            type="button"
            className="tcp-btn tcp-btn-ghost"
            data-testid="turn-changes-switch-to-last-turn"
            onClick={() => setScope("last_turn")}
          >
            {copy("turnChanges.switchToLastTurn", "切换到本轮变更", "Switch to last turn")}
          </button>
        </div>
      )}

      {showNotRestorableHint && (
        <p
          className="tcp-banner"
          role="status"
          data-testid="turn-changes-not-restorable-hint"
        >
          {copy(
            "turnChanges.notRestorableHint",
            "本轮变更没有可用的回退基线快照，暂不支持一键回退。",
            "No restorable checkpoint snapshot is available for this turn.",
          )}
        </p>
      )}

      {canRestoreFiles && (
        <div className="tcp-restore-bar" data-testid="turn-changes-restore-bar">
          <div className="tcp-restore-actions">
            <button
              type="button"
              className="tcp-btn tcp-btn-ghost"
              disabled={restoring}
              data-testid="turn-changes-restore-files-only"
              onClick={() => {
                setRestoreError("");
                setPendingMode("files_only");
              }}
            >
              {copy("turnChanges.restoreFilesOnly", "仅回退文件", "Restore files only")}
            </button>

            <button
              type="button"
              className="tcp-btn tcp-btn-danger"
              disabled={restoring || !canRestoreConversation}
              title={
                sessionRunning
                  ? copy(
                      "turnChanges.runningDisabledTip",
                      "会话运行中暂不可回退对话，请先停止本轮。",
                      "Stop the running turn before restoring files and conversation.",
                    )
                  : undefined
              }
              data-testid="turn-changes-restore-both"
              onClick={() => {
                setRestoreError("");
                setPendingMode("files_and_conversation");
              }}
            >
              {copy("turnChanges.restoreBoth", "连同对话回退", "Restore files & conversation")}
            </button>
          </div>

          {pendingMode && (
            <div
              className="tcp-confirm-box"
              role="alertdialog"
              aria-label={copy("turnChanges.confirmAria", "确认回退操作", "Confirm restore action")}
              data-testid="turn-changes-restore-confirm"
            >
              <p className="tcp-confirm-title">
                {pendingMode === "files_and_conversation"
                  ? copy(
                      "turnChanges.confirmBothTitle",
                      "确认「连同对话回退」？",
                      "Confirm restore files & conversation?",
                    )
                  : copy(
                      "turnChanges.confirmFilesTitle",
                      "确认「仅回退文件」？",
                      "Confirm restore files only?",
                    )}
              </p>
              <p className="tcp-confirm-desc">
                {pendingMode === "files_and_conversation"
                  ? copy(
                      "turnChanges.confirmBothDesc",
                      "将把被修改/删除的文件恢复至本轮之前，把本轮新建文件移入可恢复回收站，同时将对话历史回退到本轮发送之前（系统会自动留存对话备份）。",
                      "Modified and deleted files will be restored, newly created files will be moved to recoverable trash, and conversation history will rewind to before this turn (with automatic backup).",
                    )
                  : copy(
                      "turnChanges.confirmFilesDesc",
                      "将把被修改/删除的文件恢复至本轮之前，把本轮新建文件移入可恢复回收站；当前对话消息会完整保留。",
                      "Modified and deleted files will be restored and newly created files will be moved to recoverable trash. Your conversation messages will remain intact.",
                    )}
              </p>
              <div className="tcp-confirm-actions">
                <button
                  type="button"
                  className="tcp-btn tcp-btn-ghost"
                  disabled={restoring}
                  data-testid="turn-changes-restore-cancel"
                  onClick={() => setPendingMode(null)}
                >
                  {copy("turnChanges.cancel", "取消", "Cancel")}
                </button>
                <button
                  type="button"
                  className={
                    pendingMode === "files_and_conversation"
                      ? "tcp-btn tcp-btn-danger"
                      : "tcp-btn tcp-btn-primary"
                  }
                  disabled={restoring}
                  data-testid="turn-changes-restore-confirm-btn"
                  onClick={() => void executeRestore(pendingMode)}
                >
                  {restoring
                    ? copy("turnChanges.restoring", "正在回退…", "Restoring…")
                    : copy("turnChanges.confirmExecute", "确认回退", "Confirm restore")}
                </button>
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
