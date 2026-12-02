import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import {
  libraryAssets,
  type LibraryAssetEntry,
  type TaskJudgmentDetail,
  type TaskJudgmentMultiSelection,
  type TaskJudgmentPayload,
  type TaskJudgmentSelection,
} from "../api";
import {
  getProtectedAuthorizationReceipt,
  isProtectedEntry,
  isZhLocale,
  listProtectedPersonalAssets,
  parseExplicitModelTarget,
  previewProtectedTaskAuthorization,
  splitModelTarget,
  verifyProtectedTaskAuthorization,
  type ProtectedTaskAuthorizationRequest,
  type ProtectedTaskPreviewResult,
} from "../api/protectedTask";
import { usePanelDialog } from "../usePanelDialog";
import { Icon } from "./Icon";
import { KdnaRealReader } from "./KdnaRealLibrary";
import { TaskJudgmentPicker, type TaskJudgmentChoice, type TaskJudgmentDraft } from "./TaskJudgmentPicker";

const MAX_MULTI_ASSETS = 5;
const ALL_JUDGMENTS = "*";

function isMultiSelection(choice?: TaskJudgmentPayload): choice is TaskJudgmentMultiSelection {
  return Boolean(choice && typeof choice === "object" && "selections" in choice && Array.isArray(choice.selections));
}

function isSingleSelection(choice?: TaskJudgmentPayload): choice is TaskJudgmentSelection {
  return Boolean(choice && typeof choice === "object" && "asset_id" in choice);
}

function selectionListOf(choice?: TaskJudgmentPayload): TaskJudgmentSelection[] {
  if (isMultiSelection(choice)) return choice.selections;
  if (isSingleSelection(choice)) return [choice];
  return [];
}

function assetKey(asset_id: string, version: string) {
  return `${asset_id}@${version}`;
}

function receiptEntriesOf(receipt?: TaskJudgmentDetail | null): Array<{
  entry: LibraryAssetEntry;
  selection: TaskJudgmentSelection;
  detail: TaskJudgmentDetail;
}> {
  if (!receipt) return [];
  const sourceItems: TaskJudgmentDetail[] =
    receipt.mode === "auto"
      ? receipt.loaded_assets || []
      : receipt.multi && receipt.items?.length
        ? receipt.items
        : receipt.asset && receipt.selection
          ? [receipt]
          : [];
  const out: Array<{ entry: LibraryAssetEntry; selection: TaskJudgmentSelection; detail: TaskJudgmentDetail }> = [];
  for (const item of sourceItems) {
    if (!item.asset || !item.selection) continue;
    const prot = getProtectedAuthorizationReceipt(item);
    out.push({
      detail: item,
      selection: item.selection,
      entry: {
        ...item.asset,
        summary: "",
        domain: "",
        language: "",
        keywords: [],
        source: prot ? "work-protected" : "task",
        ...(prot ? { protected: true, requires_decryption: true } : {}),
      },
    });
  }
  return out;
}

export function WorkJudgmentControl({
  draft,
  receipt,
  editable,
  onDraft,
  readRequest,
  allowProtected = false,
  targetProvider,
  targetModel,
  onPreviewProtectedAuthorization,
  onVerifyProtectedAuthorization,
}: {
  draft?: TaskJudgmentDraft;
  receipt?: TaskJudgmentDetail | null;
  editable: boolean;
  onDraft: (draft: TaskJudgmentDraft | undefined) => void;
  readRequest?: number;
  allowProtected?: boolean;
  targetProvider?: string;
  targetModel?: string;
  onPreviewProtectedAuthorization?: (selection: TaskJudgmentSelection) => Promise<ProtectedTaskPreviewResult>;
  onVerifyProtectedAuthorization?: (
    selection: TaskJudgmentSelection,
    authorization: ProtectedTaskAuthorizationRequest,
  ) => Promise<{ ok: boolean; code?: string; error?: string }>;
}) {
  const { t, i18n } = useTranslation();
  const zh = isZhLocale(i18n.language);
  const [pending, setPending] = useState<TaskJudgmentDraft | undefined>(draft);
  const [pendingProtectedAuth, setPendingProtectedAuth] = useState<ProtectedTaskAuthorizationRequest | null>(null);
  const [view, setView] = useState<"choose" | "fine" | "read" | null>(null);
  const [fineInitial, setFineInitial] = useState<TaskJudgmentChoice | undefined>(undefined);
  const [activeReadIndex, setActiveReadIndex] = useState(0);

  // Multi-select picker local state while dialog is open.
  const [libraryState, setLibraryState] = useState<"idle" | "loading" | "ready" | "error">("idle");
  const [libraryRows, setLibraryRows] = useState<LibraryAssetEntry[]>([]);
  const [searchQuery, setSearchQuery] = useState("");
  const [checkedKeys, setCheckedKeys] = useState<string[]>([]);
  const [limitNotice, setLimitNotice] = useState(false);

  const heading = useId();
  const dialog = useRef<HTMLDivElement>(null);
  const lastReadRequest = useRef(readRequest);
  const lastTargetRef = useRef<{ provider?: string; model?: string }>({
    provider: targetProvider,
    model: targetModel,
  });

  useEffect(() => {
    if (readRequest && readRequest !== lastReadRequest.current) {
      lastReadRequest.current = readRequest;
      setActiveReadIndex(0);
      setView("read");
    }
  }, [readRequest]);

  useEffect(() => {
    setPending(draft);
    setPendingProtectedAuth(null);
  }, [draft]);

  useEffect(() => {
    if (!receipt) return;
    setPendingProtectedAuth(null);
    setPending((cur) => {
      if (!cur?.protectedAuthorization) return cur;
      const { protectedAuthorization: _wiped, ...rest } = cur;
      return rest;
    });
    if (draft?.protectedAuthorization) {
      const { protectedAuthorization: _wiped, ...rest } = draft;
      onDraft(rest);
    }
  }, [receipt, draft, onDraft]);

  // Target provider/model switch revokes any in-memory protected authorization immediately.
  useEffect(() => {
    const prev = lastTargetRef.current;
    const targetChanged = prev.provider !== targetProvider || prev.model !== targetModel;
    lastTargetRef.current = { provider: targetProvider, model: targetModel };
    if (!targetChanged || receipt) return;
    const activeAuth = pending?.protectedAuthorization ?? pendingProtectedAuth;
    if (!activeAuth) return;
    const nextTarget = splitModelTarget(targetModel, targetProvider);
    const stillMatches =
      Boolean(nextTarget.target_provider) &&
      Boolean(nextTarget.target_model) &&
      activeAuth.target_provider === nextTarget.target_provider &&
      activeAuth.target_model === nextTarget.target_model;
    if (!stillMatches) {
      setPendingProtectedAuth(null);
      if (pending?.protectedAuthorization || isProtectedEntry(pending?.asset)) {
        const next: TaskJudgmentDraft = { choice: "none" };
        setPending(next);
        onDraft(next);
      }
    }
  }, [targetProvider, targetModel, receipt, pending, pendingProtectedAuth, onDraft]);

  const loadLibrary = useCallback(async () => {
    setLibraryState("loading");
    try {
      const pubRes = await libraryAssets();
      const pubAssets = (pubRes?.assets || []).filter(
        (entry) => entry.state === "enabled" && !isProtectedEntry(entry),
      );
      let protAssets: LibraryAssetEntry[] = [];
      if (allowProtected) {
        try {
          const protRes = await listProtectedPersonalAssets();
          protAssets = (protRes?.assets || []).filter((entry) => entry.state === "enabled");
        } catch {
          protAssets = [];
        }
      }
      const seen = new Set<string>();
      const merged: LibraryAssetEntry[] = [];
      for (const entry of [...pubAssets, ...protAssets]) {
        const key = assetKey(entry.asset_id, entry.version);
        if (!seen.has(key)) {
          seen.add(key);
          merged.push(entry);
        }
      }
      setLibraryRows(merged);
      setLibraryState("ready");
    } catch {
      setLibraryRows([]);
      setLibraryState("error");
    }
  }, [allowProtected]);

  const openMultiPicker = (trigger?: HTMLButtonElement | null, currentChoice?: TaskJudgmentPayload) => {
    trigger?.focus({ preventScroll: true });
    const existingList = selectionListOf(currentChoice ?? pending?.choice);
    setCheckedKeys(existingList.map((s) => assetKey(s.asset_id, s.asset_version)));
    setSearchQuery("");
    setLimitNotice(false);
    setView("choose");
    void loadLibrary();
  };

  const close = () => {
    setView(null);
    setFineInitial(undefined);
    setPendingProtectedAuth(null);
    setLimitNotice(false);
  };
  usePanelDialog(dialog, view !== null, heading, close);

  const effectiveChoice: TaskJudgmentPayload =
    receipt?.mode === "none"
      ? "none"
      : receipt?.mode === "auto"
        ? "auto"
        : receipt?.multi && receipt.selections?.length
          ? { selections: receipt.selections }
          : receipt?.selection
            ? receipt.selection
            : pending?.choice ?? "auto";

  const isCustomMode = effectiveChoice !== "auto";
  const selectedList = selectionListOf(effectiveChoice);
  const protectedReceipt = getProtectedAuthorizationReceipt(receipt);
  const isProtectedActive = Boolean(protectedReceipt || pending?.protectedAuthorization);

  const readItems = useMemo(() => {
    if (receipt) return receiptEntriesOf(receipt);
    const out: Array<{ entry: LibraryAssetEntry; selection: TaskJudgmentSelection; detail?: TaskJudgmentDetail }> = [];
    if (isSingleSelection(pending?.choice) && pending?.asset) {
      out.push({ entry: pending.asset, selection: pending.choice });
    } else if (isMultiSelection(pending?.choice) && pending?.assets?.length) {
      for (const sel of pending.choice.selections) {
        const found = pending.assets.find(
          (a) => a.asset_id === sel.asset_id && a.version === sel.asset_version,
        );
        if (found) out.push({ entry: found, selection: sel });
      }
    }
    return out;
  }, [receipt, pending]);

  const filteredRows = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return libraryRows;
    return libraryRows.filter((row) =>
      [row.title, row.asset_id, row.domain, row.summary, ...(row.keywords || [])]
        .filter(Boolean)
        .some((v) => String(v).toLowerCase().includes(q)),
    );
  }, [libraryRows, searchQuery]);

  if (!editable && !receipt) return null;

  // Switching capsule segments before sending.
  const selectAuto = () => {
    if (!editable || receipt) return;
    const next: TaskJudgmentDraft = { choice: "auto" };
    setPending(next);
    setPendingProtectedAuth(null);
    onDraft(next);
  };

  const selectCustom = (trigger: HTMLButtonElement) => {
    if (!editable || receipt) return;
    // Open the picker without mutating the active draft so Cancel/Close leaves
    // the previous mode (Auto or prior Custom selection) intact.
    openMultiPicker(trigger, isCustomMode ? pending?.choice : "none");
  };

  const toggleAssetCheck = (entry: LibraryAssetEntry) => {
    if (isProtectedEntry(entry)) {
      // Protected assets require explicit single-task authorization via the fine-grained flow.
      setFineInitial({ asset_id: entry.asset_id, asset_version: entry.version, judgment_ids: [] });
      setView("fine");
      return;
    }
    const key = assetKey(entry.asset_id, entry.version);
    setLimitNotice(false);
    setCheckedKeys((cur) => {
      if (cur.includes(key)) return cur.filter((item) => item !== key);
      if (cur.length >= MAX_MULTI_ASSETS) {
        setLimitNotice(true);
        return cur;
      }
      return [...cur, key];
    });
  };

  const confirmMultiChoice = () => {
    if (!editable || receipt) return;
    if (checkedKeys.length === 0) {
      const next: TaskJudgmentDraft = { choice: "none" };
      setPending(next);
      onDraft(next);
      close();
      return;
    }
    const chosenAssets = checkedKeys
      .map((key) => libraryRows.find((r) => assetKey(r.asset_id, r.version) === key))
      .filter((r): r is LibraryAssetEntry => Boolean(r));
    if (chosenAssets.length === 0) {
      const next: TaskJudgmentDraft = { choice: "none" };
      setPending(next);
      onDraft(next);
      close();
      return;
    }
    // Preserve exact fine-grained judgment_ids if the user kept an already-refined single selection unchanged.
    const existingList = selectionListOf(pending?.choice);
    const selections: TaskJudgmentSelection[] = chosenAssets.map((entry) => {
      const prev = existingList.find(
        (s) => s.asset_id === entry.asset_id && s.asset_version === entry.version,
      );
      return {
        asset_id: entry.asset_id,
        asset_version: entry.version,
        judgment_ids: prev?.judgment_ids?.length ? prev.judgment_ids : [ALL_JUDGMENTS],
      };
    });
    if (selections.length === 1) {
      const onlyAsset = chosenAssets[0];
      const next: TaskJudgmentDraft = {
        choice: selections[0],
        asset: onlyAsset,
        assets: [onlyAsset],
        assetTitle: onlyAsset.title || onlyAsset.asset_id,
      };
      setPending(next);
      onDraft(next);
    } else {
      const next: TaskJudgmentDraft = {
        choice: { selections },
        asset: chosenAssets[0],
        assets: chosenAssets,
        assetTitle: chosenAssets[0].title || chosenAssets[0].asset_id,
      };
      setPending(next);
      onDraft(next);
    }
    close();
  };

  // Label for the Custom summary chip beside the capsule.
  const customChipLabel = (() => {
    if (selectedList.length === 0) return t("workJudgment.pureModelShort");
    if (selectedList.length === 1) {
      const entry = pending?.asset;
      const singleTitle =
        (entry && isProtectedEntry(entry) && entry.label?.trim()) ||
        pending?.assetTitle ||
        entry?.title ||
        selectedList[0].asset_id;
      return singleTitle;
    }
    return t("workJudgment.selectedCountShort", { count: selectedList.length });
  })();

  // Read-only receipt badge once the task has started.
  const renderReceipt = () => {
    if (!receipt) return null;
    if (receipt.mode === "none") {
      return (
        <span className="wj-receipt-pill is-muted" data-testid="work-judgment-receipt">
          {t("workJudgment.pureModelBadge")}
        </span>
      );
    }
    if (receipt.mode === "auto") {
      const loaded = receipt.loaded_assets || [];
      if (loaded.length === 0) {
        return (
          <span className="wj-receipt-pill is-auto" data-testid="work-judgment-receipt">
            {t("workJudgment.autoReceiptEmpty")}
          </span>
        );
      }
      const firstTitle = loaded[0].asset?.title || loaded[0].asset?.asset_id || "";
      const label =
        loaded.length === 1
          ? t("workJudgment.autoReceiptOne", { title: firstTitle })
          : t("workJudgment.autoReceiptMulti", { count: loaded.length });
      return (
        <button
          type="button"
          className="wj-receipt-pill is-clickable"
          data-testid="work-judgment-read"
          aria-haspopup="dialog"
          onClick={(e) => {
            e.currentTarget.focus({ preventScroll: true });
            setActiveReadIndex(0);
            setView("read");
          }}
        >
          <span className="truncate">{label}</span>
        </button>
      );
    }
    // Selected (single or multi)
    const assets = receipt.assets?.length
      ? receipt.assets
      : receipt.asset
        ? [receipt.asset]
        : [];
    const first = assets[0];
    const firstTitle =
      (protectedReceipt && first?.title) || first?.title || first?.asset_id || receipt.selection?.asset_id || "";
    const label =
      assets.length > 1
        ? t("workJudgment.selectedMultiReceipt", { count: assets.length, first: firstTitle })
        : `${firstTitle}${first?.version ? ` · ${first.version}` : ""}`;
    return (
      <>
        <button
          type="button"
          className="wj-receipt-pill is-clickable"
          data-testid="work-judgment-read"
          aria-haspopup="dialog"
          onClick={(e) => {
            e.currentTarget.focus({ preventScroll: true });
            setActiveReadIndex(0);
            setView("read");
          }}
        >
          <span className="truncate">{label}</span>
        </button>
        {isProtectedActive && (
          <span
            className="inline-flex items-center gap-1 rounded-pill border border-accent/40 bg-accent-soft px-t2 py-0.5 text-caption text-accent"
            data-testid="work-judgment-protected-badge"
          >
            <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" aria-hidden="true">
              <rect x="4" y="11" width="16" height="10" rx="2" />
              <path d="M8 11V7a4 4 0 0 1 8 0v4" />
            </svg>
            <span>{zh ? "已按单次任务授权 · 零明文落盘" : "Authorized for single task · Zero plaintext persisted"}</span>
          </span>
        )}
      </>
    );
  };

  return (
    <div className="wj-control" data-testid="work-judgment-control">
      {editable && !receipt ? (
        <div className="wj-bar">
          {isCustomMode && (
            <button
              type="button"
              className={`wj-selection-chip${selectedList.length > 0 ? " has-selection" : ""}`}
              data-testid="work-judgment-choose"
              aria-haspopup="dialog"
              title={customChipLabel}
              onClick={(event) => openMultiPicker(event.currentTarget)}
            >
              <span className="truncate">{customChipLabel}</span>
              <Icon name="chevronDown" size={11} className="shrink-0 opacity-70" />
            </button>
          )}
          {isProtectedActive && isCustomMode && selectedList.length > 0 && (
            <span
              className="inline-flex items-center gap-1 rounded-pill border border-accent/40 bg-accent-soft px-t2 py-0.5 text-caption text-accent"
              data-testid="work-judgment-protected-badge"
            >
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" aria-hidden="true">
                <rect x="4" y="11" width="16" height="10" rx="2" />
                <path d="M8 11V7a4 4 0 0 1 8 0v4" />
              </svg>
              <span>{zh ? "已授权" : "Authorized"}</span>
            </span>
          )}
          <div className="wj-capsule" role="group" aria-label={t("workJudgment.modeLabel")} data-testid="work-judgment-capsule">
            <button
              type="button"
              className={`wj-seg${!isCustomMode ? " is-active" : ""}`}
              data-testid="work-judgment-mode-auto"
              aria-pressed={!isCustomMode}
              title={t("workJudgment.modeAutoTitle")}
              onClick={selectAuto}
            >
              {t("workJudgment.modeAuto")}
            </button>
            <button
              type="button"
              className={`wj-seg${isCustomMode ? " is-active" : ""}`}
              data-testid={isCustomMode ? "work-judgment-mode-custom" : "work-judgment-choose"}
              aria-pressed={isCustomMode}
              aria-haspopup="dialog"
              title={t("workJudgment.modeCustomTitle")}
              onClick={(event) => selectCustom(event.currentTarget)}
            >
              {t("workJudgment.modeCustom")}
            </button>
          </div>
        </div>
      ) : (
        renderReceipt()
      )}

      {view && createPortal(
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-t3">
          <div
            ref={dialog}
            role="dialog"
            aria-modal="true"
            aria-labelledby={heading}
            tabIndex={-1}
            className="wj-modal"
          >
            {view === "read" && readItems.length > 0 ? (
              <>
                <h2 id={heading} className="sr-only">{t("workJudgment.reader")}</h2>
                {readItems.length > 1 && (
                  <div className="wj-read-tabs" role="tablist">
                    {readItems.map((item, idx) => (
                      <button
                        key={assetKey(item.entry.asset_id, item.entry.version)}
                        type="button"
                        role="tab"
                        aria-selected={idx === activeReadIndex}
                        className={`wj-read-tab${idx === activeReadIndex ? " is-active" : ""}`}
                        onClick={() => setActiveReadIndex(idx)}
                      >
                        {item.entry.title || item.entry.asset_id}
                      </button>
                    ))}
                  </div>
                )}
                {(() => {
                  const active = readItems[Math.min(activeReadIndex, readItems.length - 1)];
                  return (
                    <KdnaRealReader
                      entry={active.entry}
                      initialSelection={active.selection}
                      onBack={close}
                      taskJudgment={active.detail ?? receipt ?? undefined}
                    />
                  );
                })()}
              </>
            ) : view === "fine" ? (
              <>
                <div className="wj-modal-head">
                  <h2 id={heading} className="wj-modal-title">{t("workJudgment.choose")}</h2>
                  <button
                    type="button"
                    className="wj-text-btn"
                    onClick={() => {
                      setFineInitial(undefined);
                      setView("choose");
                    }}
                  >
                    {t("workJudgment.pickerBackToList")}
                  </button>
                </div>
                <TaskJudgmentPicker
                  testPrefix="work-select"
                  initialChoice={
                    fineInitial ??
                    (isSingleSelection(pending?.choice)
                      ? pending?.choice
                      : pending?.choice === "none"
                        ? "none"
                        : undefined)
                  }
                  onChange={() => {}}
                  disabled={!editable || !!receipt}
                  allowProtected={allowProtected}
                  targetProvider={targetProvider}
                  targetModel={targetModel}
                  onPreviewProtectedAuthorization={
                    onPreviewProtectedAuthorization ??
                    ((sel) => {
                      const explicit = parseExplicitModelTarget(targetModel, targetProvider);
                      return explicit
                        ? previewProtectedTaskAuthorization({
                            selection: sel,
                            scope: "session_turn",
                            target_provider: explicit.target_provider,
                            target_model: explicit.target_model,
                          })
                        : previewProtectedTaskAuthorization({
                            selection: sel,
                            target_provider: targetProvider,
                            target_model: targetModel,
                          });
                    })
                  }
                  onVerifyProtectedAuthorization={
                    onVerifyProtectedAuthorization ??
                    ((sel, auth) =>
                      verifyProtectedTaskAuthorization({
                        selection: sel,
                        protected_authorization: auth,
                        scope: "session_turn",
                        target_provider: auth.target_provider,
                        target_model: auth.target_model,
                      }))
                  }
                  onProtectedAuthorizationChange={setPendingProtectedAuth}
                >
                  {(selected, _, selectedAsset, selectedTitles) => (
                    <div className="wj-modal-footer">
                      <span className="wj-modal-status" />
                      <div className="wj-modal-actions">
                        <button type="button" className="btn" onClick={close}>{t("common.cancel")}</button>
                        <button
                          type="button"
                          className="btn primary"
                          data-testid="work-judgment-confirm"
                          disabled={!selected || !editable || !!receipt}
                          onClick={() => {
                            if (!selected) return;
                            const authorization = isProtectedEntry(selectedAsset) ? pendingProtectedAuth : null;
                            const next: TaskJudgmentDraft = {
                              choice: selected,
                              asset: selectedAsset,
                              assets: selectedAsset ? [selectedAsset] : undefined,
                              judgmentTitles: selectedTitles,
                              ...(authorization ? { protectedAuthorization: authorization } : {}),
                            };
                            setPending(next);
                            onDraft(next);
                            close();
                          }}
                        >
                          {t("workJudgment.confirm")}
                        </button>
                      </div>
                    </div>
                  )}
                </TaskJudgmentPicker>
              </>
            ) : (
              <>
                <div className="wj-modal-head">
                  <div>
                    <h2 id={heading} className="wj-modal-title">{t("workJudgment.pickerTitle")}</h2>
                    <p className="wj-modal-sub">{t("workJudgment.pickerSub", { max: MAX_MULTI_ASSETS })}</p>
                  </div>
                  <button type="button" className="wj-close-btn" aria-label={t("common.close")} onClick={close}>
                    <Icon name="x" size={16} />
                  </button>
                </div>

                {libraryRows.length >= 4 && (
                  <div className="wj-search-wrap">
                    <input
                      type="search"
                      className="wj-search-input"
                      placeholder={t("workJudgment.pickerSearch")}
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                    />
                  </div>
                )}

                <div className="wj-list hairline-scroll" data-testid="work-judgment-asset-list">
                  {libraryState === "loading" ? (
                    <div className="wj-empty">{t("common.loading")}</div>
                  ) : libraryRows.length === 0 ? (
                    <div className="wj-empty" data-testid="work-judgment-empty">
                      <strong>{t("workJudgment.pickerEmpty")}</strong>
                      <span>{t("workJudgment.pickerEmptyHint")}</span>
                    </div>
                  ) : filteredRows.length === 0 ? (
                    <div className="wj-empty">{t("workJudgment.pickerNoResults")}</div>
                  ) : (
                    filteredRows.map((entry) => {
                      const key = assetKey(entry.asset_id, entry.version);
                      const checked = checkedKeys.includes(key);
                      const isProt = isProtectedEntry(entry);
                      const titleText = (isProt && entry.label?.trim()) || entry.title || entry.asset_id;
                      return (
                        <div
                          key={key}
                          className={`wj-asset-row${checked ? " is-checked" : ""}`}
                          data-testid={`work-multi-asset-${key}`}
                        >
                          <button
                            type="button"
                            className="wj-asset-main"
                            aria-pressed={checked}
                            onClick={() => toggleAssetCheck(entry)}
                          >
                            <span className={`wj-checkbox${checked ? " is-checked" : ""}`} aria-hidden="true">
                              {checked ? "✓" : ""}
                            </span>
                            <span className="wj-asset-body">
                              <span className="wj-asset-top">
                                <strong className="truncate">{titleText}</strong>
                                <span className="wj-asset-ver">v{entry.version}</span>
                                {isProt && (
                                  <span className="wj-asset-tag">{zh ? "个人加密" : "Encrypted"}</span>
                                )}
                                {!isProt && entry.domain && (
                                  <span className="wj-asset-tag">{entry.domain}</span>
                                )}
                              </span>
                              {entry.summary && (
                                <span className="wj-asset-summary truncate">{entry.summary}</span>
                              )}
                            </span>
                          </button>
                          {!isProt && (
                            <button
                              type="button"
                              className="wj-fine-btn"
                              onClick={() => {
                                setFineInitial({
                                  asset_id: entry.asset_id,
                                  asset_version: entry.version,
                                  judgment_ids: [],
                                });
                                setView("fine");
                              }}
                            >
                              {t("workJudgment.pickerFineGrained")}
                            </button>
                          )}
                        </div>
                      );
                    })
                  )}
                </div>

                {limitNotice && (
                  <div className="wj-limit-note" role="status">
                    {t("workJudgment.pickerLimitReached", { max: MAX_MULTI_ASSETS })}
                  </div>
                )}

                <div className="wj-modal-footer">
                  <div className="wj-modal-status">
                    <span>
                      {checkedKeys.length === 0
                        ? t("workJudgment.pickerStatusNone")
                        : t("workJudgment.pickerStatusCount", { count: checkedKeys.length, max: MAX_MULTI_ASSETS })}
                    </span>
                    {checkedKeys.length > 0 && (
                      <button
                        type="button"
                        className="wj-text-btn"
                        data-testid="work-judgment-clear"
                        onClick={() => {
                          setCheckedKeys([]);
                          setLimitNotice(false);
                        }}
                      >
                        {t("workJudgment.pickerClear")}
                      </button>
                    )}
                  </div>
                  <div className="wj-modal-actions">
                    <button type="button" className="btn" onClick={close}>{t("common.cancel")}</button>
                    <button
                      type="button"
                      className="btn primary"
                      data-testid="work-judgment-confirm"
                      onClick={confirmMultiChoice}
                    >
                      {checkedKeys.length === 0
                        ? t("workJudgment.pickerConfirmNone")
                        : t("workJudgment.pickerConfirmSelected", { count: checkedKeys.length })}
                    </button>
                  </div>
                </div>
              </>
            )}
          </div>
        </div>,
        document.body,
      )}
    </div>
  );
}
