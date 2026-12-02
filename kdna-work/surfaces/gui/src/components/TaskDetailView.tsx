import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  getTaskDetail,
  INBOX_CHANGED,
  readArtifact,
  TASKS_CHANGED,
  type ArtifactContent,
  type ArtifactInfo,
  type DispatchedTask,
  type LibraryAssetEntry,
  type LibraryReadSelection,
  type TaskDetail,
} from "../api";
import {
  getProtectedAuthorizationReceipt,
  isZhLocale,
  shortSha256,
  unlockMethodLabel,
} from "../api/protectedTask";
import { AsyncNote, type AsyncState } from "./AsyncState";
import { PageBack, PageRefresh, PageTitle } from "./PageShell";
import { ArtifactViewer } from "./RightRail";
import { TaskJudgmentReadScope } from "./TaskJudgmentReadScope";
import { CARD } from "./kdna-ui";
import { isApprovalDenied, isBindingFailure, pendingTaskLabel, taskFailureCode } from "./taskPresentation";

type Load<T> = { state: AsyncState; data?: T; code?: string; message?: string };
const CHIP = "text-caption px-t2 py-t1 rounded-pill border";
const BUTTON = "text-caption px-t3 py-t2 rounded-tok border border-line text-ink disabled:opacity-40";

function receiptId(receipt: Record<string, unknown> | null | undefined): string {
  const value = receipt?.receipt_id;
  return typeof value === "string" ? value : "";
}

function SavedTaskFile({ artifact, sessionId, onBack }: {
  artifact: ArtifactInfo;
  sessionId: string;
  onBack: () => void;
}) {
  const { t } = useTranslation();
  const [content, setContent] = useState<ArtifactContent | null>(null);
  const load = useCallback(async () => {
    setContent(null);
    try {
      setContent(await readArtifact(sessionId, artifact.path, true));
    } catch {
      setContent({ ok: false, path: artifact.path, kind: artifact.kind, error: t("rail.previewUnavailable") });
    }
  }, [artifact.kind, artifact.path, sessionId, t]);
  useEffect(() => { void load(); }, [load]);
  return (
    <section className="space-y-t3" data-testid="task-saved-file">
      <PageBack label={t("tasks.detailBackFromFile")} onClick={onBack} />
      <PageTitle>{artifact.name}</PageTitle>
      <PageRefresh label={t("rail.refreshPreview")} onClick={() => void load()} />
      <p className="text-caption text-muted">{t("rail.taskArtifactVersion")}</p>
      <ArtifactViewer sessionId={sessionId} artifact={artifact} content={content}
        onBack={onBack} onReload={load} pageOwned />
    </section>
  );
}

/** Read one dispatch's saved files, pending request, and judgment evidence. */
export function TaskDetailView({
  taskId,
  onBack,
  onOpenBody,
  onOpenInbox,
  onStop,
  stopping,
  actionError,
}: {
  taskId: string;
  onBack: () => void;
  onOpenBody: (entry: LibraryAssetEntry, selection?: LibraryReadSelection) => void;
  onOpenInbox?: (itemId: string) => void;
  onStop?: (task: DispatchedTask) => Promise<void>;
  stopping?: boolean;
  actionError?: string;
}) {
  const { t, i18n } = useTranslation();
  const zh = isZhLocale(i18n.language);
  const [state, setState] = useState<Load<TaskDetail>>({ state: "loading" });
  const [savedFile, setSavedFile] = useState<ArtifactInfo | null>(null);
  const lastRead = useRef(0);

  const load = useCallback(() => {
    const request = ++lastRead.current;
    setState(current => current.state === "ready" ? current : { state: "loading" });
    getTaskDetail(taskId)
      .then((result) => {
        if (request !== lastRead.current) return;
        if (!result.ok || !result.task) {
          setState({
            state: "error",
            code: result.code || "task_detail_unavailable",
            message: result.error || t("tasks.detailLoadFailed"),
          });
          return;
        }
        setState({ state: "ready", data: result.task });
      })
      .catch(() => {
        if (request === lastRead.current) setState({
          state: "error", code: "task_detail_unavailable", message: t("tasks.detailLoadFailed"),
        });
      });
  }, [taskId, t]);

  useEffect(() => {
    load();
    window.addEventListener(TASKS_CHANGED, load);
    window.addEventListener(INBOX_CHANGED, load);
    return () => {
      ++lastRead.current;
      window.removeEventListener(TASKS_CHANGED, load);
      window.removeEventListener(INBOX_CHANGED, load);
    };
  }, [load]);

  const task = state.data;
  const judgment = task?.judgment;
  const protectedReceipt = getProtectedAuthorizationReceipt(judgment);
  const approvalDenied = task ? isApprovalDenied(task) : false;
  const replyWithRefusal = task?.state === "answered" && task.file_operation_denied === true;
  const waiting = task && pendingTaskLabel(task);
  const pending = task?.state === "running" ? task.pending_prompt : undefined;
  const savedArtifacts = task?.saved_artifacts || [];
  const code = task ? taskFailureCode(task) : "";
  const selectedEntry: LibraryAssetEntry | null = judgment?.mode === "selected" && judgment.asset
    ? {
        asset_id: judgment.asset.asset_id,
        version: judgment.asset.version,
        title: judgment.asset.title || judgment.asset.asset_id,
        summary: "",
        domain: "",
        language: "",
        keywords: [],
        state: judgment.asset.state || "",
        source: protectedReceipt ? "work-protected" : "task",
        asset_sha256: judgment.asset.asset_sha256 || "",
        ...(protectedReceipt ? { protected: true, requires_decryption: true } : {}),
      }
    : null;
  const isWorkspaceActive = judgment?.mode === "workspace_active";
  const wsActive = judgment?.workspace_active ?? (isWorkspaceActive && judgment?.asset
    ? {
        asset_id: judgment.asset.asset_id,
        title: judgment.asset.title,
        version: judgment.asset.version,
        digest: judgment.asset.digest,
        path: judgment.asset.path,
        adopted: judgment.adopted,
      }
    : null);
  const wsAdopted = Array.isArray(wsActive?.adopted)
    ? wsActive.adopted
    : Array.isArray(judgment?.adopted)
      ? judgment.adopted
      : [];
  const hasWorkspaceActiveDetails =
    judgment?.mode !== "selected" &&
    Boolean(wsActive && (wsActive.asset_id || wsActive.title || wsAdopted.length > 0));

  if (task && savedFile) {
    return <SavedTaskFile key={savedFile.path} artifact={savedFile} sessionId={task.session_id}
      onBack={() => setSavedFile(null)} />;
  }

  return (
    <section className="space-y-t3" data-testid="task-detail">
      <PageBack label={t("tasks.detailBack")} onClick={onBack} testId="task-detail-back" />
      <PageTitle>{t("tasks.detailTitle")}</PageTitle>
      <PageRefresh label={t("tasks.refreshTasks")} onClick={load} disabled={state.state === "loading" || stopping} />

      {state.state === "loading" && <AsyncNote kind="loading" testId="task-detail-loading" />}
      {state.state === "error" && (
        <AsyncNote kind="error" text={`${state.code}: ${state.message || ""}`}
          onRetry={load} testId="task-detail-error" />
      )}

      {state.state === "ready" && task && (
        <>
          <div className={CARD + " p-t3 space-y-t2"}>
            <div className="text-body text-ink break-words" data-testid="task-detail-text">{task.text}</div>
            <div className="flex items-center gap-t2 flex-wrap">
              <span className={CHIP + " border-line text-muted"} data-testid="task-detail-state">
                {approvalDenied ? t("tasks.approvalDeniedStatus") : replyWithRefusal ? t("tasks.repliedStatus")
                  : waiting ? t(waiting) : t(`tasks.state.${task.state}`, { defaultValue: task.state })}
              </span>
              <span className={CHIP + " border-line text-muted"} data-testid="task-detail-source">
                {task.source === "mobile" ? t("tasks.sourceMobileUnknown") : t("tasks.sourceDesktop")}
              </span>
              <span className="text-caption text-faint" data-testid="task-detail-time">{task.created_at}</span>
            </div>
            {pending?.path && <p className="text-caption text-muted">
              {t(pending.overwrite ? "tasks.detailOverwritePending" : "tasks.detailWritePending", { path: pending.path })}
            </p>}
            {((pending && onOpenInbox) || (task.state === "running" && onStop)) && (
              <div className="flex flex-wrap gap-t2">
                {pending && onOpenInbox && <button type="button" className={BUTTON} disabled={stopping}
                  onClick={() => onOpenInbox(pending.id)}>{t("tasks.detailOpenPending")}</button>}
                {task.state === "running" && onStop && <button type="button" className={BUTTON} disabled={stopping}
                  title={t("tasks.cancelHint")} onClick={() => void onStop(task).then(load)}>
                  {t(stopping ? "tasks.working" : "tasks.detailStop")}
                </button>}
              </div>
            )}
            {actionError && <p className="text-caption text-danger" role="alert">{actionError}</p>}
            {!approvalDenied && task.result && <p className="text-caption text-muted break-words" data-testid="task-detail-result">{task.result}</p>}
            {replyWithRefusal && <p className="text-caption text-muted" role="status">{t("tasks.replyFileOperationDenied")}</p>}
            {task.state === "failed" && (
              <div role="alert" className="text-caption text-danger space-y-t1" data-testid="task-detail-failure">
                {approvalDenied ? t("tasks.approvalDeniedDetail") : isBindingFailure(task) ? (
                  <>
                    <div className="font-semibold">{t("tasks.detailFailure")}</div>
                    <div className="text-ink" data-testid="task-detail-binding-failure">
                      {t("tasks.detailBindingFailure")}
                      {code ? <> · <code data-testid="task-detail-failure-code">{code}</code></> : null}
                    </div>
                    <details className="text-muted" data-testid="task-detail-failure-raw">
                      <summary>{t("tasks.technicalInfo")}</summary>
                      {task.failure_kind && <div>{task.failure_kind}</div>}
                      <div className="break-all" data-testid="task-detail-failure-error">{task.error}</div>
                    </details>
                  </>
                ) : (
                  <>
                    <div>{t("tasks.detailFailure")}: {task.failure_kind || "failed"}
                      {code ? <> · <code data-testid="task-detail-failure-code">{code}</code></> : null}
                    </div>
                    {task.error && <div className="break-words" data-testid="task-detail-failure-error">{task.error}</div>}
                  </>
                )}
              </div>
            )}
          </div>

          {(savedArtifacts.length > 0 || task.saved_artifacts_unavailable) && (
            <div className={CARD + " p-t3 space-y-t2"} data-testid="task-detail-saved-files">
              <h3 className="text-body font-semibold text-ink">{t("tasks.detailSavedFiles")}</h3>
              {task.state === "cancelled" && savedArtifacts.length > 0 && <p className="text-caption text-muted">
                {t("tasks.detailSavedAfterStop")}
              </p>}
              {task.saved_artifacts_unavailable && <p role="status" className="text-caption text-muted">
                {t("tasks.detailSavedFilesUnavailable")}
              </p>}
              <ul className="flex flex-wrap gap-t2">
                {savedArtifacts.map(artifact => (
                  <li key={artifact.path}><button type="button" className={BUTTON} title={artifact.path}
                    onClick={() => setSavedFile(artifact)}>{artifact.name}</button></li>
                ))}
              </ul>
            </div>
          )}

          <div className={CARD + " p-t3 space-y-t2"} data-testid="task-detail-judgment">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-body font-semibold text-ink">{t("tasks.detailModeLabel")}</h3>
              <span className={CHIP + " border-line text-muted"} data-testid="task-detail-mode">
                {judgment?.mode === "selected" ? t("tasks.detailModeSelected")
                  : isWorkspaceActive ? t("taskDetail.workspaceActiveMode")
                    : judgment?.mode === "none" ? t("tasks.detailModeNone")
                      : t("tasks.detailModeLegacy")}
              </span>
            </div>

            {judgment?.mode === "legacy" && (
              <p className="text-caption text-muted" data-testid="task-detail-legacy-note">{t("tasks.detailLegacyNote")}</p>
            )}
            {judgment?.mode === "none" && (
              <p className="text-caption text-muted" data-testid="task-detail-none-note">{t("tasks.detailNoneNote")}</p>
            )}
            {isWorkspaceActive && (
              <p className="text-caption text-muted" data-testid="task-detail-workspace-active-note">
                {t("taskDetail.workspaceActiveNote")}
              </p>
            )}

            {hasWorkspaceActiveDetails && wsActive && (
              <div
                className="rounded-tok border border-line bg-paper/60 p-t3 space-y-t2 text-caption"
                data-testid="task-detail-workspace-active"
              >
                {!isWorkspaceActive && (
                  <h4 className="font-semibold text-ink">{t("taskDetail.workspaceActiveHeading")}</h4>
                )}
                <dl className="space-y-t1">
                  <div className="flex gap-t2">
                    <dt className="text-muted shrink-0">{t("tasks.detailAsset")}</dt>
                    <dd className="text-ink break-words">
                      <span data-testid="task-detail-asset-title">
                        {wsActive.title || wsActive.asset_id || t("taskDetail.workspaceActiveUnknownAsset")}
                      </span>
                      {wsActive.version && (
                        <>
                          {" · "}v<span data-testid="task-detail-asset-version">{wsActive.version}</span>
                        </>
                      )}
                    </dd>
                  </div>
                  {wsActive.asset_id && (
                    <div className="flex gap-t2">
                      <dt className="text-muted shrink-0">{t("kdnaLibrary.real.assetId")}</dt>
                      <dd className="text-ink break-all">
                        <code data-testid="task-detail-asset-id">{wsActive.asset_id}</code>
                      </dd>
                    </div>
                  )}
                  {wsActive.digest && (
                    <div className="flex gap-t2">
                      <dt className="text-muted shrink-0">{t("taskDetail.workspaceActiveDigest")}</dt>
                      <dd className="text-ink break-all">
                        <code data-testid="task-detail-workspace-digest">{shortSha256(wsActive.digest)}</code>
                      </dd>
                    </div>
                  )}
                </dl>

                <div className="space-y-t1" data-testid="task-detail-adopted-section">
                  <div className="font-medium text-ink">
                    {t("taskDetail.workspaceActiveAdoptedTitle", { count: wsAdopted.length })}
                  </div>
                  {wsAdopted.length === 0 ? (
                    <p className="text-muted" data-testid="task-detail-adopted-empty">
                      {t("taskDetail.workspaceActiveAdoptedEmpty")}
                    </p>
                  ) : (
                    <ul className="space-y-t1" data-testid="task-detail-adopted-list">
                      {wsAdopted.map((coord, idx) => {
                        const coordLabel = coord.judgment_id
                          ? coord.judgment_id
                          : [
                              coord.section,
                              coord.index !== undefined && coord.index !== null ? `#${coord.index}` : "",
                            ]
                              .filter(Boolean)
                              .join(" · ");
                        return (
                          <li
                            key={`${coord.section || "coord"}-${coord.index ?? idx}-${coord.digest || idx}`}
                            className="flex flex-wrap items-center gap-t2 text-muted"
                            data-testid={`task-detail-adopted-item-${idx}`}
                          >
                            <code className="text-ink">{coordLabel || `#${idx + 1}`}</code>
                            {coord.title && <span className="text-ink">{coord.title}</span>}
                            {coord.digest && (
                              <code className="text-faint">{shortSha256(coord.digest)}</code>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </div>
              </div>
            )}

            {judgment?.mode === "selected" && judgment.asset && (
              <>
                <dl className="text-caption">
                  <div className="flex gap-t2">
                    <dt className="text-muted shrink-0">{t("tasks.detailAsset")}</dt>
                    <dd className="text-ink break-words">
                      <span data-testid="task-detail-asset-title">{judgment.asset.title || judgment.asset.asset_id}</span>
                      {" · "}v<span data-testid="task-detail-asset-version">{judgment.asset.version}</span>
                    </dd>
                  </div>
                </dl>

                {protectedReceipt && (
                  <div
                    className="rounded-tok border border-accent/35 bg-accent-soft/60 p-t2 space-y-t2 text-caption"
                    data-testid="task-detail-protected-receipt"
                  >
                    <div className="flex flex-wrap items-center gap-t2">
                      <span
                        className="inline-flex items-center gap-1 rounded-pill border border-accent/40 bg-panel px-t2 py-0.5 font-medium text-accent"
                        data-testid="task-detail-protected-badge"
                      >
                        <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" aria-hidden="true">
                          <rect x="4" y="11" width="16" height="10" rx="2" />
                          <path d="M8 11V7a4 4 0 0 1 8 0v4" />
                        </svg>
                        <span>
                          {zh ? "已按单次任务授权 · 零明文落盘" : "Authorized for single task · Zero plaintext persisted"}
                        </span>
                      </span>
                    </div>
                    <dl className="space-y-t1 text-muted">
                      <div className="flex gap-t2">
                        <dt className="shrink-0">{zh ? "出站模型" : "Outbound model"}</dt>
                        <dd className="text-ink break-all">
                          <code data-testid="task-detail-protected-target">
                            {protectedReceipt.target_provider} / {protectedReceipt.target_model}
                          </code>
                        </dd>
                      </div>
                      <div className="flex gap-t2">
                        <dt className="shrink-0">{zh ? "解锁方式" : "Unlock method"}</dt>
                        <dd className="text-ink" data-testid="task-detail-protected-unlock">
                          {unlockMethodLabel(protectedReceipt.unlock_method, i18n.language)}
                        </dd>
                      </div>
                      <div className="flex gap-t2">
                        <dt className="shrink-0">{zh ? "授权回执" : "Auth receipt"}</dt>
                        <dd className="text-ink break-all">
                          <code data-testid="task-detail-protected-receipt-id">
                            {protectedReceipt.authorization_receipt_id}
                          </code>
                        </dd>
                      </div>
                      <div className="flex gap-t2">
                        <dt className="shrink-0">{zh ? "资产摘要" : "Asset SHA-256"}</dt>
                        <dd className="text-ink break-all">
                          <code data-testid="task-detail-protected-sha">
                            {shortSha256(protectedReceipt.protected_asset_sha256)}
                          </code>
                        </dd>
                      </div>
                      <div className="flex gap-t2">
                        <dt className="shrink-0">{zh ? "授权时间" : "Authorized at"}</dt>
                        <dd className="text-ink" data-testid="task-detail-protected-at">
                          {protectedReceipt.authorized_at}
                        </dd>
                      </div>
                      <div className="flex gap-t2">
                        <dt className="shrink-0">{zh ? "明文持久化" : "Plaintext persisted"}</dt>
                        <dd className="text-ink" data-testid="task-detail-protected-plaintext">
                          {zh ? "否（零明文落盘）" : "No (zero plaintext persisted)"}
                        </dd>
                      </div>
                    </dl>
                  </div>
                )}

                <TaskJudgmentReadScope judgment={judgment} />
                <p className="text-caption text-muted">{t("tasks.detailBodyHint")}</p>
                <button type="button"
                  className={BUTTON}
                  data-testid="task-detail-body-open"
                  disabled={!selectedEntry}
                  onClick={() => selectedEntry && onOpenBody(selectedEntry, judgment.selection ?? undefined)}>
                  {t("tasks.detailBodyOpen")}
                </button>

                <details className="space-y-t2 text-caption text-muted">
                  <summary>{t("tasks.detailRead")}</summary>
                  <dl className="space-y-t1">
                    <div className="flex gap-t2">
                      <dt className="shrink-0">{t("kdnaLibrary.real.assetId")}</dt>
                      <dd className="break-all text-ink"><code data-testid="task-detail-asset-id">{judgment.asset.asset_id}</code></dd>
                    </div>
                    <div className="flex gap-t2">
                      <dt className="text-muted shrink-0">{t("tasks.detailChannel")}</dt>
                      <dd className="text-ink"><code data-testid="task-detail-channel">{judgment.read?.channel || "unknown"}</code>
                        {" · "}<code data-testid="task-detail-read-status">{judgment.read?.status || "unknown"}</code></dd>
                    </div>
                    <div className="flex gap-t2">
                      <dt className="text-muted shrink-0">{t("tasks.detailSnapshot")}</dt>
                      <dd className="text-ink break-words"><code data-testid="task-detail-snapshot">{judgment.read?.snapshot_id || "unknown"}</code></dd>
                    </div>
                    <div className="flex gap-t2">
                      <dt className="text-muted shrink-0">{t("tasks.detailReceipt")}</dt>
                      <dd className="text-ink break-words"><code data-testid="task-detail-receipt">{receiptId(judgment.read?.receipt) || "unknown"}</code></dd>
                    </div>
                    <div className="flex gap-t2">
                      <dt className="text-muted shrink-0">{t("tasks.detailContentSha")}</dt>
                      <dd className="text-ink break-all"><code data-testid="task-detail-content-sha">{judgment.hashes?.content_sha256 || "unknown"}</code></dd>
                    </div>
                    <div className="flex gap-t2">
                      <dt className="text-muted shrink-0">{t("tasks.detailBlockSha")}</dt>
                      <dd className="text-ink break-all"><code data-testid="task-detail-block-sha">{judgment.hashes?.prepared_block_sha256 || "unknown"}</code></dd>
                    </div>
                    <div className="flex gap-t2">
                      <dt className="text-muted shrink-0">{t("tasks.detailBytes")}</dt>
                      <dd className="text-ink"><code data-testid="task-detail-bytes">{String(judgment.hashes?.bytes ?? "unknown")}</code></dd>
                    </div>
                  </dl>
                  <div className="mt-t1 break-all" data-testid="task-detail-read">
                    {JSON.stringify({
                      tuple: judgment.read?.tuple ?? null,
                      budget: judgment.read?.budget ?? null,
                      diagnostics: judgment.read?.diagnostics ?? [],
                      body_bytes: judgment.read?.body_bytes ?? null,
                      prepared_context_format: judgment.hashes?.format,
                      asset_sha256: judgment.read?.asset_sha256 ?? null,
                    })}
                  </div>

                  <div className="space-y-t1">
                    <h4>{t("tasks.detailAttempts")}</h4>
                    {(judgment.attempts || []).length === 0 && (
                      <p className="text-faint" data-testid="task-detail-no-attempts">{t("tasks.detailNoAttempts")}</p>
                    )}
                    {(judgment.attempts || []).map((attempt) => (
                      <div key={`${attempt.n}-${attempt.at}`} className="break-all"
                        data-testid={`task-detail-attempt-${attempt.n}`}>
                        {t("tasks.detailAttempt", { n: attempt.n })} · {attempt.at}
                        {attempt.session_id ? ` · ${attempt.session_id}` : ""}
                        <br />
                        content: <code>{attempt.content_sha256 || "unknown"}</code>
                        <br />
                        block: <code>{attempt.prepared_block_sha256 || "unknown"}</code> · {attempt.bytes ?? "unknown"} B
                        <br />
                        snapshot: <code>{attempt.read?.snapshot_id || "unknown"}</code> · receipt: <code>{attempt.read?.receipt_id || "unknown"}</code>
                      </div>
                    ))}
                  </div>
                </details>
              </>
            )}

            {judgment?.mode !== "selected" && !isWorkspaceActive && (
              <p className="text-caption text-faint" data-testid="task-detail-body-unavailable">
                {t("tasks.detailBodyUnavailable")}
              </p>
            )}
          </div>
        </>
      )}
    </section>
  );
}
