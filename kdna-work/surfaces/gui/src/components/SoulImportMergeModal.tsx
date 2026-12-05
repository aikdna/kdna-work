import { useEffect, useId, useRef, useState, type ChangeEvent } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";
import {
  applySoulImport,
  previewSoulImport,
  soulAccessErrorKey,
  type SoulImportApplyResponse,
  type SoulImportDecision,
  type SoulImportDecisionAction,
  type SoulImportDiffBucket,
  type SoulImportDiffItem,
  type SoulImportPreviewResponse,
  type SoulStatus,
} from "../api/soulMemoryNotes";

export async function readFileToBase64(file: File): Promise<string> {
  if (typeof file.arrayBuffer === "function") {
    const buf = await file.arrayBuffer();
    const bytes = new Uint8Array(buf);
    let binary = "";
    const chunkSize = 0x8000;
    for (let i = 0; i < bytes.length; i += chunkSize) {
      binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
    }
    return btoa(binary);
  }
  return await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = String(reader.result || "");
      const idx = result.indexOf(",");
      resolve(idx >= 0 ? result.slice(idx + 1) : result);
    };
    reader.onerror = () => reject(reader.error || new Error("read_failed"));
    reader.readAsDataURL(file);
  });
}

interface DecisionDraft {
  action: SoulImportDecisionAction;
  local_scope: string;
  incoming_scope: string;
}

function defaultDecisionFor(item: SoulImportDiffItem): DecisionDraft {
  if (item.bucket === "identical" || item.bucket === "conflict") {
    return { action: "keep_local", local_scope: "", incoming_scope: "" };
  }
  return { action: "accept", local_scope: "", incoming_scope: "" };
}

function bucketLabelKey(bucket: SoulImportDiffBucket): string {
  switch (bucket) {
    case "identical":
      return "soulScreen.importTagIdentical";
    case "boundary_enrichment":
      return "soulScreen.importTagEnrichment";
    case "conflict":
      return "soulScreen.importTagConflict";
    default:
      return "soulScreen.importTagAdded";
  }
}

export interface SoulImportMergeModalProps {
  open: boolean;
  initializeIfMissing: boolean;
  onClose: () => void;
  onAccessFailure: (code?: string) => boolean;
  onApplied: (result: SoulImportApplyResponse, nextStatus?: SoulStatus) => void;
  onJumpToTab?: (tab: "confirm" | "read") => void;
}

export function SoulImportMergeModal({
  open,
  initializeIfMissing,
  onClose,
  onAccessFailure,
  onApplied,
  onJumpToTab,
}: SoulImportMergeModalProps) {
  const { t } = useTranslation();
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const applyRequest = useRef(false);
  const initializeHelpId = useId();

  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [passphrase, setPassphrase] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [preview, setPreview] = useState<SoulImportPreviewResponse | null>(null);
  const [decisions, setDecisions] = useState<Record<string, DecisionDraft>>({});
  const [applyMode, setApplyMode] = useState<"calibration_deck" | "direct_restore">("calibration_deck");
  const [receipt, setReceipt] = useState<SoulImportApplyResponse | null>(null);

  useEffect(() => () => { applyRequest.current = false; }, []);

  if (!open) return null;

  const resetAndClose = () => {
    if (busy) return;
    setSelectedFile(null);
    setPassphrase("");
    setError(null);
    setPreview(null);
    setDecisions({});
    setApplyMode("calibration_deck");
    setReceipt(null);
    onClose();
  };

  const handleFileChange = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0] ?? null;
    setSelectedFile(file);
    setError(null);
    event.target.value = "";
  };

  const reportFailure = (code?: string, message?: string) => {
    if (onAccessFailure(code)) return;
    const key = soulAccessErrorKey(code);
    setError(key ? t(key) : message || t("soulScreen.actionFailed"));
  };

  const handlePreview = async () => {
    if (!selectedFile || busy) return;
    setBusy(true);
    setError(null);
    try {
      const contentB64 = await readFileToBase64(selectedFile);
      const res = await previewSoulImport({
        filename: selectedFile.name,
        content_b64: contentB64,
        ...(passphrase ? { passphrase } : {}),
      });
      if (!res.ok) {
        reportFailure(res.code, res.error);
        return;
      }
      const nextDecisions: Record<string, DecisionDraft> = {};
      for (const item of res.items) {
        nextDecisions[item.item_id] = defaultDecisionFor(item);
      }
      setDecisions(nextDecisions);
      setPreview(res);
      setPassphrase("");
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setBusy(false);
    }
  };

  const updateDecision = (itemId: string, patch: Partial<DecisionDraft>) => {
    setDecisions((prev) => ({
      ...prev,
      [itemId]: {
        ...(prev[itemId] ?? { action: "keep_local", local_scope: "", incoming_scope: "" }),
        ...patch,
      },
    }));
  };

  const handleApply = async () => {
    if (!preview || busy || applyRequest.current) return;
    applyRequest.current = true;
    setBusy(true);
    setError(null);
    try {
      const payloadDecisions: SoulImportDecision[] = preview.items
        .filter((item) => item.bucket !== "identical")
        .map((item) => {
          const draft = decisions[item.item_id] ?? defaultDecisionFor(item);
          return {
            item_id: item.item_id,
            action: draft.action,
            ...(draft.action === "keep_both_scoped" && draft.local_scope.trim()
              ? { local_scope: draft.local_scope.trim() }
              : {}),
            ...(draft.action === "keep_both_scoped" && draft.incoming_scope.trim()
              ? { incoming_scope: draft.incoming_scope.trim() }
              : {}),
          };
        });
      const res = await applySoulImport({
        preview_id: preview.preview_id,
        mode: applyMode,
        decisions: payloadDecisions,
        ...(initializeIfMissing ? { initialize_if_missing: true } : {}),
      });
      if (!applyRequest.current) return;
      if (!res.ok) {
        reportFailure(res.code, initializeIfMissing ? undefined : res.error);
        return;
      }
      setReceipt(res);
      onApplied(res, res.status);
    } catch (err) {
      setError(!initializeIfMissing && err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      applyRequest.current = false;
      setBusy(false);
    }
  };

  const actionableItems = preview ? preview.items.filter((i) => i.bucket !== "identical") : [];

  return (
    <div className="soul-modal-backdrop" onClick={resetAndClose}>
      <div
        className="soul-modal soul-import-modal"
        role="dialog"
        aria-modal="true"
        aria-label={t("soulScreen.importModalTitle")}
        data-testid="soul-import-modal"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="soul-modal-head">
          <h2 className="soul-modal-title">{t("soulScreen.importModalTitle")}</h2>
          <button
            type="button"
            className="soul-icon-btn"
            aria-label={t("common.close")}
            disabled={busy}
            onClick={resetAndClose}
          >
            <Icon name="x" size={15} />
          </button>
        </div>

        {error && (
          <div className="soul-banner is-error" role="alert" data-testid="soul-import-error">
            <span>{error}</span>
          </div>
        )}

        {receipt ? (
          <div className="soul-section" data-testid="soul-import-receipt">
            <div className="soul-key-never-callout">
              <Icon name="shield" size={16} />
              <span>
                {t("soulScreen.importApplyReceipt", {
                  applied: receipt.applied,
                  queued: receipt.queued,
                  skipped: receipt.skipped,
                })}
              </span>
            </div>
            <div className="soul-modal-footer">
              {receipt.queued > 0 && onJumpToTab && (
                <button
                  type="button"
                  className="soul-btn is-primary"
                  data-testid="soul-import-goto-confirm"
                  onClick={() => {
                    onJumpToTab("confirm");
                    resetAndClose();
                  }}
                >
                  {t("soulScreen.goToConfirmAction")}
                </button>
              )}
              {receipt.applied > 0 && receipt.queued === 0 && onJumpToTab && (
                <button
                  type="button"
                  className="soul-btn is-primary"
                  data-testid="soul-import-goto-read"
                  onClick={() => {
                    onJumpToTab("read");
                    resetAndClose();
                  }}
                >
                  {t("soulScreen.tabRead")}
                </button>
              )}
              <button type="button" className="soul-btn" onClick={resetAndClose}>
                {t("common.close")}
              </button>
            </div>
          </div>
        ) : !preview ? (
          <div className="soul-section" data-testid="soul-import-step-pick">
            <p className="soul-section-hint">{t("soulScreen.importSectionDesc")}</p>

            <div className="soul-field">
              <span>{t("soulScreen.importFileLabel")}</span>
              <input
                ref={fileInputRef}
                type="file"
                accept=".kdna"
                hidden
                data-testid="soul-import-file-input"
                onChange={handleFileChange}
              />
              <div className="soul-file-pick-row">
                <button
                  type="button"
                  className="soul-btn"
                  disabled={busy}
                  data-testid="soul-import-file-btn"
                  onClick={() => fileInputRef.current?.click()}
                >
                  <Icon name="folder" size={14} />
                  {t("soulScreen.importFileBtn")}
                </button>
                {selectedFile && (
                  <span className="soul-mono soul-file-picked-name" data-testid="soul-import-selected-file">
                    {selectedFile.name}
                  </span>
                )}
              </div>
            </div>

            <label className="soul-field">
              <span>{t("soulScreen.importPassphraseLabel")}</span>
              <input
                type="password"
                className="soul-input"
                autoComplete="off"
                value={passphrase}
                disabled={busy}
                placeholder={t("soulScreen.importPassphrasePlaceholder")}
                data-testid="soul-import-passphrase"
                onChange={(event) => setPassphrase(event.target.value)}
              />
            </label>

            <div className="soul-modal-footer">
              <button type="button" className="soul-btn" disabled={busy} onClick={resetAndClose}>
                {t("common.cancel")}
              </button>
              <button
                type="button"
                className="soul-btn is-primary"
                disabled={busy || !selectedFile}
                data-testid="soul-import-preview-btn"
                onClick={() => void handlePreview()}
              >
                {busy ? t("soulScreen.importPreviewing") : t("soulScreen.importPreviewBtn")}
              </button>
            </div>
          </div>
        ) : (
          <div className="soul-section" data-testid="soul-import-step-diff">
            <p className="soul-section-hint" data-testid="soul-import-source-meta">
              {t("soulScreen.importSourceMeta", {
                terminal: preview.source_terminal || preview.source_asset_id || "—",
                version: preview.source_version || "1.0.0",
              })}
            </p>

            {/* 4-Bucket Semantic Diff Summary */}
            <div className="soul-import-counts" data-testid="soul-import-counts">
              <span className="soul-badge is-added" data-testid="soul-import-count-added">
                {t("soulScreen.importBucketAdded", { count: preview.counts.added })}
              </span>
              <span className="soul-badge" data-testid="soul-import-count-identical">
                {t("soulScreen.importBucketIdentical", { count: preview.counts.identical })}
              </span>
              <span className="soul-badge is-version" data-testid="soul-import-count-enrichment">
                {t("soulScreen.importBucketEnrichment", { count: preview.counts.boundary_enrichment })}
              </span>
              <span className="soul-badge is-conflict" data-testid="soul-import-count-conflict">
                {t("soulScreen.importBucketConflict", { count: preview.counts.conflict })}
              </span>
            </div>

            {preview.items.length === 0 ? (
              <div className="soul-empty-card">{t("soulScreen.importEmptyItems")}</div>
            ) : (
              <ul className="soul-import-list" data-testid="soul-import-list">
                {preview.items.map((item) => {
                  const decision = decisions[item.item_id] ?? defaultDecisionFor(item);
                  return (
                    <li
                      key={item.item_id}
                      className={`soul-import-item is-${item.bucket}`}
                      data-testid="soul-import-item"
                      data-bucket={item.bucket}
                      data-item-id={item.item_id}
                    >
                      <div className="soul-import-item-head">
                        <span className={`soul-badge is-${item.bucket === "conflict" ? "conflict" : item.bucket === "added" ? "added" : item.bucket === "boundary_enrichment" ? "version" : "neutral"}`}>
                          {t(bucketLabelKey(item.bucket))}
                        </span>
                        <strong className="soul-import-item-topic">{item.topic_title}</strong>
                      </div>

                      {item.bucket === "identical" ? (
                        <p className="soul-section-hint">{t("soulScreen.importIdenticalSkipped")}</p>
                      ) : item.bucket === "conflict" ? (
                        <>
                          <div className="soul-conflict-compare">
                            <div className="soul-conflict-col">
                              <span className="soul-detail-label">{t("soulScreen.importLocalSide")}</span>
                              <p className="soul-conflict-text">{item.local_conclusion || "—"}</p>
                              {item.local_boundaries && item.local_boundaries.length > 0 && (
                                <span className="soul-candidate-meta">{item.local_boundaries.join(" · ")}</span>
                              )}
                            </div>
                            <div className="soul-conflict-col is-incoming">
                              <span className="soul-detail-label">{t("soulScreen.importIncomingSide")}</span>
                              <p className="soul-conflict-text">{item.incoming_conclusion}</p>
                              {item.incoming_boundaries.length > 0 && (
                                <span className="soul-candidate-meta">{item.incoming_boundaries.join(" · ")}</span>
                              )}
                            </div>
                          </div>

                          <div className="soul-conflict-actions" role="group">
                            {(
                              [
                                ["keep_local", "soulScreen.importActionKeepLocal"],
                                ["accept", "soulScreen.importActionAccept"],
                                ["keep_both_scoped", "soulScreen.importActionKeepBoth"],
                              ] as const
                            ).map(([action, labelKey]) => (
                              <button
                                key={action}
                                type="button"
                                className={`soul-chip-btn${decision.action === action ? " is-selected" : ""}`}
                                aria-pressed={decision.action === action}
                                data-testid={`soul-import-action-${action}`}
                                onClick={() => updateDecision(item.item_id, { action })}
                              >
                                {t(labelKey)}
                              </button>
                            ))}
                          </div>

                          {decision.action === "keep_both_scoped" && (
                            <div className="soul-scope-editor" data-testid="soul-import-scope-editor">
                              <div className="soul-scope-row">
                                <span className="soul-detail-label">{t("soulScreen.importScopeLocalLabel")}</span>
                                <div className="soul-chip-row">
                                  {(["soulScreen.importScopeChipWork", "soulScreen.importScopeChipPersonal"] as const).map(
                                    (chipKey) => {
                                      const val = t(chipKey);
                                      return (
                                        <button
                                          key={chipKey}
                                          type="button"
                                          className={`soul-chip-btn${decision.local_scope === val ? " is-selected" : ""}`}
                                          data-testid="soul-import-local-scope-chip"
                                          onClick={() => updateDecision(item.item_id, { local_scope: val })}
                                        >
                                          {val}
                                        </button>
                                      );
                                    },
                                  )}
                                </div>
                                <input
                                  type="text"
                                  className="soul-input"
                                  value={decision.local_scope}
                                  placeholder={t("soulScreen.importScopeChipWork")}
                                  data-testid="soul-import-local-scope-input"
                                  onChange={(event) =>
                                    updateDecision(item.item_id, { local_scope: event.target.value })
                                  }
                                />
                              </div>
                              <div className="soul-scope-row">
                                <span className="soul-detail-label">{t("soulScreen.importScopeIncomingLabel")}</span>
                                <div className="soul-chip-row">
                                  {(["soulScreen.importScopeChipWork", "soulScreen.importScopeChipPersonal"] as const).map(
                                    (chipKey) => {
                                      const val = t(chipKey);
                                      return (
                                        <button
                                          key={chipKey}
                                          type="button"
                                          className={`soul-chip-btn${decision.incoming_scope === val ? " is-selected" : ""}`}
                                          data-testid="soul-import-incoming-scope-chip"
                                          onClick={() => updateDecision(item.item_id, { incoming_scope: val })}
                                        >
                                          {val}
                                        </button>
                                      );
                                    },
                                  )}
                                </div>
                                <input
                                  type="text"
                                  className="soul-input"
                                  value={decision.incoming_scope}
                                  placeholder={t("soulScreen.importScopeChipPersonal")}
                                  data-testid="soul-import-incoming-scope-input"
                                  onChange={(event) =>
                                    updateDecision(item.item_id, { incoming_scope: event.target.value })
                                  }
                                />
                              </div>
                            </div>
                          )}
                        </>
                      ) : (
                        <>
                          <p className="soul-conflict-text">{item.incoming_conclusion}</p>
                          {item.incoming_boundaries.length > 0 && (
                            <p className="soul-candidate-meta">
                              {t("soulScreen.boundaryLabel")} · {item.incoming_boundaries.join(" · ")}
                            </p>
                          )}
                          <div className="soul-conflict-actions" role="group">
                            <button
                              type="button"
                              className={`soul-chip-btn${decision.action === "accept" ? " is-selected" : ""}`}
                              aria-pressed={decision.action === "accept"}
                              data-testid="soul-import-action-accept"
                              onClick={() => updateDecision(item.item_id, { action: "accept" })}
                            >
                              {t("soulScreen.importActionAccept")}
                            </button>
                            <button
                              type="button"
                              className={`soul-chip-btn${decision.action === "keep_local" ? " is-selected" : ""}`}
                              aria-pressed={decision.action === "keep_local"}
                              data-testid="soul-import-action-keep_local"
                              onClick={() => updateDecision(item.item_id, { action: "keep_local" })}
                            >
                              {t("soulScreen.importActionKeepLocal")}
                            </button>
                          </div>
                        </>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}

            {/* Apply Mode Selector */}
            {actionableItems.length > 0 && (
              <div className="soul-import-mode" data-testid="soul-import-mode">
                <span className="soul-detail-label">{t("soulScreen.importModeLabel")}</span>
                <div className="soul-chip-row">
                  <button
                    type="button"
                    className={`soul-chip-btn${applyMode === "calibration_deck" ? " is-selected" : ""}`}
                    aria-pressed={applyMode === "calibration_deck"}
                    data-testid="soul-import-mode-deck"
                    onClick={() => setApplyMode("calibration_deck")}
                  >
                    {t("soulScreen.importModeDeck")}
                  </button>
                  <button
                    type="button"
                    className={`soul-chip-btn${applyMode === "direct_restore" ? " is-selected" : ""}`}
                    aria-pressed={applyMode === "direct_restore"}
                    data-testid="soul-import-mode-restore"
                    onClick={() => setApplyMode("direct_restore")}
                  >
                    {t("soulScreen.importModeRestore")}
                  </button>
                </div>
              </div>
            )}

            {initializeIfMissing && (
              <p id={initializeHelpId} className="soul-section-hint">
                {t("soulScreen.importInitializeHelp")} {t("soulScreen.keychainHelp")}
              </p>
            )}
            <div className="soul-modal-footer">
              <button
                type="button"
                className="soul-btn"
                disabled={busy}
                onClick={() => setPreview(null)}
              >
                {t("soulScreen.forkBack")}
              </button>
              <button
                type="button"
                className="soul-btn is-primary"
                disabled={busy || actionableItems.length === 0}
                aria-describedby={initializeIfMissing ? initializeHelpId : undefined}
                aria-busy={busy}
                data-testid="soul-import-apply-btn"
                onClick={(event) => { if (event.detail <= 1) void handleApply(); }}
              >
                {busy ? <span className="spinner" aria-hidden="true" /> : null}
                {t(initializeIfMissing ? "soulScreen.importInitializeAction" : "soulScreen.importApplyBtn")}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
