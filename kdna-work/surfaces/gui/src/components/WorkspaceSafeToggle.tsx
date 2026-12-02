import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  DEFAULT_WORKSPACE_SAFE_BOUNDARIES,
  getWorkspaceSafeStatus,
  isZhLocale,
  setWorkspaceSafeProfile,
  type WorkspaceSafeProfileName,
  type WorkspaceSafeStatusResponse,
} from "../api/workspaceSafe";
import "./WorkspaceSafeToggle.css";

export interface WorkspaceSafeToggleProps {
  sessionId?: string;
  persist?: boolean;
  compact?: boolean;
  cardPlacement?: "popover" | "inline";
  initialStatus?: WorkspaceSafeStatusResponse;
  onChange?: (status: WorkspaceSafeStatusResponse) => void;
}

const COPY = {
  zh: {
    groupAria: "工作区安全自主档控制",
    safeLabel: "工作区安全自主",
    standardLabel: "标准确认",
    taglineSafe: "工作区内自动读写 · 联网/删改/工作区外仍须确认",
    taglineStandard: "写入与终端命令逐条确认 · 开启安全自主可减少工作区内打断",
    boundaryBtn: "边界",
    boundaryBtnAria: "查看安全自主边界说明",
    cardTitle: "安全自主边界说明",
    badgeSafe: "自主档已开",
    badgeStandard: "标准确认档",
    allowedHeading: "工作区内自动放行",
    approvalHeading: "始终强制人工审批（不可放松）",
    sandboxUnavailable:
      "当前环境未检测到本机 Seatbelt 沙箱，终端命令仍会保持人工确认，不会静默降级。",
    saving: "正在切换…",
    errorPrefix: "无法切换安全自主档",
    errorProtected: "受保护会话为只读状态，不可更改安全自主档。",
  },
  en: {
    groupAria: "Workspace Safe autonomy profile control",
    safeLabel: "Workspace Safe",
    standardLabel: "Standard",
    taglineSafe: "Auto read/write in workspace · Network, deletes & outside paths still ask",
    taglineStandard: "Ask on writes & shell commands · Turn on Workspace Safe to reduce in-workspace prompts",
    boundaryBtn: "Bounds",
    boundaryBtnAria: "View Workspace Safe security boundaries",
    cardTitle: "Workspace Safe Boundaries",
    badgeSafe: "Workspace Safe",
    badgeStandard: "Standard",
    allowedHeading: "Allowed automatically in workspace",
    approvalHeading: "Always requires manual approval (fail-closed)",
    sandboxUnavailable:
      "Local Seatbelt sandbox is unavailable on this host. Shell commands continue to require manual confirmation.",
    saving: "Updating…",
    errorPrefix: "Could not switch Workspace Safe profile",
    errorProtected: "This protected session is read-only and cannot change autonomy profile.",
  },
} as const;

const PROTECTED_ERROR_CODES = new Set([
  "assistant_session_unavailable",
  "assistant_project_session_read_only",
]);

export function WorkspaceSafeToggle({
  sessionId,
  persist,
  compact = false,
  cardPlacement = "popover",
  initialStatus,
  onChange,
}: WorkspaceSafeToggleProps) {
  const { i18n } = useTranslation();
  const zh = isZhLocale(i18n.language);
  const copy = zh ? COPY.zh : COPY.en;
  const cardId = useId();
  const rootRef = useRef<HTMLDivElement>(null);

  const [status, setStatus] = useState<WorkspaceSafeStatusResponse | null>(
    initialStatus ?? null,
  );
  const [loading, setLoading] = useState(!initialStatus);
  const [saving, setSaving] = useState(false);
  const [open, setOpen] = useState(false);
  const [errorCode, setErrorCode] = useState<string>("");

  const profile: WorkspaceSafeProfileName = status?.profile ?? "standard";
  const isSafe = profile === "workspace_safe";

  const refresh = useCallback(async () => {
    setLoading(true);
    setErrorCode("");
    try {
      const next = await getWorkspaceSafeStatus(sessionId ? { sessionId } : undefined);
      setStatus(next);
    } catch (err) {
      setErrorCode(err instanceof Error ? err.message : "load_failed");
    } finally {
      setLoading(false);
    }
  }, [sessionId]);

  useEffect(() => {
    if (initialStatus) {
      setStatus(initialStatus);
      setLoading(false);
      return;
    }
    let active = true;
    setLoading(true);
    setErrorCode("");
    getWorkspaceSafeStatus(sessionId ? { sessionId } : undefined)
      .then((next) => {
        if (active) setStatus(next);
      })
      .catch((err) => {
        if (active) setErrorCode(err instanceof Error ? err.message : "load_failed");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [sessionId, initialStatus]);

  useEffect(() => {
    if (!open || cardPlacement !== "popover") return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    const onPointerDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("mousedown", onPointerDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("mousedown", onPointerDown);
    };
  }, [open, cardPlacement]);

  const toggleProfile = async () => {
    if (saving || loading) return;
    const nextProfile: WorkspaceSafeProfileName = isSafe ? "standard" : "workspace_safe";
    setSaving(true);
    setErrorCode("");
    try {
      const updated = await setWorkspaceSafeProfile({
        profile: nextProfile,
        sessionId,
        persist,
      });
      setStatus(updated);
      onChange?.(updated);
    } catch (err) {
      setErrorCode(err instanceof Error ? err.message : "update_failed");
    } finally {
      setSaving(false);
    }
  };

  const summary = status?.summary ?? DEFAULT_WORKSPACE_SAFE_BOUNDARIES[profile];
  const allowedItems = summary.allowed_automatically;
  const approvalItems = summary.always_requires_approval;
  const tagline = isSafe ? copy.taglineSafe : copy.taglineStandard;
  const sandboxNotice =
    isSafe && status?.sandbox_available === false ? copy.sandboxUnavailable : "";

  const errorMessage = errorCode
    ? PROTECTED_ERROR_CODES.has(errorCode)
      ? copy.errorProtected
      : `${copy.errorPrefix} (${errorCode})`
    : "";

  return (
    <div
      ref={rootRef}
      className="ws-safe-root"
      role="group"
      aria-label={copy.groupAria}
      data-testid="workspace-safe-toggle"
      data-profile={profile}
    >
      <div className="ws-safe-bar" data-active={isSafe ? "true" : "false"}>
        <button
          type="button"
          role="switch"
          aria-checked={isSafe}
          aria-busy={saving || loading}
          aria-describedby={open ? cardId : undefined}
          className="ws-safe-switch"
          disabled={saving || loading}
          onClick={() => void toggleProfile()}
          data-testid="workspace-safe-switch"
        >
          <span className="ws-safe-dot" aria-hidden="true" />
          <span className="ws-safe-label">
            {saving ? copy.saving : isSafe ? copy.safeLabel : copy.standardLabel}
          </span>
          <span className="ws-safe-track" aria-hidden="true">
            <span className="ws-safe-thumb" />
          </span>
        </button>

        <button
          type="button"
          className="ws-safe-info-btn"
          aria-expanded={open}
          aria-controls={cardId}
          aria-label={copy.boundaryBtnAria}
          onClick={() => setOpen((prev) => !prev)}
          data-testid="workspace-safe-bounds-btn"
        >
          <span>{copy.boundaryBtn}</span>
          <span aria-hidden="true">{open ? "▴" : "▾"}</span>
        </button>
      </div>

      {!compact && (
        <p className="ws-safe-tagline" data-testid="workspace-safe-tagline">
          {tagline}
        </p>
      )}

      {errorMessage && (
        <p
          role="alert"
          className="ws-safe-error"
          data-testid="workspace-safe-error"
          onClick={() => void refresh()}
        >
          {errorMessage}
        </p>
      )}

      {open && (
        <div
          id={cardId}
          role="region"
          aria-label={copy.cardTitle}
          className="ws-safe-card"
          data-placement={cardPlacement}
          data-testid="workspace-safe-boundary-card"
        >
          <div className="ws-safe-card-head">
            <div>
              <h4 className="ws-safe-card-title">{copy.cardTitle}</h4>
              <p className="ws-safe-card-sub">
                {zh ? summary.tagline_zh : summary.tagline_en}
              </p>
            </div>
            <span
              className="ws-safe-mode-pill"
              data-active={isSafe ? "true" : "false"}
            >
              {isSafe ? copy.badgeSafe : copy.badgeStandard}
            </span>
          </div>

          {sandboxNotice && (
            <p className="ws-safe-notice" data-testid="workspace-safe-sandbox-notice">
              {sandboxNotice}
            </p>
          )}

          <div className="ws-safe-group">
            <h5 className="ws-safe-group-title" data-kind="allow">
              {copy.allowedHeading}
            </h5>
            <ul className="ws-safe-list" data-testid="workspace-safe-allowed-list">
              {allowedItems.map((item) => (
                <li key={item.id} className="ws-safe-list-item">
                  <span className="ws-safe-bullet" data-kind="allow" aria-hidden="true">
                    ✓
                  </span>
                  <span>{zh ? item.zh : item.en}</span>
                </li>
              ))}
            </ul>
          </div>

          <div className="ws-safe-group">
            <h5 className="ws-safe-group-title" data-kind="ask">
              {copy.approvalHeading}
            </h5>
            <ul className="ws-safe-list" data-testid="workspace-safe-approval-list">
              {approvalItems.map((item) => (
                <li key={item.id} className="ws-safe-list-item">
                  <span className="ws-safe-bullet" data-kind="ask" aria-hidden="true">
                    !
                  </span>
                  <span>{zh ? item.zh : item.en}</span>
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}
    </div>
  );
}
