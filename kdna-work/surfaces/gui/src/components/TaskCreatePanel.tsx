import { useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { createTask, type TaskActionResult, type TaskJudgmentSelection } from "../api";
import {
  previewProtectedTaskAuthorization,
  verifyProtectedTaskAuthorization,
  type ProtectedTaskAuthorizationRequest,
  type ProtectedTaskPreviewResult,
} from "../api/protectedTask";
import { FolderGate } from "./FolderGate";
import { TaskJudgmentPicker, taskJudgmentErrorKey, type TaskJudgmentChoice } from "./TaskJudgmentPicker";
import { CARD } from "./kdna-ui";

/** The explicit desktop task-creation panel (F3-2).
 *
 * The phone hub stays history-first: this panel only exists after the explicit
 * "New task" action, and it cannot dispatch until the user either picks a real
 * enabled asset version + judgment ids or says "do not use judgments" explicitly.
 * It never falls back to the legacy behavior by inaction.
 */
export function TaskCreatePanel({
  maxJudgmentIds,
  defaultWorkspace,
  allowProtected = false,
  targetProvider,
  targetModel,
  onPreviewProtectedAuthorization,
  onVerifyProtectedAuthorization,
  onCancel,
  onCreated,
}: {
  maxJudgmentIds: number;
  defaultWorkspace?: string | null;
  allowProtected?: boolean;
  targetProvider?: string;
  targetModel?: string;
  onPreviewProtectedAuthorization?: (selection: TaskJudgmentSelection) => Promise<ProtectedTaskPreviewResult>;
  onVerifyProtectedAuthorization?: (
    selection: TaskJudgmentSelection,
    authorization: ProtectedTaskAuthorizationRequest,
  ) => Promise<{ ok: boolean; code?: string; error?: string }>;
  onCancel: () => void;
  onCreated: (result: TaskActionResult) => void;
}) {
  const { t } = useTranslation();
  const [text, setText] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const submitClaim = useRef(false);
  const [workspaceOverride, setWorkspaceOverride] = useState<string | null>();
  const [pickingWorkspace, setPickingWorkspace] = useState(false);
  const [protectedAuthorization, setProtectedAuthorization] = useState<ProtectedTaskAuthorizationRequest | null>(null);
  const workspace = workspaceOverride === undefined ? defaultWorkspace : workspaceOverride;
  const needsWorkspace = workspace === null;
  const [error, setError] = useState<{ messageKey: string; code?: string } | null>(null);
  const submit = async (selection: TaskJudgmentChoice) => {
    const draft = text.trim();
    if (submitClaim.current || needsWorkspace || !draft || draft.length > 120) return;
    submitClaim.current = true;
    setSubmitting(true);
    setError(null);
    try {
      const result = await createTask(
        draft,
        selection,
        workspace ?? undefined,
        protectedAuthorization,
      );
      if (!result.ok) {
        const workspaceError = result.code === "task_workspace_required" || result.code === "task_workspace_invalid";
        if (workspaceError) setWorkspaceOverride(null);
        setError({
          messageKey: workspaceError ? "tasks.createWorkspaceUnavailable"
            : taskJudgmentErrorKey(result.code) ?? "tasks.createFailed", code: result.code,
        });
        return;
      }
      setProtectedAuthorization(null);
      onCreated(result);
    } catch {
      setError({ messageKey: "tasks.sendFailed" });
    } finally {
      submitClaim.current = false;
      setSubmitting(false);
    }
  };

  return (
    <section className={CARD + " p-t4 space-y-t3"} data-testid="tasks-create-panel">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h2 className="text-body font-semibold text-ink">{t("tasks.createTitle")}</h2>
          <p className="text-caption text-muted mt-t1">{t("tasks.createIntro")}</p>
        </div>
        <button type="button" className="text-caption text-muted" disabled={submitting}
          onClick={onCancel} data-testid="tasks-create-cancel">
          {t("tasks.cancel")}
        </button>
      </div>

      <label className="block text-caption text-muted" htmlFor="task-create-text-input">{t("tasks.createTextLabel")}</label>
      <textarea
        id="task-create-text-input"
        className="w-full rounded-tok border border-line bg-transparent p-t2 text-body text-ink"
        rows={3}
        maxLength={120}
        disabled={submitting}
        value={text}
        data-testid="tasks-create-text"
        placeholder={t("tasks.createTextPlaceholder")}
        onChange={(event) => { setText(event.target.value); setError(null); }}
      />
      <div className="text-caption text-faint">{text.trim().length}/120</div>

      {workspace !== undefined && <div className="space-y-t1">
        <div className="text-caption text-muted">{t("tasks.createWorkspaceLabel")}</div>
        {workspace ? <p className="text-caption text-ink break-all">{workspace}</p>
          : <p className="text-caption text-muted">{t("tasks.createWorkspacePrompt")}</p>}
        <button type="button" className="text-caption px-t3 py-t2 rounded-tok border border-line text-ink"
          disabled={submitting} data-testid="tasks-create-workspace" onClick={event => {
            event.currentTarget.focus({ preventScroll: true });
            setPickingWorkspace(true);
          }}>
          {t(workspace ? "tasks.createWorkspaceChange" : "tasks.createWorkspaceChoose")}
        </button>
      </div>}
      {pickingWorkspace && createPortal(<FolderGate selectOnly onCancel={() => setPickingWorkspace(false)}
        onChoose={path => { setWorkspaceOverride(path); setError(null); setPickingWorkspace(false); }} />, document.body)}

      <TaskJudgmentPicker
        maxJudgmentIds={maxJudgmentIds}
        disabled={submitting}
        testPrefix="tasks-create"
        allowProtected={allowProtected}
        targetProvider={targetProvider}
        targetModel={targetModel}
        onPreviewProtectedAuthorization={
          onPreviewProtectedAuthorization ??
          ((sel) =>
            previewProtectedTaskAuthorization({
              selection: sel,
              target_provider: targetProvider,
              target_model: targetModel,
            }))
        }
        onVerifyProtectedAuthorization={
          onVerifyProtectedAuthorization ??
          ((sel, auth) =>
            verifyProtectedTaskAuthorization({
              selection: sel,
              protected_authorization: auth,
              target_provider: auth.target_provider,
              target_model: auth.target_model,
            }))
        }
        onProtectedAuthorizationChange={setProtectedAuthorization}
        onChange={() => setError(null)}
      >
        {(selection, hasMode) => <>
          {error && (
            <div className="text-caption">
              <p role="alert" className="text-danger" data-testid="tasks-create-error">
                {t(error.messageKey)}
              </p>
              {error.code && <details className="text-muted">
                <summary>{t("tasks.technicalInfo")}</summary>
                <code className="break-all">{error.code}</code>
              </details>}
            </div>
          )}
          <div className="flex items-center gap-t2">
            <button type="button" className="text-caption px-t3 py-t2 rounded-tok border border-line text-ink disabled:opacity-40"
              disabled={submitting || needsWorkspace || !selection || !text.trim() || text.trim().length > 120} data-testid="tasks-create-submit" onClick={() => selection && void submit(selection)}>
              {submitting ? t("tasks.createSending") : t("tasks.createSend")}
            </button>
            {!hasMode && <span className="text-caption text-faint" data-testid="tasks-create-mode-hint">{t("tasks.createModeRequired")}</span>}
          </div>
        </>}
      </TaskJudgmentPicker>
    </section>
  );
}
