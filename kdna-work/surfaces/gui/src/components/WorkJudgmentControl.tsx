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
import { KdnaReaderHost } from "./KdnaEmbeddedReader";
import { TaskJudgmentReadScope } from "./TaskJudgmentReadScope";
import { ProtectedTaskAuthModal } from "./ProtectedTaskAuthModal";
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

function isBuiltinEntry(entry?: LibraryAssetEntry | null): boolean {
  if (!entry) return false;
  return Boolean(entry.builtin || entry.source === "builtin" || entry.source === "bundled");
}

function matchesUiLanguage(language: string | undefined, isZh: boolean): boolean {
  const norm = (language || "").trim().toLowerCase();
  if (!norm) return false;
  return isZh ? norm.startsWith("zh") : norm.startsWith("en");
}

function receiptChoiceOf(receipt?: TaskJudgmentDetail | null): TaskJudgmentPayload | undefined {
  if (!receipt) return undefined;
  if (receipt.mode === "none") return "none";
  if (receipt.mode === "auto") return "auto";
  if (receipt.multi && receipt.selections?.length) return { selections: receipt.selections };
  if (receipt.selection) return receipt.selection;
  return undefined;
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
  const isZhUi = (i18n.resolvedLanguage || i18n.language || "zh").toLowerCase().startsWith("zh");
  const [pending, setPending] = useState<TaskJudgmentDraft | undefined>(draft);
  const [pendingProtectedAuth, setPendingProtectedAuth] = useState<ProtectedTaskAuthorizationRequest | null>(null);
  const [view, setView] = useState<"choose" | "fine" | "read" | null>(null);
  const [fineInitial, setFineInitial] = useState<TaskJudgmentChoice | undefined>(undefined);
  const [activeReadIndex, setActiveReadIndex] = useState(0);

  // Multi-select picker local state while dialog is open (supports mixing encrypted + domain assets).
  const [libraryState, setLibraryState] = useState<"idle" | "loading" | "ready" | "error">("idle");
  const [libraryRows, setLibraryRows] = useState<LibraryAssetEntry[]>([]);
  const [searchQuery, setSearchQuery] = useState("");
  const [checkedKeys, setCheckedKeys] = useState<string[]>([]);
  const [limitNotice, setLimitNotice] = useState(false);

  // Inline multi-select protected authorization map keyed by `${asset_id}@${version}`.
  const [multiAuthMap, setMultiAuthMap] = useState<Record<string, ProtectedTaskAuthorizationRequest>>({});
  const [authModalAsset, setAuthModalAsset] = useState<LibraryAssetEntry | null>(null);
  const [authPreview, setAuthPreview] = useState<ProtectedTaskPreviewResult | null>(null);
  const [authVerifying, setAuthVerifying] = useState(false);
  const [authError, setAuthError] = useState<{ code?: string; message?: string } | null>(null);

  const heading = useId();
  const dialog = useRef<HTMLDivElement>(null);
  const lastReadRequest = useRef(readRequest);
  const lastTargetRef = useRef<{ provider?: string; model?: string }>({
    provider: targetProvider,
    model: targetModel,
  });

  const canEdit = editable;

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

  const prevReceiptRef = useRef(receipt);
  // When a new turn receipt arrives, clear the prior turn's draft delta & single-turn auth so
  // Turn 2 sends judgmentSelection=undefined unless the user explicitly makes a new mid-session change.
  useEffect(() => {
    if (receipt === prevReceiptRef.current) return;
    prevReceiptRef.current = receipt;
    if (!receipt) return;
    setPendingProtectedAuth(null);
    setMultiAuthMap({});
    setPending(undefined);
    onDraft(undefined);
  }, [receipt, onDraft]);

  // Target provider/model switch revokes any in-memory protected authorization immediately (P1-2).
  useEffect(() => {
    const prev = lastTargetRef.current;
    const targetChanged = prev.provider !== targetProvider || prev.model !== targetModel;
    lastTargetRef.current = { provider: targetProvider, model: targetModel };
    if (!targetChanged) return;
    const activeAuths: ProtectedTaskAuthorizationRequest[] = [
      ...(pending?.protectedAuthorizations || []),
      ...(pending?.protectedAuthorization ? [pending.protectedAuthorization] : []),
      ...(pendingProtectedAuth ? [pendingProtectedAuth] : []),
      ...Object.values(multiAuthMap),
    ];
    if (!activeAuths.length) return;
    const nextTarget = splitModelTarget(targetModel, targetProvider);
    const allMatch =
      Boolean(nextTarget.target_provider) &&
      Boolean(nextTarget.target_model) &&
      activeAuths.every(
        (auth) =>
          auth.target_provider === nextTarget.target_provider &&
          auth.target_model === nextTarget.target_model,
      );
    if (!allMatch) {
      setPendingProtectedAuth(null);
      setMultiAuthMap({});
      if (
        pending?.protectedAuthorization ||
        pending?.protectedAuthorizations?.length ||
        isProtectedEntry(pending?.asset) ||
        pending?.assets?.some(isProtectedEntry)
      ) {
        setPending(undefined);
        onDraft(undefined);
      }
    }
  }, [targetProvider, targetModel, pending, pendingProtectedAuth, multiAuthMap, onDraft]);

  const loadLibrary = useCallback(async () => {
    setLibraryState("loading");
    try {
      const pubRes = await libraryAssets({
        includeBuiltin: true,
        lang: isZhUi ? "zh-CN" : "en",
      });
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
      // Keep non-builtin library assets first; order built-in assets with the current UI language first.
      const rank = (entry: LibraryAssetEntry): number => {
        if (!isBuiltinEntry(entry)) return 0;
        return matchesUiLanguage(entry.language, isZhUi) ? 1 : 2;
      };
      merged.sort((a, b) => rank(a) - rank(b));
      setLibraryRows(merged);
      setLibraryState("ready");
    } catch {
      setLibraryRows([]);
      setLibraryState("error");
    }
  }, [allowProtected, isZhUi]);

  const effectiveChoice: TaskJudgmentPayload =
    pending?.choice ?? receiptChoiceOf(receipt) ?? "auto";

  const isCustomMode = effectiveChoice !== "auto";
  const selectedList = selectionListOf(effectiveChoice);
  const protectedReceipt = getProtectedAuthorizationReceipt(receipt);
  const isProtectedActive = Boolean(
    protectedReceipt || pending?.protectedAuthorization || pending?.protectedAuthorizations?.length,
  );

  const openMultiPicker = (trigger?: HTMLButtonElement | null, currentChoice?: TaskJudgmentPayload) => {
    trigger?.focus({ preventScroll: true });
    const existingList = selectionListOf(currentChoice ?? effectiveChoice);
    setCheckedKeys(existingList.map((s) => assetKey(s.asset_id, s.asset_version)));
    // Seed existing authorizations from draft if present.
    const seededAuth: Record<string, ProtectedTaskAuthorizationRequest> = {};
    const draftAuths = pending?.protectedAuthorizations?.length
      ? pending.protectedAuthorizations
      : pending?.protectedAuthorization
        ? [pending.protectedAuthorization]
        : [];
    for (const auth of draftAuths) {
      if (auth.asset_id && auth.asset_version) {
        seededAuth[assetKey(auth.asset_id, auth.asset_version)] = auth;
      } else if (pending?.asset) {
        seededAuth[assetKey(pending.asset.asset_id, pending.asset.version)] = auth;
      }
    }
    setMultiAuthMap(seededAuth);
    setAuthModalAsset(null);
    setAuthError(null);
    setSearchQuery("");
    setLimitNotice(false);
    setView("choose");
    void loadLibrary();
  };

  const close = () => {
    setView(null);
    setFineInitial(undefined);
    setPendingProtectedAuth(null);
    setAuthModalAsset(null);
    setAuthError(null);
    setLimitNotice(false);
  };
  usePanelDialog(dialog, view !== null && !authModalAsset, heading, close);

  const readItems = useMemo(() => {
    const out: Array<{ entry: LibraryAssetEntry; selection: TaskJudgmentSelection; detail?: TaskJudgmentDetail }> = [];
    if (pending && pending.choice !== "auto" && pending.choice !== "none") {
      if (isSingleSelection(pending.choice) && pending.asset) {
        out.push({ entry: pending.asset, selection: pending.choice });
      } else if (isMultiSelection(pending.choice) && pending.assets?.length) {
        for (const sel of pending.choice.selections) {
          const found = pending.assets.find(
            (a) => a.asset_id === sel.asset_id && a.version === sel.asset_version,
          );
          if (found) out.push({ entry: found, selection: sel });
        }
      }
      if (out.length > 0) return out;
    }
    if (receipt) return receiptEntriesOf(receipt);
    return out;
  }, [receipt, pending]);

  const filteredRows = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return libraryRows;
    return libraryRows.filter((row) =>
      [row.title, row.label, row.asset_id, row.domain, row.summary, ...(row.keywords || [])]
        .filter(Boolean)
        .some((v) => String(v).toLowerCase().includes(q)),
    );
  }, [libraryRows, searchQuery]);

  if (!canEdit && !receipt) return null;

  // Switching capsule segments — works BEFORE Turn 1 AND MID-SESSION!
  const selectAuto = () => {
    if (!canEdit) return;
    const next: TaskJudgmentDraft = { choice: "auto" };
    setPending(next);
    setPendingProtectedAuth(null);
    setMultiAuthMap({});
    onDraft(next);
  };

  const selectCustom = (trigger: HTMLButtonElement) => {
    if (!canEdit) return;
    // Open picker without mutating active draft so Cancel/Close preserves prior mode intact.
    openMultiPicker(trigger, isCustomMode ? effectiveChoice : "none");
  };

  const startInlineProtectedAuth = async (entry: LibraryAssetEntry) => {
    setAuthModalAsset(entry);
    setAuthPreview(null);
    setAuthError(null);
    const sel: TaskJudgmentSelection = {
      asset_id: entry.asset_id,
      asset_version: entry.version,
      judgment_ids: [ALL_JUDGMENTS],
    };
    try {
      const previewFn =
        onPreviewProtectedAuthorization ??
        ((s: TaskJudgmentSelection) => {
          const explicit = parseExplicitModelTarget(targetModel, targetProvider);
          return explicit
            ? previewProtectedTaskAuthorization({
                selection: s,
                scope: "session_turn",
                target_provider: explicit.target_provider,
                target_model: explicit.target_model,
              })
            : previewProtectedTaskAuthorization({
                selection: s,
                target_provider: targetProvider,
                target_model: targetModel,
              });
        });
      const res = await previewFn(sel);
      setAuthPreview(res);
    } catch {
      setAuthPreview(null);
    }
  };

  // Encrypted personal assets can now be multi-selected alongside domain assets!
  const toggleAssetCheck = (entry: LibraryAssetEntry) => {
    const key = assetKey(entry.asset_id, entry.version);
    setLimitNotice(false);
    if (checkedKeys.includes(key)) {
      setCheckedKeys((cur) => cur.filter((item) => item !== key));
      setMultiAuthMap((cur) => {
        if (!(key in cur)) return cur;
        const copy = { ...cur };
        delete copy[key];
        return copy;
      });
      return;
    }
    if (checkedKeys.length >= MAX_MULTI_ASSETS) {
      setLimitNotice(true);
      return;
    }
    setCheckedKeys((cur) => [...cur, key]);
    if (isProtectedEntry(entry) && !multiAuthMap[key]) {
      void startInlineProtectedAuth(entry);
    }
  };

  const checkedAssets = useMemo(
    () =>
      checkedKeys
        .map((key) => libraryRows.find((r) => assetKey(r.asset_id, r.version) === key))
        .filter((r): r is LibraryAssetEntry => Boolean(r)),
    [checkedKeys, libraryRows],
  );

  const unauthorizedProtectedAssets = useMemo(
    () =>
      checkedAssets.filter(
        (entry) => isProtectedEntry(entry) && !multiAuthMap[assetKey(entry.asset_id, entry.version)],
      ),
    [checkedAssets, multiAuthMap],
  );

  const confirmMultiChoice = () => {
    if (!canEdit || unauthorizedProtectedAssets.length > 0) return;
    if (checkedAssets.length === 0) {
      const next: TaskJudgmentDraft = { choice: "none" };
      setPending(next);
      onDraft(next);
      close();
      return;
    }
    const existingList = selectionListOf(effectiveChoice);
    const selections: TaskJudgmentSelection[] = checkedAssets.map((entry) => {
      const prev = existingList.find(
        (s) => s.asset_id === entry.asset_id && s.asset_version === entry.version,
      );
      return {
        asset_id: entry.asset_id,
        asset_version: entry.version,
        judgment_ids: prev?.judgment_ids?.length ? prev.judgment_ids : [ALL_JUDGMENTS],
      };
    });
    const collectedAuths = checkedAssets
      .filter(isProtectedEntry)
      .map((entry) => multiAuthMap[assetKey(entry.asset_id, entry.version)])
      .filter((auth): auth is ProtectedTaskAuthorizationRequest => Boolean(auth));

    if (selections.length === 1) {
      const onlyAsset = checkedAssets[0];
      const next: TaskJudgmentDraft = {
        choice: selections[0],
        asset: onlyAsset,
        assets: [onlyAsset],
        assetTitle: (isProtectedEntry(onlyAsset) && onlyAsset.label?.trim()) || onlyAsset.title || onlyAsset.asset_id,
        ...(collectedAuths.length > 0
          ? { protectedAuthorization: collectedAuths[0], protectedAuthorizations: collectedAuths }
          : {}),
      };
      setPending(next);
      onDraft(next);
    } else {
      const next: TaskJudgmentDraft = {
        choice: { selections },
        asset: checkedAssets[0],
        assets: checkedAssets,
        assetTitle:
          (isProtectedEntry(checkedAssets[0]) && checkedAssets[0].label?.trim()) ||
          checkedAssets[0].title ||
          checkedAssets[0].asset_id,
        ...(collectedAuths.length > 0
          ? { protectedAuthorization: collectedAuths[0], protectedAuthorizations: collectedAuths }
          : {}),
      };
      setPending(next);
      onDraft(next);
    }
    close();
  };

  const customChipLabel = (() => {
    if (selectedList.length === 0) return t("workJudgment.pureModelShort");
    if (selectedList.length === 1) {
      const entry = pending?.asset || receipt?.asset;
      const singleTitle =
        (entry && "label" in entry && isProtectedEntry(entry) && entry.label?.trim()) ||
        pending?.assetTitle ||
        entry?.title ||
        selectedList[0].asset_id;
      return singleTitle;
    }
    return t("workJudgment.selectedCountShort", { count: selectedList.length });
  })();

  const renderReadOnlyReceipt = () => {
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
    const assets = receipt.assets?.length ? receipt.assets : receipt.asset ? [receipt.asset] : [];
    const first = assets[0];
    const firstTitle =
      first?.title || first?.asset_id || receipt.selection?.asset_id || "";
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
            <span>{t("workJudgment.encryptedAuthorizedTaskBadge")}</span>
          </span>
        )}
      </>
    );
  };

  const resolvedTarget = splitModelTarget(
    authPreview?.target_model || targetModel,
    authPreview?.target_provider || targetProvider,
  );
  const singleReadFocus =
    readItems.length === 1 && pending?.judgmentTitles?.length
      ? pending.judgmentTitles.join(" / ")
      : undefined;
  const readFocusDescId = singleReadFocus ? "work-judgment-read-focus" : undefined;

  return (
    <div className="wj-control" data-testid="work-judgment-control">
      {canEdit ? (
        <div className="wj-bar">
          {readItems.length > 0 && (
            <>
              <button
                type="button"
                className="wj-receipt-pill is-clickable"
                data-testid="work-judgment-read"
                aria-haspopup="dialog"
                aria-describedby={readFocusDescId}
                title={t("workJudgment.readInReader")}
                onClick={(event) => {
                  event.currentTarget.focus({ preventScroll: true });
                  setActiveReadIndex(0);
                  setView("read");
                }}
              >
                <Icon name="book" size={12} className="shrink-0" />
                <span className="truncate">
                  {readItems.length === 1
                    ? [
                        t("workJudgment.selected"),
                        readItems[0].entry.title || readItems[0].entry.asset_id,
                        readItems[0].entry.version || "",
                        singleReadFocus || "",
                      ]
                        .filter(Boolean)
                        .join(" · ")
                    : t("workJudgment.selectedCountShort", { count: readItems.length })}
                </span>
              </button>
              {singleReadFocus && readFocusDescId && (
                <span id={readFocusDescId} className="sr-only">
                  {singleReadFocus}
                </span>
              )}
            </>
          )}
          {isCustomMode && selectedList.length > 0 && (
            <button
              type="button"
              className="wj-selection-chip has-selection"
              data-testid="work-judgment-choose"
              aria-haspopup="dialog"
              title={customChipLabel}
              onClick={(event) => openMultiPicker(event.currentTarget)}
            >
              <span className="truncate">{customChipLabel}</span>
              <Icon name="chevronDown" size={11} className="shrink-0 opacity-70" />
            </button>
          )}
          {isProtectedActive && (
            <span
              className="inline-flex items-center gap-1 rounded-pill border border-accent/40 bg-accent-soft px-t2 py-0.5 text-caption text-accent"
              data-testid="work-judgment-protected-badge"
            >
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" aria-hidden="true">
                <rect x="4" y="11" width="16" height="10" rx="2" />
                <path d="M8 11V7a4 4 0 0 1 8 0v4" />
              </svg>
              <span>
                {receipt
                  ? t("workJudgment.encryptedAuthorizedTaskBadge")
                  : t("workJudgment.encryptedAuthorizedBadge")}
              </span>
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
              data-testid={isCustomMode && selectedList.length > 0 ? "work-judgment-mode-custom" : "work-judgment-choose"}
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
        renderReadOnlyReceipt()
      )}

      {view &&
        createPortal(
          <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-t3">
            <div
              ref={dialog}
              role="dialog"
              aria-modal="true"
              aria-labelledby={heading}
              tabIndex={-1}
              className={`wj-modal${view === "read" ? " wj-modal-reader" : ""}`}
            >
              {view === "read" && readItems.length > 0 ? (
                <>
                  <h2 id={heading} className="sr-only">
                    {t("workJudgment.reader")}
                  </h2>
                  {receipt && (
                    <div className="px-4 pt-3 pb-1 border-b border-line shrink-0">
                      <TaskJudgmentReadScope judgment={receipt} />
                    </div>
                  )}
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
                    const firstJid =
                      active.selection.judgment_ids?.[0] && active.selection.judgment_ids[0] !== ALL_JUDGMENTS
                        ? active.selection.judgment_ids[0]
                        : null;
                    return (
                      <KdnaReaderHost
                        tabId={`work-read-${assetKey(active.entry.asset_id, active.entry.version)}`}
                        active
                        descriptor={
                          isProtectedEntry(active.entry)
                            ? { kind: "library-protected", entry: active.entry }
                            : { kind: "library-public", entry: active.entry }
                        }
                        initialEntry={firstJid ? "judgment" : "asset"}
                        initialJudgmentId={firstJid}
                        onBack={close}
                      />
                    );
                  })()}
                </>
              ) : view === "fine" ? (
                <>
                  <div className="wj-modal-head">
                    <h2 id={heading} className="wj-modal-title">
                      {t("workJudgment.choose")}
                    </h2>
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
                      (isSingleSelection(effectiveChoice)
                        ? effectiveChoice
                        : effectiveChoice === "none"
                          ? "none"
                          : undefined)
                    }
                    onChange={() => {}}
                    disabled={!canEdit}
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
                          <button type="button" className="btn" onClick={close}>
                            {t("common.cancel")}
                          </button>
                          <button
                            type="button"
                            className="btn primary"
                            data-testid="work-judgment-confirm"
                            disabled={!selected || !canEdit}
                            onClick={() => {
                              if (!selected) return;
                              const authorization = isProtectedEntry(selectedAsset) ? pendingProtectedAuth : null;
                              const next: TaskJudgmentDraft = {
                                choice: selected,
                                asset: selectedAsset,
                                assets: selectedAsset ? [selectedAsset] : undefined,
                                judgmentTitles: selectedTitles,
                                ...(authorization
                                  ? {
                                      protectedAuthorization: authorization,
                                      protectedAuthorizations: [authorization],
                                    }
                                  : {}),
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
                      <h2 id={heading} className="wj-modal-title">
                        {t("workJudgment.pickerTitle")}
                      </h2>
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
                        const isBuiltin = isBuiltinEntry(entry);
                        const hasAuth = Boolean(multiAuthMap[key]);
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
                                  <span className="wj-asset-ver">{`v${entry.version}`}</span>
                                  {isBuiltin && (
                                    <span className="wj-asset-tag is-builtin" data-testid={`work-multi-builtin-${key}`}>
                                      {t("workJudgment.builtinTag")}
                                    </span>
                                  )}
                                  {isProt && (
                                    <span className="wj-asset-tag">{t("workJudgment.encryptedTag")}</span>
                                  )}
                                  {isProt && checked && hasAuth && (
                                    <span className="wj-asset-tag is-authorized" data-testid={`work-multi-authorized-${key}`}>
                                      {t("workJudgment.encryptedAuthorizedBadge")}
                                    </span>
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
                            <div className="flex items-center gap-1 shrink-0">
                              {isProt && checked && !hasAuth && (
                                <button
                                  type="button"
                                  className="wj-fine-btn"
                                  data-testid={`work-multi-auth-${key}`}
                                  onClick={() => void startInlineProtectedAuth(entry)}
                                >
                                  {t("workJudgment.encryptedAuthorize")}
                                </button>
                              )}
                              <button
                                type="button"
                                className="wj-fine-btn"
                                data-testid={`work-multi-fine-${key}`}
                                onClick={() => {
                                  const existingSel = selectedList.find(
                                    (s) => s.asset_id === entry.asset_id && s.asset_version === entry.version,
                                  );
                                  setFineInitial({
                                    asset_id: entry.asset_id,
                                    asset_version: entry.version,
                                    judgment_ids: existingSel?.judgment_ids ? [...existingSel.judgment_ids] : [],
                                  });
                                  setView("fine");
                                }}
                              >
                                {t("workJudgment.pickerFineGrained")}
                              </button>
                            </div>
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

                  {unauthorizedProtectedAssets.length > 0 && (
                    <div className="wj-limit-note" role="status" data-testid="work-judgment-auth-pending">
                      {t("workJudgment.encryptedAuthPending", { count: unauthorizedProtectedAssets.length })}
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
                            setMultiAuthMap({});
                            setLimitNotice(false);
                          }}
                        >
                          {t("workJudgment.pickerClear")}
                        </button>
                      )}
                    </div>
                    <div className="wj-modal-actions">
                      <button type="button" className="btn" onClick={close}>
                        {t("common.cancel")}
                      </button>
                      <button
                        type="button"
                        className="btn primary"
                        data-testid="work-judgment-confirm"
                        disabled={unauthorizedProtectedAssets.length > 0}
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

      {authModalAsset && (
        <ProtectedTaskAuthModal
          open
          asset={authModalAsset}
          selectedJudgments={[{ judgment_id: ALL_JUDGMENTS, focus: t("workJudgment.encryptedAuthInlineHint") }]}
          targetProvider={resolvedTarget.target_provider}
          targetModel={resolvedTarget.target_model}
          deviceKeyAvailable={
            authPreview?.unlock?.device_key_available ?? Boolean(authModalAsset.protection?.key_ref)
          }
          hasRecovery={
            authPreview?.unlock?.has_recovery ?? Boolean(authModalAsset.protection?.has_recovery)
          }
          recoverySlotIndex={
            authPreview?.unlock?.recovery_slot_index ?? authModalAsset.protection?.recovery_slot_index ?? null
          }
          verifying={authVerifying}
          errorCode={authError?.code}
          errorMessage={authError?.message}
          onCancel={() => {
            setAuthModalAsset(null);
            setAuthError(null);
          }}
          onConfirm={async (authorization) => {
            const targetAsset = authModalAsset;
            const sel: TaskJudgmentSelection = {
              asset_id: targetAsset.asset_id,
              asset_version: targetAsset.version,
              judgment_ids: [ALL_JUDGMENTS],
            };
            const authWithAsset: ProtectedTaskAuthorizationRequest = {
              ...authorization,
              asset_id: targetAsset.asset_id,
              asset_version: targetAsset.version,
            };
            setAuthVerifying(true);
            setAuthError(null);
            try {
              const verifyFn =
                onVerifyProtectedAuthorization ??
                ((s: TaskJudgmentSelection, auth: ProtectedTaskAuthorizationRequest) =>
                  verifyProtectedTaskAuthorization({
                    selection: s,
                    protected_authorization: auth,
                    scope: "session_turn",
                    target_provider: auth.target_provider,
                    target_model: auth.target_model,
                  }));
              const res = await verifyFn(sel, authWithAsset);
              if (!res.ok) {
                setAuthError({ code: res.code, message: res.error });
                return;
              }
              const key = assetKey(targetAsset.asset_id, targetAsset.version);
              setMultiAuthMap((cur) => ({ ...cur, [key]: authWithAsset }));
              setAuthModalAsset(null);
              setAuthError(null);
            } catch (exc) {
              setAuthError({
                code: "KDNA_TASK_PROTECTED_UNLOCK_FAILED",
                message: exc instanceof Error ? exc.message : String(exc),
              });
            } finally {
              setAuthVerifying(false);
            }
          }}
        />
      )}
    </div>
  );
}
