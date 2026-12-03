import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";
import { claimKdnaDialog, decodeBase64ToBytes, isTauri, saveKdnaOriginal, startWindowDrag } from "../tauri";
import { sanitizeReaderFileName, type ExternalReaderOpenInput } from "./KdnaEmbeddedReader/kdnaReaderTypes";
import {
  authenticateOsUser,
  bootstrapSoul,
  confirmSoulCandidate,
  deleteSoulJudgment,
  deleteSoulTopic,
  forkExportSoul,
  getSoulStatus,
  ignoreSoulCandidate,
  readSoulRawBytes,
  updateSoulSettings,
  type SoulForkExportResponse,
  type SoulJudgment,
  type SoulStatus,
  type SoulTopic,
} from "../api/soulMemoryNotes";
import "./KdnaEmbeddedReader/kdnaReaderSurface.css";
import "./SoulKdnaScreen.css";

export interface SoulKdnaScreenProps {
  active?: boolean;
  onBack?: () => void;
  onOpenInReader?: (file: ExternalReaderOpenInput) => void;
  onOpenLocalKdna?: () => void;
  onStatusChanged?: (status: SoulStatus) => void;
}

async function triggerForkDownload(bytesB64: string, filename: string): Promise<boolean> {
  if (isTauri()) {
    const res = await saveKdnaOriginal(bytesB64, filename);
    return Boolean(res?.saved);
  }
  const bytes = decodeBase64ToBytes(bytesB64);
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  const blob = new Blob([copy.buffer], { type: "application/octet-stream" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return true;
}

type ConfirmDeleteState =
  | { kind: "topic"; topic: SoulTopic }
  | { kind: "judgment"; topic: SoulTopic; judgment: SoulJudgment };

/**
 * Soul KDNA Cognitive Mirror Screen (Book #1 in Judgment Asset Library).
 *
 * STRICT COGNITIVE MIRROR INVARIANT:
 * - Zero manual topic/judgment creation forms.
 * - Pending candidates allow 1-tap Confirm or Ignore (no edit popups).
 * - Confirmed topics are Topic-First read-only rooms with confirmation-gated revoke/remove.
 * - Fork export enforces a strict 3-step authenticated flow (Risk + Passphrase -> Summary
 *   confirming device private key never leaves -> OS Biometric / Local Passphrase auth +
 *   offline readback verified download + receipt).
 */
export function SoulKdnaScreen({
  active = true,
  onBack,
  onOpenInReader,
  onOpenLocalKdna,
  onStatusChanged,
}: SoulKdnaScreenProps) {
  const { t, i18n } = useTranslation();

  const [status, setStatus] = useState<SoulStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [bootstrapping, setBootstrapping] = useState(false);
  const [openingReader, setOpeningReader] = useState(false);

  // Overflow menu & sub-modals
  const [menuOpen, setMenuOpen] = useState(false);
  const [techModalOpen, setTechModalOpen] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState<ConfirmDeleteState | null>(null);
  const [deleting, setDeleting] = useState(false);
  const menuWrapRef = useRef<HTMLDivElement>(null);

  // 3-Step Fork Export Modal state
  const [forkOpen, setForkOpen] = useState(false);
  const [forkStep, setForkStep] = useState<1 | 2 | 3>(1);
  const [forkRiskAccepted, setForkRiskAccepted] = useState(false);
  const [forkPassphrase, setForkPassphrase] = useState("");
  const [forkPassphraseConfirm, setForkPassphraseConfirm] = useState("");
  const [forkBusy, setForkBusy] = useState(false);
  const [forkError, setForkError] = useState<string | null>(null);
  const [forkNeedsFallback, setForkNeedsFallback] = useState(false);
  const [forkLocalPassphrase, setForkLocalPassphrase] = useState("");
  const [forkResult, setForkResult] = useState<SoulForkExportResponse | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await getSoulStatus();
      if (res.ok) {
        setStatus(res);
        setError(null);
        onStatusChanged?.(res);
      } else {
        setError(res.error || t("soulScreen.loadFailed"));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [onStatusChanged, t]);

  useEffect(() => {
    if (active) void load();
  }, [active, load]);

  useEffect(() => {
    const onRefresh = () => {
      if (active) void load();
    };
    window.addEventListener("coworker:soul-candidates-updated", onRefresh);
    return () => window.removeEventListener("coworker:soul-candidates-updated", onRefresh);
  }, [active, load]);

  useEffect(() => {
    if (!menuOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (menuWrapRef.current && !menuWrapRef.current.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMenuOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [menuOpen]);

  const applyReturnedStatus = (next?: SoulStatus) => {
    if (next && next.ok) {
      setStatus(next);
      onStatusChanged?.(next);
      return true;
    }
    return false;
  };

  const handleBootstrap = async () => {
    if (bootstrapping) return;
    setBootstrapping(true);
    setError(null);
    setNotice(null);
    try {
      const res = await bootstrapSoul();
      if (!res.ok) {
        setError(res.error || t("soulScreen.bootstrapFailed"));
        return;
      }
      if (!applyReturnedStatus(res.status)) await load();
      setNotice(t("soulScreen.bootstrapSuccess"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.bootstrapFailed"));
    } finally {
      setBootstrapping(false);
    }
  };

  const handleConfirmCandidate = async (candidateId: string) => {
    if (busyId) return;
    setBusyId(candidateId);
    setError(null);
    setNotice(null);
    try {
      const res = await confirmSoulCandidate(candidateId);
      if (!res.ok) {
        setError(res.error || t("soulScreen.actionFailed"));
        return;
      }
      if (!applyReturnedStatus(res.status)) await load();
      setNotice(t("soulScreen.confirmedNotice"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setBusyId(null);
    }
  };

  const handleIgnoreCandidate = async (candidateId: string) => {
    if (busyId) return;
    setBusyId(candidateId);
    setError(null);
    setNotice(null);
    try {
      const res = await ignoreSoulCandidate(candidateId);
      if (!res.ok) {
        setError(res.error || t("soulScreen.actionFailed"));
        return;
      }
      if (!applyReturnedStatus(res.status)) await load();
      setNotice(t("soulScreen.ignoredNotice"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setBusyId(null);
    }
  };

  const handleToggleAutoExtract = async () => {
    if (!status || busyId) return;
    const nextValue = !status.auto_extract;
    setBusyId("settings");
    setError(null);
    try {
      const res = await updateSoulSettings({ auto_extract: nextValue });
      if (!res.ok) {
        setError(res.error || t("soulScreen.actionFailed"));
        return;
      }
      if (!applyReturnedStatus(res.status)) {
        setStatus((prev) => (prev ? { ...prev, auto_extract: nextValue } : prev));
      }
      setNotice(nextValue ? t("soulScreen.autoExtractEnabled") : t("soulScreen.autoExtractDisabled"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setBusyId(null);
      setMenuOpen(false);
    }
  };

  const handleOpenInReader = async () => {
    if (openingReader || !onOpenInReader) return;
    setOpeningReader(true);
    setError(null);
    try {
      const res = await readSoulRawBytes();
      if (!res.ok || !res.bytes) {
        setError(res.error || t("soulScreen.openReaderFailed"));
        return;
      }
      onOpenInReader({
        kind: "bytes",
        fileName: res.filename || "soul.kdna",
        bytes: res.bytes,
        title: t("kdnaLibrary.real.soulBookTitle"),
        version: res.version || status?.version,
        sha256: res.sha256,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.openReaderFailed"));
    } finally {
      setOpeningReader(false);
    }
  };

  const handleOpenLocalKdna = async () => {
    if (onOpenLocalKdna) {
      onOpenLocalKdna();
      return;
    }
    if (isTauri() && onOpenInReader) {
      const claimed = await claimKdnaDialog();
      if (claimed.length > 0) {
        onOpenInReader({
          kind: "selection",
          selectionId: claimed[0].selectionId,
          fileName: sanitizeReaderFileName(claimed[0].fileName),
          sizeBytes: claimed[0].sizeBytes,
          sha256: claimed[0].sha256,
        });
      }
    }
  };

  const handleExecuteDelete = async () => {
    if (!confirmDelete || deleting) return;
    setDeleting(true);
    setError(null);
    setNotice(null);
    try {
      const res =
        confirmDelete.kind === "topic"
          ? await deleteSoulTopic(confirmDelete.topic.id)
          : await deleteSoulJudgment(confirmDelete.judgment.id);
      if (!res.ok) {
        setError(res.error || t("soulScreen.actionFailed"));
        return;
      }
      setConfirmDelete(null);
      if (!applyReturnedStatus(res.status)) await load();
      setNotice(
        confirmDelete.kind === "topic"
          ? t("soulScreen.topicRemovedNotice")
          : t("soulScreen.judgmentRevokedNotice"),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setDeleting(false);
    }
  };

  const openForkModal = () => {
    setMenuOpen(false);
    setForkStep(1);
    setForkRiskAccepted(false);
    setForkPassphrase("");
    setForkPassphraseConfirm("");
    setForkBusy(false);
    setForkError(null);
    setForkNeedsFallback(false);
    setForkLocalPassphrase("");
    setForkResult(null);
    setForkOpen(true);
  };

  const closeForkModal = () => {
    if (forkBusy) return;
    setForkOpen(false);
    setForkPassphrase("");
    setForkPassphraseConfirm("");
    setForkLocalPassphrase("");
  };

  const forkStep1Valid =
    forkRiskAccepted &&
    forkPassphrase.length >= 8 &&
    forkPassphrase === forkPassphraseConfirm;

  const completeForkExport = async (payload: { os_auth_receipt?: string; local_passphrase?: string }) => {
    const res = await forkExportSoul({
      export_passphrase: forkPassphrase,
      confirmed_risk: true,
      ...payload,
    });
    if (!res.ok || !res.bytes_b64) {
      setForkError(res.error || t("soulScreen.forkExportFailed"));
      return;
    }
    setForkResult(res);
    setForkError(null);
    await triggerForkDownload(res.bytes_b64, res.filename || "soul-fork.kdna").catch(() => {});
    void load();
  };

  const handleOsAuthAndExport = async () => {
    if (forkBusy) return;
    setForkBusy(true);
    setForkError(null);
    try {
      const auth = await authenticateOsUser(t("soulScreen.forkOsAuthReason"));
      if (auth.authenticated && auth.receipt) {
        await completeForkExport({ os_auth_receipt: auth.receipt });
        return;
      }
      if (auth.fallback_required) {
        setForkNeedsFallback(true);
        setForkError(t("soulScreen.forkFallbackPrompt"));
        return;
      }
      setForkError(auth.error || t("soulScreen.forkAuthCancelled"));
    } catch (err) {
      setForkNeedsFallback(true);
      setForkError(err instanceof Error ? err.message : t("soulScreen.forkFallbackPrompt"));
    } finally {
      setForkBusy(false);
    }
  };

  const handleFallbackExport = async () => {
    if (forkBusy || !forkLocalPassphrase.trim()) return;
    setForkBusy(true);
    setForkError(null);
    try {
      await completeForkExport({ local_passphrase: forkLocalPassphrase });
    } catch (err) {
      setForkError(err instanceof Error ? err.message : t("soulScreen.forkExportFailed"));
    } finally {
      setForkBusy(false);
    }
  };

  const topics = status?.topics ?? [];
  const candidates = status?.candidates ?? [];
  const exportReceipts = status?.export_receipts ?? [];

  return (
    <div className="soul-surface" data-testid="soul-kdna-screen">
      {/* Unified 48px Top Bar — identical chrome grammar to Embedded Reader */}
      <div className="kdna-reader-surface soul-topbar-surface">
        <div
          className="kdna-reader-tabbar"
          data-testid="soul-topbar"
          data-tauri-drag-region
          onPointerDown={(event) => {
            if (event.button === 0 && event.target === event.currentTarget) {
              startWindowDrag();
            }
          }}
        >
          {onBack && (
            <>
              <button
                type="button"
                className="kdna-reader-back-btn"
                data-testid="soul-back-btn"
                aria-label={t("soulScreen.backToLibrary")}
                title={t("soulScreen.backToLibrary")}
                onClick={onBack}
              >
                <Icon name="arrowLeft" size={15} />
                <span>{t("kdnaReader.backShort")}</span>
              </button>
              <span className="kdna-reader-bar-sep" aria-hidden="true" />
            </>
          )}

          <div
            className="kdna-reader-tablist is-single"
            data-tauri-drag-region
            onPointerDown={(event) => {
              if (event.button === 0 && event.target === event.currentTarget) {
                startWindowDrag();
              }
            }}
          >
            <div className="kdna-reader-tab is-active is-single">
              <span className="kdna-reader-tab-select is-static">
                {status?.encrypted !== false && <Icon name="shield" size={12} />}
                <span className="kdna-reader-tab-title" data-testid="soul-topbar-title">
                  {t("kdnaLibrary.real.soulBookTitle")}
                </span>
                {status?.initialized && status.version && (
                  <span className="kdna-reader-tab-ver" data-testid="soul-topbar-version">
                    v{status.version}
                  </span>
                )}
                {status?.encrypted !== false && (
                  <span className="kdna-reader-tab-badge" data-testid="soul-topbar-badge">
                    {t("soulScreen.encryptedBadge")}
                  </span>
                )}
              </span>
            </div>
          </div>

          <div className="kdna-reader-tabbar-actions">
            <button
              type="button"
              className="kdna-reader-btn kdna-reader-ghost-btn"
              data-testid="soul-open-local-kdna"
              onClick={() => void handleOpenLocalKdna()}
            >
              <Icon name="folder" size={13} />
              {t("kdnaReader.openLocal")}
            </button>
          </div>
        </div>
      </div>

      <div className="soul-screen-scroll hairline-scroll">
        <section className="soul-screen">
      {/* Hero Card */}
      <header className="soul-hero" data-testid="soul-hero-card">
        <div className="soul-hero-head">
          <div className="soul-hero-title-group">
            <div className="soul-hero-badges">
              <span className="soul-badge">{t("soulScreen.mirrorBadge")}</span>
              {status?.initialized && (
                <span className="soul-badge is-version" data-testid="soul-version-badge">
                  v{status.version}
                </span>
              )}
              {status?.encrypted !== false && (
                <span className="soul-badge is-encrypted" data-testid="soul-encrypted-badge">
                  <Icon name="shield" size={12} />
                  {t("soulScreen.encryptedBadge")}
                </span>
              )}
              {candidates.length > 0 && (
                <span className="soul-badge is-pending" data-testid="soul-pending-count-badge">
                  {t("soulScreen.pendingBadge", { count: candidates.length })}
                </span>
              )}
            </div>
            <h1 className="soul-hero-title">{t("soulScreen.title")}</h1>
            <p className="soul-hero-subtitle">{t("soulScreen.subtitle")}</p>
          </div>

          <div className="soul-overflow-wrap" ref={menuWrapRef}>
            <button
              type="button"
              className="soul-icon-btn"
              aria-label={t("soulScreen.moreActions")}
              aria-expanded={menuOpen}
              data-testid="soul-overflow-btn"
              onClick={() => setMenuOpen((prev) => !prev)}
            >
              <Icon name="moreHorizontal" size={18} />
            </button>

            {menuOpen && (
              <div className="soul-overflow-menu" role="menu" data-testid="soul-overflow-menu">
                <button
                  type="button"
                  role="menuitemcheckbox"
                  aria-checked={status?.auto_extract !== false}
                  className="soul-overflow-item"
                  data-testid="soul-toggle-auto-extract"
                  disabled={!status || busyId === "settings"}
                  onClick={() => void handleToggleAutoExtract()}
                >
                  <span>{t("soulScreen.menuAutoExtract")}</span>
                  <span
                    className={`soul-overflow-state${status?.auto_extract !== false ? " is-on" : ""}`}
                  >
                    {status?.auto_extract !== false
                      ? t("soulScreen.stateOn")
                      : t("soulScreen.stateOff")}
                  </span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="soul-overflow-item"
                  data-testid="soul-menu-fork-export"
                  disabled={!status?.initialized}
                  onClick={openForkModal}
                >
                  <span>{t("soulScreen.menuForkExport")}</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="soul-overflow-item"
                  data-testid="soul-menu-tech-info"
                  onClick={() => {
                    setMenuOpen(false);
                    setTechModalOpen(true);
                  }}
                >
                  <span>{t("soulScreen.menuTechInfo")}</span>
                </button>
              </div>
            )}
          </div>
        </div>

        <div className="soul-hero-footer">
          <div className="soul-stats" data-testid="soul-hero-stats">
            <span>
              <strong>{status?.topic_count ?? topics.length}</strong> {t("soulScreen.statTopics")}
            </span>
            <span>·</span>
            <span>
              <strong>{status?.judgment_count ?? 0}</strong> {t("soulScreen.statJudgments")}
            </span>
          </div>
          <div className="soul-hero-actions">
            {status?.initialized && onOpenInReader && (
              <button
                type="button"
                className="soul-btn is-primary"
                data-testid="soul-open-reader-btn"
                disabled={openingReader}
                onClick={() => void handleOpenInReader()}
              >
                <Icon name="book" size={14} />
                {openingReader ? t("soulScreen.openingReader") : t("soulScreen.openInReader")}
              </button>
            )}
            {!loading && status && !status.initialized && (
              <button
                type="button"
                className="soul-btn is-primary"
                data-testid="soul-bootstrap-btn"
                disabled={bootstrapping}
                onClick={() => void handleBootstrap()}
              >
                <Icon name="sparkle" size={14} />
                {bootstrapping ? t("soulScreen.bootstrapping") : t("soulScreen.bootstrapAction")}
              </button>
            )}
          </div>
        </div>
      </header>

      {error && (
        <div className="soul-banner is-error" role="alert" data-testid="soul-error-banner">
          <span>{error}</span>
          <button type="button" className="soul-btn" onClick={() => void load()}>
            {t("common.retry")}
          </button>
        </div>
      )}

      {notice && (
        <div className="soul-banner is-success" role="status" data-testid="soul-notice-banner">
          <span>{notice}</span>
          <button
            type="button"
            className="soul-btn"
            aria-label={t("common.close")}
            onClick={() => setNotice(null)}
          >
            <Icon name="x" size={13} />
          </button>
        </div>
      )}

      {loading && !status && (
        <div className="soul-empty-card" data-testid="soul-loading">
          {t("common.loading")}
        </div>
      )}

      {/* Pending Candidates — 1-tap Confirm or Ignore (ZERO editing popups) */}
      <section className="soul-section" data-testid="soul-candidates-section">
        <div className="soul-section-head">
          <h2 className="soul-section-title">
            <Icon name="sparkle" size={15} />
            {t("soulScreen.pendingTitle")}
            {candidates.length > 0 && (
              <span className="soul-badge is-pending">{candidates.length}</span>
            )}
          </h2>
          <p className="soul-section-hint">{t("soulScreen.pendingHint")}</p>
        </div>

        {candidates.length === 0 ? (
          <div className="soul-empty-card" data-testid="soul-candidates-empty">
            {t("soulScreen.pendingEmpty")}
          </div>
        ) : (
          <ul className="soul-candidate-list" data-testid="soul-candidate-list">
            {candidates.map((cand) => {
              const isBusy = busyId === cand.id;
              return (
                <li
                  key={cand.id}
                  className="soul-candidate-card"
                  data-testid="soul-candidate-card"
                  data-candidate-id={cand.id}
                >
                  <p className="soul-candidate-question">{cand.proposed_question}</p>
                  <p className="soul-candidate-statement">{cand.proposed_statement}</p>

                  {(cand.proposed_applies_when || cand.proposed_boundary || cand.proposed_rationale) && (
                    <div className="soul-detail-grid">
                      {cand.proposed_applies_when && (
                        <div className="soul-detail-row">
                          <span className="soul-detail-label">{t("soulScreen.appliesWhenLabel")}</span>
                          <span>{cand.proposed_applies_when}</span>
                        </div>
                      )}
                      {cand.proposed_boundary && (
                        <div className="soul-detail-row">
                          <span className="soul-detail-label">{t("soulScreen.boundaryLabel")}</span>
                          <span>{cand.proposed_boundary}</span>
                        </div>
                      )}
                      {cand.proposed_rationale && (
                        <div className="soul-detail-row">
                          <span className="soul-detail-label">{t("soulScreen.rationaleLabel")}</span>
                          <span>{cand.proposed_rationale}</span>
                        </div>
                      )}
                    </div>
                  )}

                  {cand.source_quote && (
                    <blockquote className="soul-source-quote">
                      “{cand.source_quote}”
                    </blockquote>
                  )}

                  <div className="soul-candidate-actions">
                    <span className="soul-candidate-meta">
                      {cand.source_label || t("soulScreen.candidateSourceFallback")}
                    </span>
                    <div className="soul-candidate-btns">
                      <button
                        type="button"
                        className="soul-btn"
                        data-testid="soul-candidate-ignore"
                        disabled={Boolean(busyId)}
                        onClick={() => void handleIgnoreCandidate(cand.id)}
                      >
                        {t("soulScreen.ignoreAction")}
                      </button>
                      <button
                        type="button"
                        className="soul-btn is-primary"
                        data-testid="soul-candidate-confirm"
                        disabled={Boolean(busyId)}
                        onClick={() => void handleConfirmCandidate(cand.id)}
                      >
                        {isBusy ? t("soulScreen.confirming") : t("soulScreen.confirmAction")}
                      </button>
                    </div>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {/* Confirmed Topics — Topic-First Read-Only Rooms */}
      <section className="soul-section" data-testid="soul-topics-section">
        <div className="soul-section-head">
          <h2 className="soul-section-title">
            <Icon name="book" size={15} />
            {t("soulScreen.topicsTitle")}
          </h2>
          <p className="soul-section-hint">{t("soulScreen.topicsHint")}</p>
        </div>

        {topics.length === 0 ? (
          <div className="soul-empty-card" data-testid="soul-topics-empty">
            {t("soulScreen.topicsEmpty")}
          </div>
        ) : (
          <ul className="soul-topic-list" data-testid="soul-topic-list">
            {topics.map((topic) => (
              <li
                key={topic.id}
                className="soul-topic-room"
                data-testid="soul-topic-room"
                data-topic-id={topic.id}
              >
                <div className="soul-topic-head">
                  <h3 className="soul-topic-question">{topic.question}</h3>
                  <button
                    type="button"
                    className="soul-btn is-subtle-danger"
                    data-testid="soul-topic-delete-trigger"
                    onClick={() => setConfirmDelete({ kind: "topic", topic })}
                  >
                    {t("soulScreen.removeTopicAction")}
                  </button>
                </div>
                <ul className="soul-judgment-list">
                  {topic.judgments.map((judgment) => (
                    <li
                      key={judgment.id}
                      className="soul-judgment-item"
                      data-testid="soul-judgment-card"
                      data-judgment-id={judgment.id}
                    >
                      <div className="soul-judgment-top">
                        <p className="soul-judgment-statement">{judgment.statement}</p>
                        <button
                          type="button"
                          className="soul-btn is-subtle-danger"
                          data-testid="soul-judgment-delete-trigger"
                          onClick={() => setConfirmDelete({ kind: "judgment", topic, judgment })}
                        >
                          {t("soulScreen.revokeJudgmentAction")}
                        </button>
                      </div>
                      {(judgment.applies_when || judgment.boundary || judgment.rationale) && (
                        <div className="soul-detail-grid">
                          {judgment.applies_when && (
                            <div className="soul-detail-row">
                              <span className="soul-detail-label">{t("soulScreen.appliesWhenLabel")}</span>
                              <span>{judgment.applies_when}</span>
                            </div>
                          )}
                          {judgment.boundary && (
                            <div className="soul-detail-row">
                              <span className="soul-detail-label">{t("soulScreen.boundaryLabel")}</span>
                              <span>{judgment.boundary}</span>
                            </div>
                          )}
                          {judgment.rationale && (
                            <div className="soul-detail-row">
                              <span className="soul-detail-label">{t("soulScreen.rationaleLabel")}</span>
                              <span>{judgment.rationale}</span>
                            </div>
                          )}
                        </div>
                      )}
                      {judgment.source_quote && (
                        <blockquote className="soul-source-quote">“{judgment.source_quote}”</blockquote>
                      )}
                      {judgment.confirmed_at && (
                        <span className="soul-judgment-meta">
                          {t("soulScreen.confirmedAt", {
                            time: new Date(judgment.confirmed_at).toLocaleString(i18n.language),
                          })}
                        </span>
                      )}
                    </li>
                  ))}
                </ul>
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* Confirmation-Gated Revoke Judgment / Remove Topic Dialog */}
      {confirmDelete && (
        <div className="soul-modal-backdrop" onClick={() => !deleting && setConfirmDelete(null)}>
          <div
            className="soul-modal"
            role="alertdialog"
            aria-modal="true"
            data-testid="soul-confirm-dialog"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="soul-modal-head">
              <h2 className="soul-modal-title">
                {confirmDelete.kind === "topic"
                  ? t("soulScreen.removeTopicConfirmTitle")
                  : t("soulScreen.revokeJudgmentConfirmTitle")}
              </h2>
            </div>
            <p className="soul-section-hint">
              {confirmDelete.kind === "topic"
                ? t("soulScreen.removeTopicConfirmBody", { question: confirmDelete.topic.question })
                : t("soulScreen.revokeJudgmentConfirmBody", { statement: confirmDelete.judgment.statement })}
            </p>
            <div className="soul-modal-footer">
              <button
                type="button"
                className="soul-btn"
                disabled={deleting}
                onClick={() => setConfirmDelete(null)}
              >
                {t("common.cancel")}
              </button>
              <button
                type="button"
                className="soul-btn is-danger"
                data-testid="soul-confirm-delete-btn"
                disabled={deleting}
                onClick={() => void handleExecuteDelete()}
              >
                {deleting
                  ? t("soulScreen.removing")
                  : confirmDelete.kind === "topic"
                    ? t("soulScreen.removeTopicAction")
                    : t("soulScreen.revokeJudgmentAction")}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Strict 3-Step Biometric Authenticated Fork Export Modal */}
      {forkOpen && (
        <div className="soul-modal-backdrop" onClick={closeForkModal}>
          <div
            className="soul-modal"
            role="dialog"
            aria-modal="true"
            aria-label={t("soulScreen.forkModalTitle")}
            data-testid="soul-fork-modal"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="soul-modal-head">
              <h2 className="soul-modal-title">{t("soulScreen.forkModalTitle")}</h2>
              <button
                type="button"
                className="soul-icon-btn"
                aria-label={t("common.close")}
                disabled={forkBusy}
                onClick={closeForkModal}
              >
                <Icon name="x" size={15} />
              </button>
            </div>

            <div className="soul-step-indicator" aria-label={t("soulScreen.forkStepsAria")}>
              <span
                className={`soul-step-pill${forkStep === 1 ? " is-active" : " is-done"}`}
              >
                {t("soulScreen.forkStep1Label")}
              </span>
              <span
                className={`soul-step-pill${forkStep === 2 ? " is-active" : forkStep > 2 ? " is-done" : ""}`}
              >
                {t("soulScreen.forkStep2Label")}
              </span>
              <span
                className={`soul-step-pill${forkStep === 3 ? (forkResult ? " is-done" : " is-active") : ""}`}
              >
                {t("soulScreen.forkStep3Label")}
              </span>
            </div>

            {forkStep === 1 && (
              <div className="soul-section" data-testid="soul-fork-step-1">
                <div className="soul-risk-box">
                  <strong>{t("soulScreen.forkRiskTitle")}</strong>
                  <span>{t("soulScreen.forkRiskBody")}</span>
                </div>

                <label className="soul-checkbox-row">
                  <input
                    type="checkbox"
                    checked={forkRiskAccepted}
                    data-testid="soul-fork-risk-checkbox"
                    onChange={(event) => setForkRiskAccepted(event.target.checked)}
                  />
                  <span>{t("soulScreen.forkRiskAck")}</span>
                </label>

                <label className="soul-field">
                  <span>{t("soulScreen.forkPassphraseLabel")}</span>
                  <input
                    type="password"
                    className="soul-input"
                    autoComplete="new-password"
                    value={forkPassphrase}
                    data-testid="soul-fork-passphrase"
                    placeholder={t("soulScreen.forkPassphrasePlaceholder")}
                    onChange={(event) => setForkPassphrase(event.target.value)}
                  />
                </label>

                <label className="soul-field">
                  <span>{t("soulScreen.forkPassphraseConfirmLabel")}</span>
                  <input
                    type="password"
                    className="soul-input"
                    autoComplete="new-password"
                    value={forkPassphraseConfirm}
                    data-testid="soul-fork-passphrase-confirm"
                    placeholder={t("soulScreen.forkPassphraseConfirmPlaceholder")}
                    onChange={(event) => setForkPassphraseConfirm(event.target.value)}
                  />
                </label>

                {forkPassphrase.length > 0 && forkPassphrase.length < 8 && (
                  <p className="soul-section-hint" role="alert">
                    {t("soulScreen.forkPassphraseTooShort")}
                  </p>
                )}
                {forkPassphraseConfirm.length > 0 && forkPassphrase !== forkPassphraseConfirm && (
                  <p className="soul-section-hint" role="alert">
                    {t("soulScreen.forkPassphraseMismatch")}
                  </p>
                )}

                <div className="soul-modal-footer">
                  <button type="button" className="soul-btn" onClick={closeForkModal}>
                    {t("common.cancel")}
                  </button>
                  <button
                    type="button"
                    className="soul-btn is-primary"
                    data-testid="soul-fork-step1-next"
                    disabled={!forkStep1Valid}
                    onClick={() => setForkStep(2)}
                  >
                    {t("soulScreen.forkNextSummary")}
                  </button>
                </div>
              </div>
            )}

            {forkStep === 2 && (
              <div className="soul-section" data-testid="soul-fork-step-2">
                <div className="soul-key-never-callout" data-testid="soul-fork-private-key-notice">
                  <Icon name="shield" size={16} />
                  <span>{t("soulScreen.forkPrivateKeyNeverLeaves")}</span>
                </div>

                <dl className="soul-summary-dl">
                  <div>
                    <dt>{t("soulScreen.techAssetId")}</dt>
                    <dd className="soul-mono">{status?.asset_id || "—"}</dd>
                  </div>
                  <div>
                    <dt>{t("soulScreen.forkSummaryVersion")}</dt>
                    <dd className="soul-mono">v{status?.version || "1.0.0"}</dd>
                  </div>
                  <div>
                    <dt>{t("soulScreen.forkSummaryScope")}</dt>
                    <dd>
                      {t("soulScreen.forkSummaryCounts", {
                        topics: status?.topic_count ?? topics.length,
                        judgments: status?.judgment_count ?? 0,
                      })}
                    </dd>
                  </div>
                  <div>
                    <dt>{t("soulScreen.forkSummaryProtection")}</dt>
                    <dd>{t("soulScreen.forkSummaryProtectionVal")}</dd>
                  </div>
                  <div>
                    <dt>{t("soulScreen.forkSummaryVerification")}</dt>
                    <dd>{t("soulScreen.forkSummaryVerificationVal")}</dd>
                  </div>
                </dl>

                <div className="soul-modal-footer">
                  <button type="button" className="soul-btn" onClick={() => setForkStep(1)}>
                    {t("soulScreen.forkBack")}
                  </button>
                  <button
                    type="button"
                    className="soul-btn is-primary"
                    data-testid="soul-fork-step2-next"
                    onClick={() => {
                      setForkError(null);
                      setForkStep(3);
                    }}
                  >
                    {t("soulScreen.forkProceedAuth")}
                  </button>
                </div>
              </div>
            )}

            {forkStep === 3 && (
              <div className="soul-section" data-testid="soul-fork-step-3">
                {!forkResult ? (
                  <>
                    <p className="soul-section-hint">{t("soulScreen.forkStep3Desc")}</p>

                    {forkError && (
                      <div className="soul-banner is-error" role="alert" data-testid="soul-fork-error">
                        <span>{forkError}</span>
                      </div>
                    )}

                    {!forkNeedsFallback ? (
                      <button
                        type="button"
                        className="soul-btn is-primary"
                        data-testid="soul-fork-auth-btn"
                        disabled={forkBusy}
                        onClick={() => void handleOsAuthAndExport()}
                      >
                        <Icon name="shield" size={14} />
                        {forkBusy ? t("soulScreen.forkExporting") : t("soulScreen.forkAuthenticateBtn")}
                      </button>
                    ) : (
                      <div className="soul-section" data-testid="soul-fork-fallback-form">
                        <label className="soul-field">
                          <span>{t("soulScreen.forkFallbackLabel")}</span>
                          <input
                            type="password"
                            className="soul-input"
                            value={forkLocalPassphrase}
                            data-testid="soul-fork-local-passphrase"
                            placeholder={t("soulScreen.forkFallbackPlaceholder")}
                            onChange={(event) => setForkLocalPassphrase(event.target.value)}
                          />
                        </label>
                        <div className="soul-modal-footer">
                          <button
                            type="button"
                            className="soul-btn"
                            disabled={forkBusy}
                            onClick={() => void handleOsAuthAndExport()}
                          >
                            {t("soulScreen.forkRetryOsAuth")}
                          </button>
                          <button
                            type="button"
                            className="soul-btn is-primary"
                            data-testid="soul-fork-fallback-submit"
                            disabled={forkBusy || !forkLocalPassphrase.trim()}
                            onClick={() => void handleFallbackExport()}
                          >
                            {forkBusy ? t("soulScreen.forkExporting") : t("soulScreen.forkFallbackSubmit")}
                          </button>
                        </div>
                      </div>
                    )}

                    <div className="soul-modal-footer">
                      <button
                        type="button"
                        className="soul-btn"
                        disabled={forkBusy}
                        onClick={() => setForkStep(2)}
                      >
                        {t("soulScreen.forkBack")}
                      </button>
                    </div>
                  </>
                ) : (
                  <div className="soul-section" data-testid="soul-fork-receipt">
                    <div className="soul-key-never-callout" data-testid="soul-fork-verified-badge">
                      <Icon name="shield" size={16} />
                      <span>
                        {forkResult.readback_verified || forkResult.verified
                          ? t("soulScreen.forkVerifiedSuccess")
                          : t("soulScreen.forkExportDone")}
                      </span>
                    </div>
                    <dl className="soul-summary-dl">
                      <div>
                        <dt>{t("soulScreen.forkReceiptFile")}</dt>
                        <dd className="soul-mono">{forkResult.filename || "soul-fork.kdna"}</dd>
                      </div>
                      {forkResult.sha256 && (
                        <div>
                          <dt>{t("soulScreen.forkReceiptSha")}</dt>
                          <dd className="soul-mono">{forkResult.sha256}</dd>
                        </div>
                      )}
                      {forkResult.receipt?.id && (
                        <div>
                          <dt>{t("soulScreen.forkReceiptId")}</dt>
                          <dd className="soul-mono">{forkResult.receipt.id}</dd>
                        </div>
                      )}
                    </dl>
                    <div className="soul-modal-footer">
                      {forkResult.bytes_b64 && (
                        <button
                          type="button"
                          className="soul-btn"
                          data-testid="soul-fork-download-again"
                          onClick={() =>
                            void triggerForkDownload(
                              forkResult.bytes_b64!,
                              forkResult.filename || "soul-fork.kdna",
                            )
                          }
                        >
                          <Icon name="download" size={14} />
                          {t("soulScreen.forkDownloadAgain")}
                        </button>
                      )}
                      <button
                        type="button"
                        className="soul-btn is-primary"
                        data-testid="soul-fork-done-btn"
                        onClick={closeForkModal}
                      >
                        {t("common.close")}
                      </button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Key & Technical Info Modal */}
      {techModalOpen && (
        <div className="soul-modal-backdrop" onClick={() => setTechModalOpen(false)}>
          <div
            className="soul-modal"
            role="dialog"
            aria-modal="true"
            aria-label={t("soulScreen.menuTechInfo")}
            data-testid="soul-tech-modal"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="soul-modal-head">
              <h2 className="soul-modal-title">{t("soulScreen.menuTechInfo")}</h2>
              <button
                type="button"
                className="soul-icon-btn"
                aria-label={t("common.close")}
                onClick={() => setTechModalOpen(false)}
              >
                <Icon name="x" size={15} />
              </button>
            </div>

            <dl className="soul-summary-dl">
              <div>
                <dt>{t("soulScreen.techAssetId")}</dt>
                <dd className="soul-mono">{status?.asset_id || "—"}</dd>
              </div>
              <div>
                <dt>{t("soulScreen.techVersion")}</dt>
                <dd className="soul-mono">v{status?.version || "1.0.0"}</dd>
              </div>
              <div>
                <dt>{t("soulScreen.techKeyFingerprint")}</dt>
                <dd className="soul-mono" data-testid="soul-key-fingerprint">
                  {status?.key_fingerprint || t("soulScreen.techKeyUnavailable")}
                </dd>
              </div>
              <div>
                <dt>{t("soulScreen.techKeyStorage")}</dt>
                <dd>{t("soulScreen.techKeyStorageVal")}</dd>
              </div>
            </dl>

            <div className="soul-section">
              <h3 className="soul-section-title">{t("soulScreen.techExportHistoryTitle")}</h3>
              {exportReceipts.length === 0 ? (
                <p className="soul-section-hint" data-testid="soul-export-history-empty">
                  {t("soulScreen.techExportHistoryEmpty")}
                </p>
              ) : (
                <ul className="soul-receipt-list" data-testid="soul-export-history-list">
                  {exportReceipts.map((rec) => (
                    <li key={rec.id} className="soul-receipt-row" data-testid="soul-export-receipt-row">
                      <div className="soul-judgment-top">
                        <strong className="soul-mono">{rec.filename || rec.id}</strong>
                        {rec.verified && (
                          <span className="soul-badge is-encrypted">{t("soulScreen.verifiedBadge")}</span>
                        )}
                      </div>
                      {rec.sha256 && <code className="soul-mono">{rec.sha256}</code>}
                      <span className="soul-judgment-meta">
                        {rec.exported_at ? new Date(rec.exported_at).toLocaleString(i18n.language) : ""}
                        {rec.version ? ` · v${rec.version}` : ""}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="soul-modal-footer">
              <button
                type="button"
                className="soul-btn is-primary"
                onClick={() => setTechModalOpen(false)}
              >
                {t("common.close")}
              </button>
            </div>
          </div>
        </div>
      )}
        </section>
      </div>
    </div>
  );
}
