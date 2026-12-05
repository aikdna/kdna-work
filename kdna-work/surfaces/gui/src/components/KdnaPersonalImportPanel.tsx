import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  libraryProtectedImport,
  libraryProtectedInspect,
  type LibraryAssetEntry,
  type ProtectedCreateResult,
  type ProtectedInspectResult,
  type ProtectedSlot,
} from "../api";
import { pickAssetFile } from "../tauri";
import { passwordSlot, personalErrorKey, recoverySlotIndex } from "./KdnaPersonalCopy";
import "./KdnaPersonal.css";

/**
 * Import a protected `.kdna` into this device's library (F4-2b2b).
 *
 * Order is the contract: pick → inspect (identity and slots, no title or
 * summary) → verify the unlock input → copy into the local library.
 * The unlock input is only ever held in component state, is cleared the
 * moment the import succeeds, and is never rendered back.
 */
export function KdnaPersonalImportPanel({
  onClose,
  onImported,
  onOpenReader,
}: {
  onClose: () => void;
  onImported: (result: ProtectedCreateResult) => void;
  onOpenReader: (entry: LibraryAssetEntry) => void;
}) {
  const { t } = useTranslation();
  const [path, setPath] = useState("");
  const [inspection, setInspection] = useState<ProtectedInspectResult | null>(null);
  const [code, setCode] = useState("");
  const [label, setLabel] = useState("");
  const [keepEncryptedOriginal, setKeepEncryptedOriginal] = useState(false);
  const importFormatNote = useId();
  const [busy, setBusy] = useState<"pick" | "inspect" | "import" | "">("");
  const [error, setError] = useState("");
  const [result, setResult] = useState<ProtectedCreateResult | null>(null);
  const [copiedRecovery, setCopiedRecovery] = useState(false);
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      setCode("");
    };
  }, []);

  const inspect = async (chosen: string) => {
    setBusy("inspect");
    setError("");
    setInspection(null);
    setKeepEncryptedOriginal(false);
    try {
      const out = await libraryProtectedInspect(chosen);
      if (!alive.current) return;
      if (!out?.ok) {
        setError(t(personalErrorKey(out?.code)));
        return;
      }
      setInspection(out);
    } catch {
      if (alive.current) setError(t("kdnaPersonal.errors.KDNA_PROTECTION_UNKNOWN"));
    } finally {
      if (alive.current) setBusy("");
    }
  };

  const choose = async () => {
    setBusy("pick");
    setError("");
    try {
      const chosen = await pickAssetFile();
      if (!alive.current || !chosen) return;
      setPath(chosen);
      await inspect(chosen);
    } finally {
      if (alive.current) setBusy("");
    }
  };

  const slots: ProtectedSlot[] = inspection?.slots || [];
  const hasRecovery = inspection?.has_recovery === true || (inspection?.has_recovery !== false && slots.some((slot) => slot.slot === "recovery"));
  const originalPasswordSlot = passwordSlot(slots);
  const isPasswordImport = !hasRecovery && Boolean(originalPasswordSlot);
  const rewrapToVault = isPasswordImport && !keepEncryptedOriginal;
  const showPasswordReminder = keepEncryptedOriginal && slots.length === 1;
  const inspectedVersion = inspection?.manifest?.version || "";
  const readOnlyVersion = /^\d+\.\d+\.\d+$/.test(inspectedVersion) ? "" : inspectedVersion;
  const canImport = !!inspection?.ok && (hasRecovery || isPasswordImport) && !!code.trim() && busy !== "import";

  const runImport = async () => {
    if (!inspection?.ok || (!hasRecovery && !isPasswordImport)) return;
    setBusy("import");
    setError("");
    try {
      const out = await libraryProtectedImport(
        isPasswordImport
          ? {
              path,
              password: code,
              slot_index: originalPasswordSlot?.index,
              label: label.trim() || undefined,
              rewrap_to_vault: rewrapToVault,
            }
          : {
              path,
              recovery_code: code,
              slot_index: recoverySlotIndex(inspection.slots) ?? undefined,
              label: label.trim() || undefined,
            },
      );
      if (!alive.current) return;
      if (!out?.ok) {
        setError(t(personalErrorKey(out?.code)));
        return;
      }
      setCode("");
      setCopiedRecovery(false);
      setResult(out);
      onImported(out);
    } catch {
      if (alive.current) setError(t("kdnaPersonal.errors.KDNA_PROTECTION_UNKNOWN"));
    } finally {
      if (alive.current) setBusy("");
    }
  };

  const copyNewRecovery = async (recoveryCode: string) => {
    try {
      await navigator.clipboard.writeText(recoveryCode);
      if (alive.current) setCopiedRecovery(true);
    } catch {
      if (alive.current) setCopiedRecovery(false);
    }
  };

  if (result?.ok) {
    const newRecoveryCode =
      typeof result.recovery_code === "string" && result.recovery_code ? result.recovery_code : "";
    return (
      <section className="kdna-personal-panel" data-testid="kdna-personal-import-panel" data-state="success">
        <header className="kdna-personal-panel-head">
          <h3>{t("kdnaPersonal.importSuccessTitle")}</h3>
        </header>
        <p className="kdna-personal-boundary">
          {newRecoveryCode ? t("kdnaPersonal.importRewrapSuccessBody") : t("kdnaPersonal.importSuccessBody")}
        </p>
        {newRecoveryCode && (
          <div className="kdna-personal-recovery" data-testid="kdna-personal-import-rewrap-recovery">
            <strong>{t("kdnaPersonal.importRewrapRecoveryTitle")}</strong>
            <code>{newRecoveryCode}</code>
            <button
              type="button"
              className="kdna-personal-secondary"
              onClick={() => void copyNewRecovery(newRecoveryCode)}
            >
              {copiedRecovery ? t("kdnaPersonal.recoveryCopied") : t("kdnaPersonal.recoveryCopy")}
            </button>
          </div>
        )}
        <dl className="kdna-personal-receipt" data-testid="kdna-personal-import-receipt">
          <div><dt>{t("kdnaPersonal.assetId")}</dt><dd>{result.asset_id}</dd></div>
          <div><dt>{t("kdnaPersonal.version")}</dt><dd>{result.version}</dd></div>
          <div><dt>{t("kdnaPersonal.importSlots")}</dt><dd>{result.slots?.length ?? slots.length}</dd></div>
        </dl>
        <div className="kdna-personal-footer-actions">
          {result.entry && (
            <button type="button" className="kdna-personal-primary" onClick={() => onOpenReader(result.entry!)} data-testid="kdna-personal-import-open">
              {t("kdnaPersonal.importOpen")}
            </button>
          )}
          <button type="button" className="kdna-personal-secondary" onClick={onClose} data-testid="kdna-personal-import-close">
            {t("kdnaPersonal.importDone")}
          </button>
        </div>
      </section>
    );
  }

  return (
    <section className="kdna-personal-panel" data-testid="kdna-personal-import-panel" data-state={busy || (inspection ? "ready" : "pick")}>
      <header className="kdna-personal-panel-head">
        <h3>{t("kdnaPersonal.importTitle")}</h3>
      </header>
      <p className="kdna-personal-boundary">{t("kdnaPersonal.importIntro")}</p>
      <div className="kdna-personal-form">
        <div className="kdna-personal-field">
          <span>{t("kdnaPersonal.importPath")}</span>
          <p className="kdna-personal-muted" title={path} data-testid="kdna-personal-import-path">
            {path ? path.split("/").pop() : t("kdnaPersonal.importPick")}
          </p>
          <button type="button" className="kdna-personal-secondary" disabled={!!busy} onClick={() => void choose()} data-testid="kdna-personal-import-pick">
            {busy === "pick" ? t("kdnaPersonal.importPicking") : path ? t("kdnaPersonal.importChooseAgain") : t("kdnaPersonal.importPick")}
          </button>
        </div>
        {busy === "inspect" && <p className="kdna-personal-muted" role="status">{t("kdnaPersonal.importInspecting")}</p>}
        {inspection?.ok && (
          <>
            <div className="kdna-personal-field">
              <span>{t("kdnaPersonal.importSlots")}</span>
              <ul className="kdna-personal-slots" data-testid="kdna-personal-import-slots">
                {slots.map((slot) => (
                  <li key={slot.index}>
                    {slot.slot === "recovery"
                      ? t("kdnaPersonal.importSlotRecovery")
                      : slot.slot === "device"
                        ? t("kdnaPersonal.importSlotDevice")
                        : slot.slot === "password"
                          ? t("kdnaPersonal.importSlotPassword")
                          : slot.slot}
                    <small> · #{slot.index}</small>
                  </li>
                ))}
              </ul>
              {!hasRecovery && !isPasswordImport && (
                <p className="kdna-personal-error" role="alert">{t("kdnaPersonal.errors.KDNA_PROTECTION_NO_RECOVERY_SLOT")}</p>
              )}
            </div>
            <p className="kdna-personal-boundary">{t("kdnaPersonal.importExternalNote")}</p>
            {readOnlyVersion && (
              <p className="kdna-personal-muted" data-testid="kdna-personal-import-readonly">
                {t("kdnaPersonal.importVersionReadOnly").replace("{version}", readOnlyVersion)}
              </p>
            )}
            <label className="kdna-personal-field">
              <span>{t(isPasswordImport ? "kdnaPersonal.importPasswordLabel" : "kdnaPersonal.importCodeLabel")}</span>
              <input
                type="password"
                value={code}
                autoComplete="off"
                spellCheck={false}
                disabled={busy === "import"}
                placeholder={t(isPasswordImport ? "kdnaPersonal.importPasswordPlaceholder" : "kdnaPersonal.importCodePlaceholder")}
                onChange={(event) => setCode(event.target.value)}
                data-testid="kdna-personal-import-code"
              />
              {!isPasswordImport && <small className="kdna-personal-muted">{t("kdnaPersonal.importCodeHint")}</small>}
            </label>
            {isPasswordImport && (
              <div>
                <label className="flex min-h-6 items-center gap-t2 text-caption">
                  <input
                    type="checkbox"
                    className="shrink-0 appearance-auto accent-accent"
                    checked={keepEncryptedOriginal}
                    aria-describedby={rewrapToVault || showPasswordReminder ? importFormatNote : undefined}
                    disabled={busy === "import"}
                    onChange={(event) => {
                      setKeepEncryptedOriginal(event.target.checked);
                      setError("");
                    }}
                  />
                  {t("kdnaPersonal.importKeepOriginal")}
                </label>
                {rewrapToVault && (
                  <p id={importFormatNote} className="kdna-personal-muted" data-testid="kdna-personal-import-rewrap-note">
                    {t("kdnaPersonal.importRewrapNote")}
                  </p>
                )}
                {showPasswordReminder && (
                  <p id={importFormatNote} className="kdna-personal-muted">{t("kdnaPersonal.importKeepOriginalPasswordHint")}</p>
                )}
              </div>
            )}
            <label className="kdna-personal-field">
              <span>{t("kdnaPersonal.labelLabel")}</span>
              <input
                type="text"
                value={label}
                maxLength={200}
                disabled={busy === "import"}
                onChange={(event) => setLabel(event.target.value)}
                data-testid="kdna-personal-import-label"
              />
              <small className="kdna-personal-muted">{t("kdnaPersonal.importLabelHint")}</small>
            </label>
          </>
        )}
        {error && <p className="kdna-personal-error" role="alert" data-testid="kdna-personal-import-error">{error}</p>}
        <div className="kdna-personal-footer-actions">
          {/* The import action appears only after the file has been inspected:
              pick → check → code is the contract, and a disabled button before
              a file exists reads as a broken form. */}
          {inspection?.ok && (
            <button type="button" className="kdna-personal-primary" disabled={!canImport} onClick={() => void runImport()} data-testid="kdna-personal-import-submit">
              {busy === "import"
                ? t("kdnaPersonal.importBusy")
                : t(rewrapToVault ? "kdnaPersonal.importRewrapButton" : "kdnaPersonal.importButton")}
            </button>
          )}
          <button type="button" className="kdna-personal-text" disabled={busy === "import"} onClick={onClose} data-testid="kdna-personal-import-cancel">
            {t("kdnaPersonal.importCancel")}
          </button>
        </div>
      </div>
    </section>
  );
}
