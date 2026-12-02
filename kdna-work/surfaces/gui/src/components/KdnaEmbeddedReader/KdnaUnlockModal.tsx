import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  inspectExternalKdnaUnlock,
  unlockExternalKdnaBytes,
  unlockMessage,
  type UnlockSlotInfo,
  type UnlockedReadMaterial,
} from "../../kdna-reader-core";
import { sanitizeReaderFileName } from "./kdnaReaderTypes";

/**
 * Pure in-memory password unlock modal for external RFC-0018 AEAD encrypted
 * `.kdna` containers. The password never leaves component state, is never
 * logged or persisted, and is cleared immediately on success, cancel, or unmount.
 */
export function KdnaUnlockModal({
  open,
  fileName,
  bytes,
  slots: initialSlots,
  onUnlocked,
  onCancel,
}: {
  open: boolean;
  fileName: string;
  bytes: Uint8Array;
  slots?: UnlockSlotInfo[];
  onUnlocked: (material: UnlockedReadMaterial) => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const inputRef = useRef<HTMLInputElement | null>(null);
  const aliveRef = useRef(true);

  const slots = useMemo(() => {
    if (Array.isArray(initialSlots) && initialSlots.length > 0) return initialSlots;
    return inspectExternalKdnaUnlock(bytes)?.slots ?? [];
  }, [bytes, initialSlots]);

  const defaultSlotIndex = useMemo(() => {
    const preferred = slots.find((slot) => slot.slot === "password" || slot.slot === "recovery");
    return preferred ? preferred.slotIndex : (slots[0]?.slotIndex ?? 0);
  }, [slots]);

  const [slotIndex, setSlotIndex] = useState<number>(defaultSlotIndex);

  useEffect(() => {
    setSlotIndex(defaultSlotIndex);
  }, [defaultSlotIndex]);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
      setPassword("");
    };
  }, []);

  useEffect(() => {
    if (!open) {
      setPassword("");
      setError("");
      setBusy(false);
      return;
    }
    inputRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) {
        event.preventDefault();
        setPassword("");
        setError("");
        onCancel();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, busy, onCancel]);

  if (!open) return null;

  const safeName = sanitizeReaderFileName(fileName);

  const handleCancel = () => {
    if (busy) return;
    setPassword("");
    setError("");
    onCancel();
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const candidate = password;
    if (!candidate) {
      setError(unlockMessage("READER_PASSWORD_REQUIRED"));
      return;
    }
    setBusy(true);
    setError("");
    try {
      const outcome = await unlockExternalKdnaBytes({
        bytes,
        password: candidate,
        slotIndex,
      });
      if (!aliveRef.current) return;
      if (outcome.status === "available") {
        setPassword("");
        setError("");
        onUnlocked(outcome.material);
        return;
      }
      setPassword("");
      setError(unlockMessage(outcome.code));
    } catch {
      if (aliveRef.current) {
        setPassword("");
        setError(unlockMessage("READER_UNLOCK_FAILED"));
      }
    } finally {
      if (aliveRef.current) {
        setPassword("");
        setBusy(false);
      }
    }
  };

  return (
    <div
      className="kdna-unlock-backdrop"
      data-testid="kdna-reader-unlock-modal"
      role="dialog"
      aria-modal="true"
      aria-labelledby="kdna-unlock-dialog-title"
    >
      <form className="kdna-unlock-dialog" onSubmit={(event) => void handleSubmit(event)}>
        <h3 id="kdna-unlock-dialog-title">{t("kdnaReader.unlockTitle")}</h3>
        <p className="reading-note">
          <strong>{safeName}</strong>
        </p>
        <p className="reading-note">{t("kdnaReader.unlockSubtitle")}</p>

        {slots.length > 1 && (
          <label className="kdna-unlock-field">
            <span>{t("kdnaReader.unlockSlotLabel")}</span>
            <select
              value={slotIndex}
              disabled={busy}
              onChange={(event) => setSlotIndex(Number(event.target.value))}
              data-testid="kdna-reader-unlock-slot"
            >
              {slots.map((slot) => (
                <option key={slot.slotIndex} value={slot.slotIndex}>
                  #{slot.slotIndex} · {slot.slot} · {slot.kdf_profile}
                </option>
              ))}
            </select>
          </label>
        )}

        <label className="kdna-unlock-field">
          <span>{t("kdnaReader.unlockPasswordLabel")}</span>
          <input
            ref={inputRef}
            type="password"
            value={password}
            autoComplete="off"
            spellCheck={false}
            disabled={busy}
            placeholder={t("kdnaReader.unlockPasswordPlaceholder")}
            onChange={(event) => setPassword(event.target.value)}
            data-testid="kdna-reader-unlock-input"
          />
        </label>

        <p className="reading-note">{t("kdnaReader.unlockMemoryNote")}</p>

        {error && (
          <p className="kdna-reader-status-banner is-error" role="alert" data-testid="kdna-reader-unlock-error">
            {error}
          </p>
        )}

        <div className="kdna-unlock-actions">
          <button
            type="button"
            className="kdna-reader-btn"
            disabled={busy}
            onClick={handleCancel}
            data-testid="kdna-reader-unlock-cancel"
          >
            {t("kdnaReader.unlockCancel")}
          </button>
          <button
            type="submit"
            className="kdna-reader-btn is-primary"
            disabled={busy || !password}
            data-testid="kdna-reader-unlock-submit"
          >
            {busy ? t("kdnaReader.unlockBusy") : t("kdnaReader.unlockSubmit")}
          </button>
        </div>
      </form>
    </div>
  );
}
