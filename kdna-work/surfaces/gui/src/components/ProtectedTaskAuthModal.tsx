import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { LibraryAssetEntry } from "../api";
import { passwordSlot } from "./KdnaPersonalCopy";
import {
  isZhLocale,
  protectedTaskErrorMessage,
  shortSha256,
  type ProtectedTaskAuthorizationRequest,
  type ProtectedUnlockMethod,
} from "../api/protectedTask";
import "./ProtectedTaskAuthModal.css";

export interface ProtectedJudgmentOption {
  judgment_id: string;
  focus?: string;
}

export interface ProtectedTaskAuthModalProps {
  open: boolean;
  asset: LibraryAssetEntry;
  selectedJudgments: ProtectedJudgmentOption[];
  targetProvider: string;
  targetModel: string;
  deviceKeyAvailable?: boolean;
  hasRecovery?: boolean;
  recoverySlotIndex?: number | null;
  initialRecoveryCode?: string;
  initialPassword?: string;
  verifying?: boolean;
  errorCode?: string;
  errorMessage?: string;
  onConfirm: (authorization: ProtectedTaskAuthorizationRequest) => void | Promise<void>;
  onCancel: () => void;
}

const COPY = {
  zh: {
    title: "单次任务显式授权确认",
    subtitle: "个人加密判断默认锁定，仅在你明确确认后为本次任务临时解锁。",
    stepAsset: "将要临时解锁的加密资产与判断条目",
    stepTarget: "本次精读正文将发送给的模型",
    stepPromise: "零明文落盘承诺与披露确认",
    targetNote: "仅限本次任务出站；若切换模型或提供商，授权将自动失效。",
    targetMissing: "尚未配置当前任务目标模型，请先在设置中配置模型后再授权。",
    digestMissing: "缺少可校验的加密资产摘要（sha256），无法完成安全授权。",
    promiseLead: "明文仅用于本次请求，不写入任务记录或磁盘日志。",
    promiseDetail: "任务历史仅保存脱敏的密码学授权回执（摘要、判断条目编号、目标模型与解锁方式），不保存正文、口令或恢复码。",
    unlockLabel: "临时解锁方式",
    methodDevice: "本机钥匙串设备密钥",
    methodRecovery: "恢复码（仅内存）",
    methodPassword: "口令（仅内存）",
    recoveryPlaceholder: "输入恢复码（仅驻留本次内存，用后即毁）",
    passwordPlaceholder: "输入解锁口令（仅驻留本次内存，用后即毁）",
    acknowledge: (target: string) =>
      `我已知晓并授权：仅本次任务临时解锁所选加密判断，并将精读正文发送给 ${target}。`,
    cancel: "取消",
    confirm: "确认单次授权",
    confirming: "校验中…",
    encryptedBadge: "个人加密",
  },
  en: {
    title: "Single-Task Encrypted Authorization",
    subtitle: "Personal encrypted judgments stay locked until you explicitly authorize one task.",
    stepAsset: "Encrypted asset and selected judgments to unlock",
    stepTarget: "Exact outbound model receiving the judgment text",
    stepPromise: "Zero-plaintext persistence commitment",
    targetNote: "Bound strictly to this single task. Switching provider or model invalidates authorization.",
    targetMissing: "No active target model is configured. Configure a model before authorizing.",
    digestMissing: "Missing verifiable asset digest (sha256); authorization cannot proceed safely.",
    promiseLead: "Plaintext is used only for this single request and is never written to task records or disk logs.",
    promiseDetail: "Task history stores only a sanitized cryptographic receipt (asset digest, judgment IDs, target model, and unlock method) — never plaintext, passwords, or recovery codes.",
    unlockLabel: "Temporary unlock method",
    methodDevice: "Device Keychain key",
    methodRecovery: "Recovery code (memory only)",
    methodPassword: "Password (memory only)",
    recoveryPlaceholder: "Enter recovery code (in memory only, cleared after use)",
    passwordPlaceholder: "Enter unlock password (in memory only, cleared after use)",
    acknowledge: (target: string) =>
      `I acknowledge and authorize unlocking the selected encrypted judgments for this single task and sending their text to ${target}.`,
    cancel: "Cancel",
    confirm: "Authorize for this task",
    confirming: "Verifying…",
    encryptedBadge: "Encrypted",
  },
} as const;

export function ProtectedTaskAuthModal({
  open,
  asset,
  selectedJudgments,
  targetProvider,
  targetModel,
  deviceKeyAvailable,
  hasRecovery,
  recoverySlotIndex,
  initialRecoveryCode,
  initialPassword,
  verifying = false,
  errorCode,
  errorMessage,
  onConfirm,
  onCancel,
}: ProtectedTaskAuthModalProps) {
  const { i18n } = useTranslation();
  const zh = isZhLocale(i18n.language);
  const copy = zh ? COPY.zh : COPY.en;
  const headingId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);

  const inferredDeviceKey =
    deviceKeyAvailable !== undefined
      ? deviceKeyAvailable
      : Boolean(asset.protection?.key_ref?.account);
  const inferredRecovery =
    hasRecovery !== undefined
      ? hasRecovery
      : Boolean(asset.protection?.has_recovery);
  const resolvedRecoverySlot =
    recoverySlotIndex !== undefined
      ? recoverySlotIndex
      : asset.protection?.recovery_slot_index;
  const originalPasswordSlot = passwordSlot(asset.protection?.slots);

  const defaultMethod: ProtectedUnlockMethod = inferredDeviceKey
    ? "device_key"
    : inferredRecovery
      ? "recovery_code"
      : "password";

  const [disclosureAcknowledged, setDisclosureAcknowledged] = useState(false);
  const [unlockMethod, setUnlockMethod] = useState<ProtectedUnlockMethod>(defaultMethod);
  const [secretInput, setSecretInput] = useState(initialRecoveryCode || "");
  const [localError, setLocalError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) {
      setDisclosureAcknowledged(false);
      setSecretInput("");
      setLocalError(null);
      return;
    }
    setDisclosureAcknowledged(false);
    setLocalError(null);
    if (initialPassword) {
      setUnlockMethod("password");
      setSecretInput(initialPassword);
    } else if (initialRecoveryCode && !inferredDeviceKey) {
      setUnlockMethod("recovery_code");
      setSecretInput(initialRecoveryCode);
    } else {
      setUnlockMethod(defaultMethod);
      setSecretInput(initialRecoveryCode || "");
    }
  }, [open, asset.asset_id, asset.version, initialRecoveryCode, initialPassword]);

  // If authoritative server preview updates deviceKeyAvailable or target while open,
  // re-evaluate disclosure / unlock method cleanly without silently leaving an unavailable slot selected.
  useEffect(() => {
    if (!open) return;
    if (!inferredDeviceKey && unlockMethod === "device_key") {
      setUnlockMethod(inferredRecovery ? "recovery_code" : "password");
    }
  }, [open, inferredDeviceKey, inferredRecovery, unlockMethod]);

  useEffect(() => {
    if (!open) return;
    setDisclosureAcknowledged(false);
  }, [open, targetProvider, targetModel]);

  const handleCloseRef = useRef<() => void>(() => {});
  const handleClose = () => {
    setSecretInput("");
    setDisclosureAcknowledged(false);
    setLocalError(null);
    onCancel();
  };
  handleCloseRef.current = handleClose;

  // Nested sub-modal focus & Escape handling: intentionally avoids `usePanelDialog`'s
  // global `OPEN_PANEL` broadcast so opening this modal inside `WorkJudgmentControl`
  // never closes or unmounts its parent picker dialog.
  useEffect(() => {
    if (!open) return;
    const prev = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    dialogRef.current?.focus({ preventScroll: true });
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        handleCloseRef.current();
        return;
      }
      if (event.key === "Tab") {
        const dialog = dialogRef.current;
        if (!dialog) return;
        const focusable = Array.from(
          dialog.querySelectorAll<HTMLElement>(
            'button, a[href], input, textarea, select, [tabindex]:not([tabindex="-1"])',
          ),
        ).filter(
          (el) =>
            el.tabIndex >= 0 &&
            !el.hidden &&
            !el.hasAttribute("disabled") &&
            el.getAttribute("aria-disabled") !== "true",
        );
        if (!focusable.length) {
          event.preventDefault();
          event.stopPropagation();
          dialog.focus();
          return;
        }
        const active = document.activeElement as HTMLElement | null;
        const idx = active ? focusable.indexOf(active) : -1;
        if (event.shiftKey) {
          if (idx <= 0) {
            event.preventDefault();
            event.stopPropagation();
            focusable[focusable.length - 1].focus();
          }
        } else if (idx < 0 || idx === focusable.length - 1) {
          event.preventDefault();
          event.stopPropagation();
          focusable[0].focus();
        }
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => {
      window.removeEventListener("keydown", onKeyDown, true);
      if (prev && prev.isConnected) {
        prev.focus({ preventScroll: true });
      }
    };
  }, [open]);

  if (!open) return null;

  const normalizedProvider = targetProvider.trim().toLowerCase();
  const normalizedModel = targetModel.trim();
  const hasTarget = Boolean(normalizedProvider && normalizedModel);
  const targetDisplay = hasTarget ? `${normalizedProvider} / ${normalizedModel}` : "—";
  const assetSha = (asset.asset_sha256 || asset.sha256 || "").trim().toLowerCase();
  const hasValidSha = /^sha256:[0-9a-f]{64}$/.test(assetSha);
  const judgmentIds = selectedJudgments.map((item) => item.judgment_id).filter(Boolean);
  const needsSecret = unlockMethod !== "device_key";
  const secretValue = unlockMethod === "password" ? secretInput : secretInput.trim();

  const canConfirm =
    !verifying &&
    disclosureAcknowledged &&
    hasTarget &&
    hasValidSha &&
    judgmentIds.length > 0 &&
    (!needsSecret || secretValue.length > 0);

  const visibleError =
    localError ||
    (errorCode ? protectedTaskErrorMessage(errorCode, i18n.language) : errorMessage || null);

  const submit = () => {
    if (!canConfirm) return;
    setLocalError(null);
    const payload: ProtectedTaskAuthorizationRequest = {
      authorized: true,
      disclosure_acknowledged: true,
      asset_id: asset.asset_id,
      asset_version: asset.version,
      asset_sha256: assetSha,
      selected_judgment_ids: judgmentIds,
      target_provider: normalizedProvider,
      target_model: normalizedModel,
      unlock_method: unlockMethod,
    };
    if (unlockMethod === "recovery_code") {
      payload.recovery_code = secretValue;
      if (typeof resolvedRecoverySlot === "number") {
        payload.slot_index = resolvedRecoverySlot;
      }
    } else if (unlockMethod === "password") {
      payload.password = secretValue;
      if (originalPasswordSlot) payload.slot_index = originalPasswordSlot.index;
    }
    void onConfirm(payload);
  };

  const displayTitle = asset.label?.trim() || asset.title || asset.asset_id;

  return (
    <div className="pta-backdrop" data-testid="protected-auth-backdrop">
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={headingId}
        tabIndex={-1}
        className="pta-dialog"
        data-testid="protected-auth-modal"
      >
        <div className="pta-header">
          <div className="pta-header-main">
            <span className="pta-lock-mark" aria-hidden="true">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <rect x="4" y="11" width="16" height="10" rx="2" />
                <path d="M8 11V7a4 4 0 0 1 8 0v4" />
              </svg>
            </span>
            <div>
              <h2 id={headingId} className="pta-title" data-testid="protected-auth-title">
                {copy.title}
              </h2>
              <p className="pta-subtitle">{copy.subtitle}</p>
            </div>
          </div>
        </div>

        <section className="pta-section" data-testid="protected-auth-asset-section">
          <div className="pta-section-label">
            <span className="pta-step-num">1</span>
            <span>{copy.stepAsset}</span>
          </div>
          <div className="pta-asset-title" data-testid="protected-auth-asset-title">
            {displayTitle}
          </div>
          <div className="pta-asset-meta">
            <span className="pta-code">{copy.encryptedBadge}</span>
            <span className="pta-code">{asset.asset_id} · {asset.version}</span>
            {hasValidSha && (
              <span className="pta-code" data-testid="protected-auth-asset-sha">
                {shortSha256(assetSha)}
              </span>
            )}
          </div>
          {!hasValidSha && (
            <div className="pta-target-missing" role="alert" data-testid="protected-auth-sha-missing">
              {copy.digestMissing}
            </div>
          )}
          <ul className="pta-judgments" data-testid="protected-auth-judgments">
            {selectedJudgments.map((item) => (
              <li key={item.judgment_id} className="pta-judgment-item">
                <span>{item.focus?.trim() || item.judgment_id}</span>
                {item.focus?.trim() && <span className="pta-judgment-id">{item.judgment_id}</span>}
              </li>
            ))}
          </ul>
        </section>

        <section className="pta-section" data-testid="protected-auth-target-section">
          <div className="pta-section-label">
            <span className="pta-step-num">2</span>
            <span>{copy.stepTarget}</span>
          </div>
          {hasTarget ? (
            <>
              <div className="pta-target-row">
                <span className="pta-target-badge" data-testid="protected-auth-target-badge">
                  {targetDisplay}
                </span>
              </div>
              <p className="pta-promise-sub">{copy.targetNote}</p>
            </>
          ) : (
            <div className="pta-target-missing" role="alert" data-testid="protected-auth-target-missing">
              {copy.targetMissing}
            </div>
          )}
        </section>

        <section className="pta-promise" data-testid="protected-auth-promise-section">
          <div className="pta-section-label">
            <span className="pta-step-num">3</span>
            <span>{copy.stepPromise}</span>
          </div>
          <p className="pta-promise-text" data-testid="protected-auth-zero-plaintext">
            {copy.promiseLead}
          </p>
          <p className="pta-promise-sub">{copy.promiseDetail}</p>

          <div className="pta-unlock-row">
            <span className="pta-section-label">{copy.unlockLabel}</span>
            <div className="pta-method-pills">
              {inferredDeviceKey && (
                <button
                  type="button"
                  className="pta-pill"
                  aria-pressed={unlockMethod === "device_key"}
                  data-testid="protected-auth-method-device"
                  disabled={verifying}
                  onClick={() => { setUnlockMethod("device_key"); setSecretInput(""); }}
                >
                  {copy.methodDevice}
                </button>
              )}
              {inferredRecovery && (
                <button
                  type="button"
                  className="pta-pill"
                  aria-pressed={unlockMethod === "recovery_code"}
                  data-testid="protected-auth-method-recovery"
                  disabled={verifying}
                  onClick={() => setUnlockMethod("recovery_code")}
                >
                  {copy.methodRecovery}
                </button>
              )}
              <button
                type="button"
                className="pta-pill"
                aria-pressed={unlockMethod === "password"}
                data-testid="protected-auth-method-password"
                disabled={verifying}
                onClick={() => setUnlockMethod("password")}
              >
                {copy.methodPassword}
              </button>
            </div>
            {needsSecret && (
              <input
                type="password"
                autoComplete="off"
                spellCheck={false}
                className="pta-secret-input"
                value={secretInput}
                disabled={verifying}
                placeholder={unlockMethod === "recovery_code" ? copy.recoveryPlaceholder : copy.passwordPlaceholder}
                aria-label={unlockMethod === "recovery_code" ? copy.methodRecovery : copy.methodPassword}
                data-testid="protected-auth-secret-input"
                onChange={(event) => {
                  setSecretInput(event.target.value);
                  setLocalError(null);
                }}
              />
            )}
          </div>

          <label className="pta-check-row">
            <input
              type="checkbox"
              checked={disclosureAcknowledged}
              disabled={verifying}
              data-testid="protected-auth-disclosure-checkbox"
              onChange={(event) => setDisclosureAcknowledged(event.target.checked)}
            />
            <span>{copy.acknowledge(targetDisplay)}</span>
          </label>
        </section>

        {visibleError && (
          <div role="alert" className="pta-error" data-testid="protected-auth-error">
            {visibleError}
          </div>
        )}

        <div className="pta-footer">
          <button
            type="button"
            className="pta-btn-cancel"
            disabled={verifying}
            data-testid="protected-auth-cancel"
            onClick={handleClose}
          >
            {copy.cancel}
          </button>
          <button
            type="button"
            className="pta-btn-confirm"
            disabled={!canConfirm}
            data-testid="protected-auth-confirm"
            onClick={submit}
          >
            {verifying ? copy.confirming : copy.confirm}
          </button>
        </div>
      </div>
    </div>
  );
}
