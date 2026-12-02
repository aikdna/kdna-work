import { useState } from "react";
import { useTranslation } from "react-i18next";
import {
  libraryPersonalAssets,
  libraryProtectedRead,
  libraryProtectedReplaceRecovery,
  type LibraryAssetEntry,
  type ProtectedSlot,
} from "../api";
import { Icon } from "./Icon";
import { KdnaRecoveryCodePanel, type RecoveryVerifyState } from "./KdnaRecoveryCodePanel";
import { displayPersonalTitle, personalErrorKey, recoverySlotIndex } from "./KdnaPersonalCopy";
import {
  markPersonalConfirmed,
  markPersonalPending,
} from "./KdnaPersonalState";
import { CloseRecoveryWarning } from "./KdnaPersonalSavePanel";
import "./KdnaPersonal.css";

type Failure = { code?: string; stage?: string; network?: boolean };

/**
 * The minimal 2b2a recovery path for an unconfirmed create:
 * verify an existing code, or use the device key to create a new version/code.
 */
export function KdnaPersonalRecoveryPanel({
  entry: initialEntry,
  ownerId,
  onClose,
  onChanged,
}: {
  entry: LibraryAssetEntry;
  ownerId: string;
  onClose: () => void;
  onChanged: () => void;
}) {
  const { t } = useTranslation();
  const [entry, setEntry] = useState(initialEntry);
  const [mode, setMode] = useState<"choose" | "verify" | "code" | "done">("choose");
  const [code, setCode] = useState("");
  const [slot, setSlot] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<Failure | null>(null);
  const [newCode, setNewCode] = useState("");
  const [verify, setVerify] = useState<RecoveryVerifyState>(null);
  const [confirmClose, setConfirmClose] = useState(false);
  const hasDeviceKey = !!entry.protection?.key_ref;
  const slots = entry.protection?.slots;
  const recoverySlot = recoverySlotIndex(slots, entry.protection?.recovery_slot_index);

  const verified = (value: string, version: string, slotIndex: number | null) =>
    libraryProtectedRead({
      asset_id: entry.asset_id,
      version,
      mode: "catalog",
      budget: 1_000_000,
      recovery_code: value,
      ...(slotIndex === null ? {} : { slot_index: slotIndex }),
    });

  const verifyExisting = async () => {
    if (busy || !code.trim()) return;
    setBusy(true);
    setFailure(null);
    try {
      const result = await verified(code.trim(), entry.version, slot);
      if (!result.ok) {
        setFailure({ code: result.code, stage: result.stage });
        return;
      }
      markPersonalConfirmed(ownerId, entry.asset_id, entry.version);
      setCode("");
      setMode("done");
      onChanged();
    } catch {
      setFailure({ network: true });
    } finally {
      setBusy(false);
    }
  };

  const replace = async () => {
    if (busy) return;
    setBusy(true);
    setFailure(null);
    try {
      const result = await libraryProtectedReplaceRecovery({
        asset_id: entry.asset_id,
        base_version: entry.version,
      });
      if (!result.ok) {
        if (result.code === "KDNA_PROTECTION_KEY_MISSING" || result.code === "KDNA_PROTECTION_DEVICE_KEY_REQUIRED") {
          setFailure({ code: "KDNA_PROTECTION_KEY_MISSING" });
        } else {
          setFailure({ code: result.code, stage: result.stage });
        }
        return;
      }
      const next: LibraryAssetEntry = result.entry || {
        ...entry,
        version: result.version || entry.version,
        protection: {
          ...(entry.protection || {}),
          slots: result.slots || entry.protection?.slots,
          recovery_slot_index: recoverySlotIndex(result.slots, entry.protection?.recovery_slot_index) ?? undefined,
        },
      };
      markPersonalPending(ownerId, next.asset_id, next.version);
      setEntry(next);
      setNewCode(result.recovery_code || "");
      if (!result.recovery_code) {
        setFailure({ code: "KDNA_PROTECTION_UNKNOWN" });
        return;
      }
      setMode("code");
      setVerify("checking");
      try {
        const read = await verified(result.recovery_code, next.version, recoverySlotIndex(result.slots));
        setVerify(read.ok ? "ok" : read.code === "KDNA_PROTECTION_AUTHENTICATION_FAILED" ? "failed" : "unavailable");
      } catch {
        setVerify("unavailable");
      }
      onChanged();
    } catch {
      // A lost response may still have produced a newer version. Never retry
      // the same coordinate blindly; refresh and let the owner replace again.
      try {
        const result = await libraryPersonalAssets();
        const latest = (result.assets || [])
          .filter((row) => row.asset_id === entry.asset_id)
          .sort((a, b) => b.version.localeCompare(a.version, undefined, { numeric: true }))[0];
        if (latest && latest.version !== entry.version) {
          markPersonalPending(ownerId, latest.asset_id, latest.version);
          setEntry(latest);
          setFailure({ code: "KDNA_PROTECTION_UNKNOWN" });
          onChanged();
        } else {
          setFailure({ network: true });
        }
      } catch {
        setFailure({ network: true });
      }
    } finally {
      setBusy(false);
    }
  };

  const confirmNewCode = () => {
    markPersonalConfirmed(ownerId, entry.asset_id, entry.version);
    setNewCode("");
    setMode("done");
    onChanged();
  };

  const close = () => {
    if (mode === "code" && newCode) {
      setConfirmClose(true);
      return;
    }
    onClose();
  };

  return (
    <div className="kdna-personal-dialog-backdrop">
      <section className="kdna-personal-dialog kdna-personal-recovery-panel" role="dialog" aria-modal="true" aria-labelledby="kdna-personal-recovery-title" data-testid="kdna-personal-recovery-panel">
        <div className="kdna-personal-dialog-heading">
          <div>
            <h2 id="kdna-personal-recovery-title">{t("kdnaPersonal.recoveryLostTitle")}</h2>
            <p>{displayPersonalTitle(entry, t("kdnaPersonal.neutralTitle"))} · v{entry.version}</p>
          </div>
          <button type="button" className="kdna-personal-icon" onClick={close} aria-label={t("kdnaPersonal.cancel")}><Icon name="x" size={17} /></button>
        </div>
        {mode === "done" ? (
          <>
            <p className="kdna-personal-boundary">{t("kdnaPersonal.recoveryConfirmed")}</p>
            <div className="kdna-personal-footer-actions">
              <button type="button" className="kdna-personal-primary" onClick={onClose}>{t("kdnaPersonal.done")}</button>
            </div>
          </>
        ) : mode === "code" && newCode ? (
          <>
            <KdnaRecoveryCodePanel
              code={newCode}
              assetId={entry.asset_id}
              version={entry.version}
              verify={verify}
              onVerifyAgain={() => {
                setVerify("checking");
                void verified(newCode, entry.version, recoverySlot)
                  .then((read) => setVerify(read.ok ? "ok" : read.code === "KDNA_PROTECTION_AUTHENTICATION_FAILED" ? "failed" : "unavailable"))
                  .catch(() => setVerify("unavailable"));
              }}
              onConfirm={confirmNewCode}
              onRequestClose={close}
              busy={busy}
            />
            <p className="kdna-personal-boundary">{t("kdnaPersonal.recoveryOldVersionNote")}</p>
          </>
        ) : (
          <>
            <p className="kdna-personal-boundary">{t("kdnaPersonal.recoveryLostBody")}</p>
            {failure && (
              <div className="kdna-personal-error" role="alert" data-testid="kdna-personal-recovery-error">
                <p>{t(failure.network ? "kdnaPersonal.errors.KDNA_PROTECTION_UNKNOWN" : personalErrorKey(failure.code))}</p>
                <details className="kdna-personal-technical">
                  <summary>{t("kdnaPersonal.technical")}</summary>
                  <code>{[failure.code, failure.stage].filter(Boolean).join(" · ") || "network"}</code>
                </details>
              </div>
            )}
            {mode === "verify" ? (
              <div className="kdna-personal-form">
                <p className="kdna-personal-boundary">{t("kdnaPersonal.recoveryVerifyExistingBody")}</p>
                <SlotPicker slots={slots} marker={entry.protection?.recovery_slot_index} value={slot} onChange={setSlot} />
                <label className="kdna-personal-field">
                  <span>{t("kdnaPersonal.codeLabel")}</span>
                  <input type="password" autoComplete="off" spellCheck={false} value={code} onChange={(event) => setCode(event.target.value)} data-testid="kdna-personal-recovery-code" />
                </label>
                <button type="button" className="kdna-personal-primary" disabled={busy || !code.trim()} onClick={() => void verifyExisting()} data-testid="kdna-personal-recovery-verify">
                  {t("kdnaPersonal.recoveryVerifyExistingButton")}
                </button>
                <button type="button" className="kdna-personal-text" onClick={() => setMode("choose")}>{t("kdnaPersonal.cancel")}</button>
              </div>
            ) : (
              <div className="kdna-personal-footer-actions kdna-personal-footer-stack">
                <button type="button" className="kdna-personal-primary" disabled={busy || !hasDeviceKey} onClick={() => void replace()} data-testid="kdna-personal-recovery-replace">
                  {busy ? t("kdnaPersonal.replacing") : t("kdnaPersonal.recoveryReplaceButton")}
                </button>
                {!hasDeviceKey && <p className="kdna-personal-muted">{t("kdnaPersonal.recoveryLocked")}</p>}
                <button type="button" className="kdna-personal-secondary" onClick={() => setMode("verify")} data-testid="kdna-personal-recovery-verify-open">
                  {t("kdnaPersonal.recoveryVerifyExistingTitle")}
                </button>
                <button type="button" className="kdna-personal-text" onClick={close}>{t("kdnaPersonal.later")}</button>
              </div>
            )}
          </>
        )}
        {confirmClose && (
          <CloseRecoveryWarning
            onKeep={setConfirmClose.bind(null, false)}
            onClose={() => { setNewCode(""); setConfirmClose(false); onClose(); }}
          />
        )}
      </section>
    </div>
  );
}

function SlotPicker({
  slots,
  marker,
  value,
  onChange,
}: {
  slots?: ProtectedSlot[];
  marker?: number;
  value: number | null;
  onChange: (value: number) => void;
}) {
  const { t } = useTranslation();
  const fixed = recoverySlotIndex(slots, marker);
  if (!slots?.length || fixed !== null) {
    return fixed === null ? null : (
      <p className="kdna-personal-slot-note">{t("kdnaPersonal.slotLabel")}: <code>{slots?.[fixed]?.slot || "recovery"} · #{fixed}</code></p>
    );
  }
  return (
    <label className="kdna-personal-field">
      <span>{t("kdnaPersonal.slotLabel")}</span>
      <select value={value ?? ""} onChange={(event) => onChange(Number(event.target.value))} data-testid="kdna-personal-recovery-slot">
        <option value="" disabled>{t("kdnaPersonal.slotHint")}</option>
        {slots.map((row) => <option key={row.index} value={row.index}>#{row.index} · {row.slot} · {row.kdf_profile}</option>)}
      </select>
    </label>
  );
}
