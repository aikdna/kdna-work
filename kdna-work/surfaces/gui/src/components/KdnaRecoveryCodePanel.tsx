import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";

export type RecoveryVerifyState = "checking" | "ok" | "failed" | "unavailable" | null;

/**
 * One-time recovery-code surface. The code is held only in the caller's React
 * state; this component never persists, logs, or sends it anywhere.
 */
export function KdnaRecoveryCodePanel({
  code,
  assetId,
  version,
  verify,
  onVerifyAgain,
  onConfirm,
  onRequestClose,
  busy = false,
}: {
  code: string;
  assetId: string;
  version: string;
  verify: RecoveryVerifyState;
  onVerifyAgain?: () => void;
  onConfirm: () => void;
  onRequestClose: () => void;
  busy?: boolean;
}) {
  const { t } = useTranslation();
  const [saved, setSaved] = useState(false);
  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState("");

  const copy = async () => {
    setCopyError("");
    try {
      if (!navigator.clipboard?.writeText) throw new Error("clipboard unavailable");
      await navigator.clipboard.writeText(code);
      setCopied(true);
    } catch {
      setCopied(false);
      setCopyError(t("kdnaPersonal.recoveryCopyFailed"));
    }
  };

  const blocked = verify === "failed" || verify === "checking" || busy;

  return (
    <section className="kdna-personal-recovery" data-testid="kdna-recovery-panel" aria-labelledby="kdna-recovery-title">
      <div className="kdna-personal-recovery-heading">
        <span className="kdna-personal-lock" aria-hidden="true"><Icon name="shield" size={20} /></span>
        <div>
          <h2 id="kdna-recovery-title">{t("kdnaPersonal.recoveryTitle")}</h2>
          <p className="kdna-personal-eyebrow">{t("kdnaPersonal.recoveryOnce")}</p>
        </div>
      </div>
      <p className="kdna-personal-boundary">{t("kdnaPersonal.recoveryIntro")}</p>
      <div className="kdna-personal-code" data-testid="kdna-recovery-code">
        {code}
      </div>
      <div className="kdna-personal-code-actions">
        <button type="button" className="kdna-personal-secondary" onClick={() => void copy()} data-testid="kdna-recovery-copy">
          <Icon name="copy" size={15} />{copied ? t("kdnaPersonal.recoveryCopied") : t("kdnaPersonal.recoveryCopy")}
        </button>
        <span className="kdna-personal-code-meta" aria-live="polite">
          {copied ? t("kdnaPersonal.recoveryCopied") : copyError}
        </span>
      </div>
      <dl className="kdna-personal-receipt">
        <div><dt>{t("kdnaPersonal.assetId")}</dt><dd><code>{assetId}</code></dd></div>
        <div><dt>{t("kdnaPersonal.version")}</dt><dd><code>{version}</code></dd></div>
      </dl>
      <div className="kdna-personal-verify" data-state={verify || "idle"} role="status" data-testid="kdna-recovery-verify">
        {verify === "checking" && t("kdnaPersonal.recoveryVerifying")}
        {verify === "ok" && t("kdnaPersonal.recoveryVerified")}
        {verify === "unavailable" && t("kdnaPersonal.recoveryNotVerified")}
        {verify === "failed" && t("kdnaPersonal.recoveryVerifyFailed")}
        {(verify === "failed" || verify === "unavailable") && onVerifyAgain && (
          <button type="button" className="kdna-personal-text" onClick={onVerifyAgain} disabled={busy} data-testid="kdna-recovery-verify-retry">
            {t("kdnaPersonal.recoveryVerifyRetry")}
          </button>
        )}
      </div>
      <p className="kdna-personal-warning" role="note">
        <Icon name="shield" size={15} />{t("kdnaPersonal.recoveryWarning")}
      </p>
      <label className="kdna-personal-check">
        <input type="checkbox" checked={saved} onChange={(event) => setSaved(event.target.checked)} data-testid="kdna-recovery-saved" />
        <span>{t("kdnaPersonal.recoverySavedCheck")}</span>
      </label>
      <div className="kdna-personal-footer-actions">
        <button type="button" className="kdna-personal-primary" disabled={!saved || blocked} onClick={onConfirm} data-testid="kdna-recovery-confirm">
          {t("kdnaPersonal.recoveryConfirm")}<Icon name="chevronRight" size={15} />
        </button>
        <button type="button" className="kdna-personal-text" onClick={onRequestClose} disabled={busy}>
          {t("kdnaPersonal.later")}
        </button>
      </div>
    </section>
  );
}
