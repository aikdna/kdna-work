import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { createTask, type TaskActionResult, type TaskJudgmentSelection } from "../api";
import {
  authorizeMobileJudgment,
  previewProtectedTaskAuthorization,
  verifyProtectedTaskAuthorization,
  type MobileJudgmentAuthorization,
  type ProtectedTaskAuthorizationRequest,
  type ProtectedTaskPreviewResult,
} from "../api/protectedTask";
import { getMobileDevicesSnapshot, type PairedMobileDevice } from "../api/mobileDevices";
import { AsyncNote } from "./AsyncState";
import { FolderGate } from "./FolderGate";
import { TaskJudgmentPicker, taskJudgmentErrorKey, type TaskJudgmentChoice } from "./TaskJudgmentPicker";
import { CARD } from "./kdna-ui";

const PHONE_ERRORS: Record<string, string> = {
  mobile_judgment_device_unavailable: "tasks.phoneAuthorization.deviceUnavailable",
  mobile_judgment_authorization_pending: "tasks.phoneAuthorization.alreadyPending",
};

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
  onPhoneAuthorized,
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
  onPhoneAuthorized?: (authorization: MobileJudgmentAuthorization) => void;
}) {
  const { t } = useTranslation();
  const phone = Boolean(onPhoneAuthorized);
  const [text, setText] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const submitClaim = useRef(false);
  const [workspaceOverride, setWorkspaceOverride] = useState<string | null>();
  const [pickingWorkspace, setPickingWorkspace] = useState(false);
  const [protectedAuthorization, setProtectedAuthorization] = useState<ProtectedTaskAuthorizationRequest | null>(null);
  const [devices, setDevices] = useState<PairedMobileDevice[] | null>(null);
  const [deviceId, setDeviceId] = useState("");
  const [deviceError, setDeviceError] = useState(false);
  const [deviceRefresh, setDeviceRefresh] = useState(0);
  const workspace = workspaceOverride === undefined ? defaultWorkspace : workspaceOverride;
  const needsWorkspace = workspace === null;
  const [error, setError] = useState<{ messageKey: string; code?: string } | null>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const phoneSelected = !!devices?.some(device => device.device_id === deviceId);
  const draft = text.trim();

  useEffect(() => {
    if (!phone) return;
    let current = true;
    setDevices(null);
    setDeviceError(false);
    void getMobileDevicesSnapshot()
      .then(snapshot => {
        if (current) setDevices(snapshot.devices.filter(device => device.state === "active" && device.public_key));
      })
      .catch(() => { if (current) setDeviceError(true); });
    return () => { current = false; };
  }, [phone, deviceRefresh]);

  useEffect(() => {
    if (phone) headingRef.current?.focus();
  }, [phone]);

  const readyToSubmit = (selection?: TaskJudgmentChoice) => Boolean(
    selection && !needsWorkspace && draft && draft.length <= 120 && (!phone || (
      phoneSelected && selection !== "none" && selection.judgment_ids.length === 1
      && protectedAuthorization
    )),
  );

  const showFailure = (code?: string) => {
    const workspaceError = code === "task_workspace_required" || code === "task_workspace_invalid"
      || code === "mobile_judgment_workspace_invalid";
    if (workspaceError) setWorkspaceOverride(null);
    setError({
      messageKey: workspaceError ? "tasks.createWorkspaceUnavailable"
        : (code ? PHONE_ERRORS[code] : undefined) ?? taskJudgmentErrorKey(code)
          ?? (phone ? "tasks.phoneAuthorization.failed" : "tasks.createFailed"),
      code,
    });
  };

  const submit = async (selection: TaskJudgmentChoice) => {
    if (submitClaim.current || !readyToSubmit(selection)) return;
    submitClaim.current = true;
    setSubmitting(true);
    setError(null);
    try {
      if (onPhoneAuthorized) {
        if (!protectedAuthorization || selection === "none") return;
        const result = await authorizeMobileJudgment({
          device_id: deviceId,
          text: draft,
          workspace: workspace ?? undefined,
          selection,
          protected_authorization: protectedAuthorization,
        });
        if (result.ok && result.authorization) {
          setProtectedAuthorization(null);
          onPhoneAuthorized(result.authorization);
        } else {
          showFailure(result.code);
        }
        return;
      }
      const result = await createTask(
        draft,
        selection,
        workspace ?? undefined,
        protectedAuthorization,
      );
      if (!result.ok) {
        showFailure(result.code);
        return;
      }
      setProtectedAuthorization(null);
      onCreated(result);
    } catch {
      setError({ messageKey: phone ? "tasks.phoneAuthorization.failed" : "tasks.sendFailed" });
    } finally {
      submitClaim.current = false;
      setSubmitting(false);
    }
  };

  return (
    <section className={CARD + " p-t4 space-y-t3"} data-testid={phone ? "tasks-phone-create-panel" : "tasks-create-panel"}>
      <div className="flex items-start justify-between gap-3">
        <div>
          <h2 ref={headingRef} tabIndex={phone ? -1 : undefined} className="text-body font-semibold text-ink">
            {t(phone ? "tasks.phoneAuthorization.title" : "tasks.createTitle")}
          </h2>
          <p className="text-caption text-muted mt-t1">{t(phone ? "tasks.phoneAuthorization.intro" : "tasks.createIntro")}</p>
        </div>
        <button type="button" className="text-caption text-muted" disabled={submitting}
          onClick={onCancel} data-testid="tasks-create-cancel">
          {t("tasks.cancel")}
        </button>
      </div>

      {phone && <div className="space-y-t1">
        {deviceError ? (
          <AsyncNote kind="error" text={t("tasks.phoneAuthorization.deviceLoadFailed")}
            onRetry={() => setDeviceRefresh(current => current + 1)} />
        ) : devices === null ? (
          <AsyncNote kind="loading" />
        ) : devices.length === 0 ? (
          <p className="text-caption text-muted" role="status">{t("tasks.phoneAuthorization.noDevices")}</p>
        ) : (
          <label className="block text-caption text-muted">
            {t("tasks.phoneAuthorization.device")}
            <select className="mt-t1 block w-full rounded-tok border border-line bg-panel p-t2 text-body text-ink"
              disabled={submitting} value={phoneSelected ? deviceId : ""} data-testid="tasks-phone-device"
              onChange={event => { setDeviceId(event.target.value); setError(null); }}>
              <option value="" disabled>{t("tasks.phoneAuthorization.chooseDevice")}</option>
              {devices.map(device => (
                <option key={device.device_id} value={device.device_id}>{device.display_name || device.device_id}</option>
              ))}
            </select>
          </label>
        )}
      </div>}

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
        maxJudgmentIds={phone ? 1 : maxJudgmentIds}
        disabled={submitting}
        testPrefix="tasks-create"
        allowProtected={allowProtected}
        protectedOnly={phone}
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
              disabled={submitting || !readyToSubmit(selection)} data-testid="tasks-create-submit" onClick={() => selection && void submit(selection)}>
              {phone ? t(submitting ? "tasks.phoneAuthorization.authorizing" : "tasks.phoneAuthorization.submit")
                : t(submitting ? "tasks.createSending" : "tasks.createSend")}
            </button>
            {!hasMode && <span className="text-caption text-faint" data-testid="tasks-create-mode-hint">{t("tasks.createModeRequired")}</span>}
          </div>
        </>}
      </TaskJudgmentPicker>
    </section>
  );
}
