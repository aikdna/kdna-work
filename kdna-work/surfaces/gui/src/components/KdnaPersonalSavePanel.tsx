import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  libraryPersonalAssets,
  libraryProtectedCreate,
  libraryProtectedRead,
  libraryProtectedReplaceRecovery,
  libraryProtectedRevise,
  type LibraryAssetEntry,
  type ProtectedSlot,
} from "../api";
import { Icon } from "./Icon";
import { LineIllustration } from "./LineIllustration";
import {
  KdnaRecoveryCodePanel,
  type RecoveryVerifyState,
} from "./KdnaRecoveryCodePanel";
import { compareVersion, nextPersonalVersion, personalErrorKey, recoverySlotIndex } from "./KdnaPersonalCopy";
import {
  markPersonalConfirmed,
  markPersonalOrphanKey,
  markPersonalPending,
} from "./KdnaPersonalState";
import { newWorkAssetId } from "./KdnaRealSave";
import type { PersonalSaveReceipt, StudioDocument } from "./KdnaStudioTypes";
import "./KdnaPersonal.css";

type ErrorState = {
  code?: string;
  stage?: string;
  field?: string | null;
  network?: boolean;
};

type Created = {
  asset_id: string;
  version: string;
  label?: string;
  recovery_code?: string;
  slots?: ProtectedSlot[];
  entry?: LibraryAssetEntry;
};

/**
 * The only protected save surface. It never calls the public author-create path
 * and never treats local preview state as a protected success.
 */
export function KdnaPersonalSavePanel({
  draft,
  existing,
  existingEntry,
  language,
  ownerId,
  defaultLabel = "",
  onClose,
  onSaved,
  onOpenReader,
  onStateChanged,
}: {
  draft: StudioDocument;
  existing?: PersonalSaveReceipt;
  existingEntry?: LibraryAssetEntry;
  language: string;
  ownerId: string;
  defaultLabel?: string;
  onClose: () => void;
  onSaved: (receipt: PersonalSaveReceipt, entry?: LibraryAssetEntry) => void;
  onOpenReader: (entry: LibraryAssetEntry) => void;
  onStateChanged: () => void;
}) {
  const { t } = useTranslation();
  const revising = !!existing;
  const [label, setLabel] = useState(existing?.label || defaultLabel);
  const [version, setVersion] = useState(
    existing ? nextPersonalVersion(existing.version) : "1.0.0",
  );
  const [note, setNote] = useState("");
  const [code, setCode] = useState("");
  const [revisionSlot, setRevisionSlot] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorState | null>(null);
  const [phase, setPhase] = useState<"form" | "pending" | "lost" | "code" | "success">("form");
  const [created, setCreated] = useState<Created | null>(null);
  const [verify, setVerify] = useState<RecoveryVerifyState>(null);
  const [confirmClose, setConfirmClose] = useState(false);
  const [lostMode, setLostMode] = useState<"actions" | "verify">("actions");
  const [lostCode, setLostCode] = useState("");
  const [lostSlot, setLostSlot] = useState<number | null>(null);
  const [lostError, setLostError] = useState<ErrorState | null>(null);
  const assetId = useRef(existing?.asset_id || newWorkAssetId());
  const versionValid = /^\d+\.\d+\.\d+$/.test(version.trim());
  const labelValid = label.trim().length <= 200;
  const versionNewer = !existing || compareVersion(version, existing.version) > 0;
  const existingRecoverySlot = recoverySlotIndex(
    existingEntry?.protection?.slots,
    existingEntry?.protection?.recovery_slot_index,
  );

  const mapFailure = (result: { code?: string; stage?: string; field?: string | null; error?: string }) => {
    setError({ code: result.code, stage: result.stage, field: result.field });
    if (result.code === "KDNA_PROTECTION_KEY_ACCOUNT_EXISTS") {
      markPersonalOrphanKey(ownerId, assetId.current, version.trim());
    }
  };

  const findAsset = async (): Promise<LibraryAssetEntry | undefined> => {
    try {
      const result = await libraryPersonalAssets();
      if (!result.ok || !Array.isArray(result.assets)) return undefined;
      return result.assets.find(
        (entry) => entry.asset_id === assetId.current && entry.version === version.trim(),
      );
    } catch {
      return undefined;
    }
  };

  const clearHeldRecoveryCode = () => {
    setCreated(current => (
      current?.recovery_code
        ? { ...current, recovery_code: undefined }
        : current
    ));
  };

  const verifyCode = async (
    value: string,
    receipt: Created,
  ) => {
    setVerify("checking");
    try {
      const slot = recoverySlotIndex(receipt.slots);
      const read = await libraryProtectedRead({
        asset_id: receipt.asset_id,
        version: receipt.version,
        mode: "catalog",
        budget: 1_000_000,
        recovery_code: value,
        ...(slot === null ? {} : { slot_index: slot }),
      });
      setVerify(read.ok ? "ok" : read.code === "KDNA_PROTECTION_AUTHENTICATION_FAILED" ? "failed" : "unavailable");
    } catch {
      setVerify("unavailable");
    }
  };

  const create = async () => {
    if (busy) return;
    if (!versionValid || !versionNewer) {
      setError({ code: !versionValid ? "KDNA_PROTECTION_VERSION_INVALID" : "KDNA_PROTECTION_VERSION_NOT_NEW" });
      return;
    }
    if (!labelValid) {
      setError({ code: "KDNA_PROTECTION_LABEL_INVALID" });
      return;
    }
    const coordinateVersion = version.trim();
    setBusy(true);
    setError(null);
    markPersonalPending(ownerId, assetId.current, coordinateVersion);
    onStateChanged();
    try {
      const result = await libraryProtectedCreate({
        draft: { ...draft, version: coordinateVersion },
        language,
        asset_id: assetId.current,
        recovery: true,
        visibility: "hidden",
        label: label.trim() || undefined,
      });
      if (!result.ok) {
        mapFailure(result);
        return;
      }
      const receipt: Created = {
        asset_id: result.asset_id || assetId.current,
        version: result.version || coordinateVersion,
        label: label.trim() || undefined,
        recovery_code: result.recovery_code,
        slots: result.slots,
        entry: result.entry,
      };
      setCreated(receipt);
      onStateChanged();
      if (!receipt.recovery_code) {
        setLostMode("actions");
        setPhase("lost");
        return;
      }
      setPhase("code");
      void verifyCode(receipt.recovery_code, receipt);
    } catch {
      const found = await findAsset();
      if (found) {
        const receipt: Created = {
          asset_id: found.asset_id,
          version: found.version,
          label: found.label,
          entry: found,
        };
        setCreated(receipt);
        setLostMode("actions");
        setPhase("lost");
      } else {
        setError({ network: true });
        setPhase("pending");
      }
    } finally {
      setBusy(false);
    }
  };

  const revise = async () => {
    if (busy || !existing) return;
    if (!versionValid) {
      setError({ code: "KDNA_PROTECTION_VERSION_INVALID" });
      return;
    }
    if (!versionNewer) {
      setError({ code: "KDNA_PROTECTION_VERSION_NOT_NEW" });
      return;
    }
    if (!code.trim()) {
      setError({ code: "KDNA_PROTECTION_RECOVERY_CODE_REQUIRED" });
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const result = await libraryProtectedRevise({
        draft: { ...draft, version: version.trim() },
        asset_id: existing.asset_id,
        base_version: existing.version,
        language,
        note: note.trim() || undefined,
        recovery_code: code.trim(),
        ...(revisionSlot === null
          ? (existingRecoverySlot === null ? {} : { slot_index: existingRecoverySlot })
          : { slot_index: revisionSlot }),
      });
      if (!result.ok) {
        mapFailure(result);
        return;
      }
      const receipt: Created = {
        asset_id: result.asset_id || existing.asset_id,
        version: result.version || version.trim(),
        label: existing.label,
        entry: result.entry,
      };
      markPersonalConfirmed(ownerId, receipt.asset_id, receipt.version);
      setCreated(receipt);
      setCode("");
      setPhase("success");
      onStateChanged();
      onSaved(
        { asset_id: receipt.asset_id, version: receipt.version, label: receipt.label, at: new Date().toISOString() },
        receipt.entry,
      );
    } catch {
      setError({ network: true });
    } finally {
      setBusy(false);
    }
  };

  const replaceRecovery = async () => {
    if (!created || busy) return;
    setBusy(true);
    setError(null);
    try {
      const result = await libraryProtectedReplaceRecovery({
        asset_id: created.asset_id,
        base_version: created.version,
      });
      if (!result.ok) {
        mapFailure(result);
        return;
      }
      const receipt: Created = {
        asset_id: result.asset_id || created.asset_id,
        version: result.version || created.version,
        label: created.label,
        recovery_code: result.recovery_code,
        slots: result.slots,
        entry: result.entry,
      };
      markPersonalPending(ownerId, receipt.asset_id, receipt.version);
      setCreated(receipt);
      onStateChanged();
      if (!receipt.recovery_code) {
        setLostMode("actions");
        setPhase("lost");
        return;
      }
      setPhase("code");
      void verifyCode(receipt.recovery_code, receipt);
    } catch {
      // The replace may have succeeded even though its response was lost.
      try {
        const result = await libraryPersonalAssets();
        const latest = (result.assets || [])
          .filter((entry) => entry.asset_id === created.asset_id)
          .sort((a, b) => compareVersion(b.version, a.version))[0];
        if (latest && compareVersion(latest.version, created.version) > 0) {
          markPersonalPending(ownerId, created.asset_id, latest.version);
          setCreated({ ...created, version: latest.version, entry: latest });
          setLostMode("actions");
          setPhase("lost");
          onStateChanged();
        } else {
          setError({ network: true });
        }
      } catch {
        setError({ network: true });
      }
    } finally {
      setBusy(false);
    }
  };

  const verifyExisting = async () => {
    if (!created || busy || !lostCode.trim()) return;
    setBusy(true);
    setLostError(null);
    try {
      const read = await libraryProtectedRead({
        asset_id: created.asset_id,
        version: created.version,
        mode: "catalog",
        budget: 1_000_000,
        recovery_code: lostCode.trim(),
        ...(lostSlot === null ? {} : { slot_index: lostSlot }),
      });
      if (!read.ok) {
        setLostError({ code: read.code, stage: read.stage });
        return;
      }
      markPersonalConfirmed(ownerId, created.asset_id, created.version);
      setLostCode("");
      setCode("");
      clearHeldRecoveryCode();
      setPhase("success");
      onStateChanged();
      onSaved(
        { asset_id: created.asset_id, version: created.version, label: created.label, at: new Date().toISOString() },
        created.entry,
      );
    } catch {
      setLostError({ network: true });
    } finally {
      setBusy(false);
    }
  };

  const confirmCode = () => {
    if (!created) return;
    markPersonalConfirmed(ownerId, created.asset_id, created.version);
    setCode("");
    clearHeldRecoveryCode();
    setPhase("success");
    onStateChanged();
    onSaved(
      { asset_id: created.asset_id, version: created.version, label: created.label, at: new Date().toISOString() },
      created.entry,
    );
  };

  const requestClose = () => {
    if (phase === "code" && (code || created?.recovery_code)) setConfirmClose(true);
    else onClose();
  };

  const retryWithNewAssetId = () => {
    assetId.current = newWorkAssetId();
    setError(null);
    setPhase("form");
  };

  const retryCreate = () => {
    setError(null);
    setPhase("form");
  };

  const failure = error && (
    <PersonalFailure error={error} onNewId={error.code === "KDNA_PROTECTION_KEY_ACCOUNT_EXISTS" ? retryWithNewAssetId : undefined} />
  );

  if (phase === "success") {
    return (
      <section className="kdna-personal-panel" data-testid="kdna-personal-save-panel" data-state="success" data-recovery-held={created?.recovery_code ? "true" : "false"}>
        <LineIllustration name="portable-judgment" className="kdna-personal-success-illustration" />
        <h1>{t(revising ? "kdnaPersonal.revisedSuccess" : "kdnaPersonal.saveSuccessTitle")}</h1>
        <p className="kdna-personal-boundary">{t("kdnaPersonal.saveSuccessBody")}</p>
        <dl className="kdna-personal-receipt" data-testid="kdna-personal-save-receipt">
          <div><dt>{t("kdnaPersonal.assetId")}</dt><dd><code>{created?.asset_id}</code></dd></div>
          <div><dt>{t("kdnaPersonal.version")}</dt><dd><code>{created?.version}</code></dd></div>
          {created?.label && <div><dt>{t("kdnaPersonal.labelLabel")}</dt><dd>{created.label}</dd></div>}
        </dl>
        <div className="kdna-personal-footer-actions">
          {created?.entry && (
            <button type="button" className="kdna-personal-primary" onClick={() => onOpenReader(created.entry!)} data-testid="kdna-personal-open-reader">
              {t("kdnaPersonal.openReader")}<Icon name="chevronRight" size={15} />
            </button>
          )}
          <button type="button" className="kdna-personal-secondary" onClick={onClose} data-testid="kdna-personal-close">
            {t("kdnaPersonal.later")}
          </button>
        </div>
      </section>
    );
  }

  if (phase === "code" && created?.recovery_code) {
    return (
      <section className="kdna-personal-panel" data-testid="kdna-personal-save-panel" data-state="recovery">
        <KdnaRecoveryCodePanel
          code={created.recovery_code}
          assetId={created.asset_id}
          version={created.version}
          verify={verify}
          onVerifyAgain={() => void verifyCode(created.recovery_code!, created)}
          onConfirm={confirmCode}
          onRequestClose={requestClose}
          busy={busy}
        />
        {confirmClose && (
          <CloseRecoveryWarning
            onKeep={setConfirmClose.bind(null, false)}
            onClose={() => { setCode(""); clearHeldRecoveryCode(); setConfirmClose(false); onClose(); }}
          />
        )}
      </section>
    );
  }

  if (phase === "lost" || phase === "pending") {
    return (
      <section className="kdna-personal-panel" data-testid="kdna-personal-save-panel" data-state={phase}>
        <h1>{t("kdnaPersonal.recoveryLostTitle")}</h1>
        <p className="kdna-personal-boundary">{t("kdnaPersonal.recoveryLostBody")}</p>
        {failure}
        {created && (
          <dl className="kdna-personal-receipt">
            <div><dt>{t("kdnaPersonal.assetId")}</dt><dd><code>{created.asset_id}</code></dd></div>
            <div><dt>{t("kdnaPersonal.version")}</dt><dd><code>{created.version}</code></dd></div>
          </dl>
        )}
        {lostError && <PersonalFailure error={lostError} />}
        {lostMode === "verify" && created ? (
          <div className="kdna-personal-form">
            <h2>{t("kdnaPersonal.recoveryVerifyExistingTitle")}</h2>
            <p className="kdna-personal-boundary">{t("kdnaPersonal.recoveryVerifyExistingBody")}</p>
            <SlotPicker
              slots={created.slots || created.entry?.protection?.slots}
              marker={created.entry?.protection?.recovery_slot_index}
              value={lostSlot}
              onChange={setLostSlot}
            />
            <label className="kdna-personal-field">
              <span>{t("kdnaPersonal.codeLabel")}</span>
              <input type="password" autoComplete="off" spellCheck={false} value={lostCode} onChange={(event) => setLostCode(event.target.value)} data-testid="kdna-personal-verify-code" />
            </label>
            <button type="button" className="kdna-personal-primary" disabled={busy || !lostCode.trim()} onClick={() => void verifyExisting()} data-testid="kdna-personal-verify-existing">
              {t("kdnaPersonal.recoveryVerifyExistingButton")}
            </button>
          </div>
        ) : created ? (
          <div className="kdna-personal-footer-actions kdna-personal-footer-stack">
            <button type="button" className="kdna-personal-primary" disabled={busy} onClick={() => void replaceRecovery()} data-testid="kdna-personal-replace">
              {busy ? t("kdnaPersonal.replacing") : t("kdnaPersonal.recoveryReplaceButton")}
            </button>
            <button type="button" className="kdna-personal-secondary" disabled={busy} onClick={() => setLostMode("verify")} data-testid="kdna-personal-verify-open">
              {t("kdnaPersonal.recoveryVerifyExistingTitle")}
            </button>
            <button type="button" className="kdna-personal-text" onClick={requestClose}>{t("kdnaPersonal.later")}</button>
          </div>
        ) : (
          <div className="kdna-personal-footer-actions">
            <button type="button" className="kdna-personal-primary" onClick={retryCreate} data-testid="kdna-personal-retry-create">
              {t("kdnaPersonal.retry")}
            </button>
            <button type="button" className="kdna-personal-text" onClick={requestClose}>{t("kdnaPersonal.later")}</button>
          </div>
        )}
        {confirmClose && (
          <CloseRecoveryWarning
            onKeep={setConfirmClose.bind(null, false)}
            onClose={() => { setCode(""); clearHeldRecoveryCode(); setConfirmClose(false); onClose(); }}
          />
        )}
      </section>
    );
  }

  return (
    <section className="kdna-personal-panel" data-testid="kdna-personal-save-panel" data-state="form">
      <h1>{t(revising ? "kdnaPersonal.reviseTitle" : "kdnaPersonal.saveTitle")}</h1>
      <p className="kdna-personal-boundary">{t(revising ? "kdnaPersonal.reviseIntro" : "kdnaPersonal.saveIntro")}</p>
      <div className="kdna-personal-notice" data-testid="kdna-personal-boundary">
        <strong>{t("kdnaPersonal.boundaryTitle")}</strong>
        <p>{t("kdnaPersonal.boundaryBody")}</p>
        <p data-testid="kdna-personal-recovery-loss">{t("kdnaPersonal.recoveryLossBoundary")}</p>
      </div>
      <form className="kdna-personal-form" onSubmit={(event) => { event.preventDefault(); void (revising ? revise() : create()); }}>
        {!revising && (
          <>
            <label className="kdna-personal-field">
              <span>{t("kdnaPersonal.labelLabel")}</span>
              <input value={label} maxLength={200} placeholder={t("kdnaPersonal.labelPlaceholder")} onChange={(event) => setLabel(event.target.value)} data-testid="kdna-personal-label" />
              <small>{t("kdnaPersonal.labelHint")}</small>
            </label>
            <label className="kdna-personal-field">
              <span>{t("kdnaPersonal.versionLabel")}</span>
              <input value={version} onChange={(event) => setVersion(event.target.value)} data-testid="kdna-personal-version" />
              <small>{versionValid ? t("kdnaPersonal.versionHint") : t("kdnaPersonal.versionInvalid")}</small>
            </label>
          </>
        )}
        {revising && (
          <>
            <p className="kdna-personal-eyebrow">{existing?.label || t("kdnaPersonal.neutralTitle")} · v{existing?.version}</p>
            <label className="kdna-personal-field">
              <span>{t("kdnaPersonal.reviseVersionLabel")}</span>
              <input value={version} onChange={(event) => setVersion(event.target.value)} data-testid="kdna-personal-revise-version" />
              <small>{versionValid ? t("kdnaPersonal.versionHint") : t("kdnaPersonal.versionInvalid")}</small>
            </label>
            <label className="kdna-personal-field">
              <span>{t("kdnaPersonal.reviseNoteLabel")}</span>
              <textarea value={note} onChange={(event) => setNote(event.target.value)} data-testid="kdna-personal-revise-note" />
              <small>{t("kdnaPersonal.reviseNoteHint")}</small>
            </label>
            <SlotPicker
              slots={existingEntry?.protection?.slots}
              marker={existingEntry?.protection?.recovery_slot_index}
              value={revisionSlot ?? existingRecoverySlot}
              onChange={setRevisionSlot}
            />
            <label className="kdna-personal-field">
              <span>{t("kdnaPersonal.codeLabel")}</span>
              <input type="password" autoComplete="off" spellCheck={false} value={code} onChange={(event) => setCode(event.target.value)} data-testid="kdna-personal-revise-code" />
              <small>{t("kdnaPersonal.recoveryIntro")}</small>
            </label>
          </>
        )}
        {failure}
        <p
          className="kdna-offline-password-warning"
          role="note"
          data-testid="kdna-offline-password-warning"
        >
          <Icon name="shield" size={13} />
          <span>{t("kdnaPersonal.offlinePasswordWarning")}</span>
        </p>
        <button type="submit" className="kdna-personal-primary" disabled={busy || !versionValid || (!revising && !labelValid) || (revising && (!code.trim() || !versionNewer))} data-testid={revising ? "kdna-personal-revise-submit" : "kdna-personal-submit"}>
          {busy ? t(revising ? "kdnaPersonal.revising" : "kdnaPersonal.saving") : t(revising ? "kdnaPersonal.reviseButton" : "kdnaPersonal.saveButton")}<Icon name="chevronRight" size={15} />
        </button>
        <button type="button" className="kdna-personal-text" onClick={onClose} disabled={busy}>{t("kdnaPersonal.cancel")}</button>
      </form>
    </section>
  );
}

function SlotPicker({
  slots,
  marker,
  value,
  onChange,
}: {
  slots?: { index: number; slot: string; kdf_profile: string }[];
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
      <select value={value ?? ""} onChange={(event) => onChange(Number(event.target.value))} data-testid="kdna-personal-slot">
        <option value="" disabled>{t("kdnaPersonal.slotHint")}</option>
        {slots.map((row) => <option key={row.index} value={row.index}>#{row.index} · {row.slot} · {row.kdf_profile}</option>)}
      </select>
    </label>
  );
}

function PersonalFailure({
  error,
  onNewId,
}: {
  error: ErrorState;
  onNewId?: () => void;
}) {
  const { t } = useTranslation();
  const key = error.network ? "kdnaPersonal.errors.KDNA_PROTECTION_UNKNOWN" : personalErrorKey(error.code);
  return (
    <div className="kdna-personal-error" role="alert" data-testid="kdna-personal-error" data-code={error.code || (error.network ? "network" : "unknown")}>
      <p>{t(key)}</p>
      {error.code === "KDNA_PROTECTION_KEY_ACCOUNT_EXISTS" && (
        <p className="kdna-personal-boundary">{t("kdnaPersonal.recoveryOrphanBody")}</p>
      )}
      {onNewId && <button type="button" className="kdna-personal-secondary" onClick={onNewId} data-testid="kdna-personal-new-id">{t("kdnaPersonal.recoveryNewId")}</button>}
      <details className="kdna-personal-technical">
        <summary>{t("kdnaPersonal.technical")}</summary>
        <code>{[error.code, error.stage, error.field].filter(Boolean).join(" · ") || "KDNA_PROTECTION_UNKNOWN"}</code>
      </details>
    </div>
  );
}

export function CloseRecoveryWarning({ onKeep, onClose }: { onKeep: () => void; onClose: () => void }) {
  const { t } = useTranslation();
  return (
    <div className="kdna-personal-dialog-backdrop">
      <div className="kdna-personal-dialog" role="alertdialog" aria-modal="true" aria-labelledby="kdna-personal-close-title">
        <h2 id="kdna-personal-close-title">{t("kdnaPersonal.closeWithoutConfirmTitle")}</h2>
        <p>{t("kdnaPersonal.closeWithoutConfirmBody")}</p>
        <div className="kdna-personal-footer-actions">
          <button type="button" className="kdna-personal-primary" onClick={onKeep}>{t("kdnaPersonal.keepOpen")}</button>
          <button type="button" className="kdna-personal-text" onClick={onClose}>{t("kdnaPersonal.closeWithoutConfirm")}</button>
        </div>
      </div>
    </div>
  );
}
