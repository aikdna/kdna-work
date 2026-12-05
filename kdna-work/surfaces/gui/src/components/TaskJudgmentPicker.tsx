import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { getTasks, libraryAssets, libraryNativeRead, type LibraryAssetEntry, type LibraryNativeRead, type TaskJudgmentPayload, type TaskJudgmentSelection } from "../api";
import {
  isProtectedEntry,
  isZhLocale,
  listProtectedPersonalAssets,
  previewProtectedTaskAuthorization,
  protectedTaskErrorMessage,
  readProtectedTaskCatalog,
  splitModelTarget,
  type ProtectedTaskAuthorizationRequest,
  type ProtectedTaskPreviewResult,
} from "../api/protectedTask";
import type { TaskJudgmentReference } from "../types";
import { AsyncNote, type AsyncState } from "./AsyncState";
import { compareVersion, passwordSlot } from "./KdnaPersonalCopy";
import { ProtectedTaskAuthModal, type ProtectedJudgmentOption } from "./ProtectedTaskAuthModal";
import { CARD } from "./kdna-ui";

type Load<T> = { state: AsyncState | "idle"; data?: T; code?: string; message?: string };
const loading = <T,>(): Load<T> => ({ state: "loading" });
const MODE_NONE = "none" as const;
const MODE_SELECTED = "selected" as const;
const CHIP = "text-caption px-t2 py-t1 rounded-pill border";
const ASSET_SOURCES = new Map([
  ["official-pack", "tasks.createAssetOfficialSource"],
  ["local", "tasks.createAssetLocalSource"],
  ["work-authoring", "tasks.createAssetWorkSource"],
  ["work-revision", "tasks.createAssetWorkSource"],
  ["builtin", "workJudgment.builtinTag"],
  ["bundled", "workJudgment.builtinTag"],
]);
const SELECTION_ERRORS = new Map([
  ["KDNA_TASK_SELECTION_INVALID", "tasks.createSelectRequired"],
  ["KDNA_TASK_SELECTION_SINGLE_JUDGMENT_REQUIRED", "tasks.createSingleRequired"],
  ["KDNA_TASK_SELECTION_LIMIT_EXCEEDED", "tasks.createSelectionLimit"],
  ["KDNA_TASK_SELECTION_NOT_FOUND", "tasks.createAssetUnavailable"],
  ["KDNA_TASK_SELECTION_DISABLED", "tasks.createAssetUnavailable"],
  ["KDNA_TASK_SELECTION_PROTECTED_UNSUPPORTED", "tasks.createAssetUnavailable"],
  ["KDNA_TASK_PROTECTED_AUTHORIZATION_REQUIRED", "tasks.createAssetUnavailable"],
  ["KDNA_TASK_PROTECTED_DISCLOSURE_REQUIRED", "tasks.createAssetUnavailable"],
  ["KDNA_TASK_PROTECTED_TARGET_MISMATCH", "tasks.createAssetUnavailable"],
  ["KDNA_TASK_PROTECTED_UNLOCK_FAILED", "tasks.createSelectionReadFailed"],
  ["KDNA_TASK_SELECTION_UNVERIFIED", "tasks.createAssetUnavailable"],
  ["KDNA_TASK_READ_FAILED", "tasks.createSelectionReadFailed"],
  ["KDNA_TASK_READ_INCOMPLETE", "tasks.createSelectionReadFailed"],
  ["KDNA_TASK_READ_BUDGET", "tasks.createBudgetExceeded"],
  ["KDNA_TASK_CONTEXT_TOO_LARGE", "tasks.createBudgetExceeded"],
]);

const PICKER_PROTECTED_COPY = {
  zh: {
    lockedBadge: "个人加密",
    unlockCatalogTitle: "个人加密判断已锁定，点击下方按钮临时查看目录以勾选条目（不会发送给模型）。",
    unlockDeviceBtn: "用本机密钥查看目录",
    unlockRecoveryBtn: "用恢复码查看目录",
    recoveryPlaceholder: "输入恢复码（仅驻留内存）",
    unlockPasswordBtn: "用原口令查看目录",
    passwordPlaceholder: "输入原口令（仅驻留内存）",
    authRequiredNote: "已选个人加密判断，需要完成单次任务显式授权后才能提交。",
    authorizeBtn: "单次任务授权确认",
    authorizedBanner: (target: string) => `已按单次任务授权 · ${target} · 零明文落盘`,
    revokeBtn: "撤销授权",
  },
  en: {
    lockedBadge: "Encrypted",
    unlockCatalogTitle: "This personal encrypted judgment is locked. Unlock its catalog locally to select entries (nothing is sent to any model yet).",
    unlockDeviceBtn: "Unlock catalog with device key",
    unlockRecoveryBtn: "Unlock catalog with recovery code",
    recoveryPlaceholder: "Enter recovery code (memory only)",
    unlockPasswordBtn: "Unlock catalog with the original password",
    passwordPlaceholder: "Enter original password (memory only)",
    authRequiredNote: "Encrypted judgments require explicit single-task authorization before dispatch.",
    authorizeBtn: "Authorize for this task",
    authorizedBanner: (target: string) => `Authorized for single task · ${target} · Zero plaintext persisted`,
    revokeBtn: "Revoke",
  },
} as const;

export type TaskJudgmentChoice = TaskJudgmentSelection | "none";
export type WorkJudgmentChoice = TaskJudgmentPayload;
export type TaskJudgmentDraft = {
  choice: WorkJudgmentChoice;
  asset?: LibraryAssetEntry;
  assets?: LibraryAssetEntry[];
  assetTitle?: string;
  judgmentTitles?: string[];
  protectedAuthorization?: ProtectedTaskAuthorizationRequest | null;
  protectedAuthorizations?: ProtectedTaskAuthorizationRequest[] | null;
};

export function taskJudgmentErrorKey(code?: string): string | undefined {
  return code ? SELECTION_ERRORS.get(code) : undefined;
}

function catalogPasswordSlot(asset?: LibraryAssetEntry) {
  if (!asset?.protection?.has_recovery) {
    return passwordSlot(asset?.protection?.slots);
  }
}

export function TaskJudgmentPicker({
  maxJudgmentIds,
  disabled,
  testPrefix,
  reference,
  initialChoice,
  allowProtected = false,
  protectedOnly = false,
  includeHiddenProtected = true,
  targetProvider,
  targetModel,
  onProtectedAuthorizationChange,
  onPreviewProtectedAuthorization,
  onVerifyProtectedAuthorization,
  onChange,
  children,
}: {
  maxJudgmentIds?: number;
  disabled?: boolean;
  testPrefix: string;
  reference?: TaskJudgmentReference;
  initialChoice?: TaskJudgmentChoice;
  allowProtected?: boolean;
  protectedOnly?: boolean;
  includeHiddenProtected?: boolean;
  targetProvider?: string;
  targetModel?: string;
  onProtectedAuthorizationChange?: (authorization: ProtectedTaskAuthorizationRequest | null) => void;
  onPreviewProtectedAuthorization?: (
    selection: TaskJudgmentSelection,
  ) => Promise<ProtectedTaskPreviewResult>;
  onVerifyProtectedAuthorization?: (
    selection: TaskJudgmentSelection,
    authorization: ProtectedTaskAuthorizationRequest,
  ) => Promise<{ ok: boolean; code?: string; error?: string }>;
  onChange: () => void;
  children: (choice: TaskJudgmentChoice | undefined, hasMode: boolean, asset: LibraryAssetEntry | undefined, judgmentTitles: string[]) => ReactNode;
}) {
  const { t, i18n } = useTranslation();
  const zh = isZhLocale(i18n.language);
  const pCopy = zh ? PICKER_PROTECTED_COPY.zh : PICKER_PROTECTED_COPY.en;
  const judgmentGroupId = useId();
  const catalogRequest = useRef(0);
  const previewRequest = useRef(0);
  const initialSelection = initialChoice === MODE_NONE ? undefined : initialChoice;
  const initialAssetKey = initialSelection ? `${initialSelection.asset_id}@${initialSelection.asset_version}` : "";
  const [mode, setMode] = useState<"" | typeof MODE_SELECTED | typeof MODE_NONE>(
    protectedOnly ? MODE_SELECTED
      : initialChoice === MODE_NONE ? MODE_NONE : (initialSelection || reference) ? MODE_SELECTED : "",
  );
  const [assets, setAssets] = useState<Load<LibraryAssetEntry[]>>(loading());
  const [assetKey, setAssetKey] = useState(initialAssetKey);
  const [catalog, setCatalog] = useState<Load<LibraryNativeRead>>({ state: "idle" });
  const [judgmentIds, setJudgmentIds] = useState<string[]>(() => [...(initialSelection?.judgment_ids ?? [])]);
  const [catalogCredential, setCatalogCredential] = useState("");
  const [protectedAuth, setProtectedAuth] = useState<ProtectedTaskAuthorizationRequest | null>(null);
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [authVerifying, setAuthVerifying] = useState(false);
  const [authError, setAuthError] = useState<{ code?: string; message?: string } | null>(null);
  const [serverPreview, setServerPreview] = useState<ProtectedTaskPreviewResult | null>(null);

  const resolvedTarget = splitModelTarget(targetModel, targetProvider);
  const effectiveTarget = {
    target_provider: serverPreview?.target_provider || resolvedTarget.target_provider,
    target_model: serverPreview?.target_model || resolvedTarget.target_model,
  };

  const clearProtectedAuth = () => {
    setProtectedAuth(null);
    setAuthError(null);
    setServerPreview(null);
    onProtectedAuthorizationChange?.(null);
  };

  // Any target provider/model prop change invalidates server preview & existing authorization immediately.
  const prevTargetPropRef = useRef({ provider: targetProvider, model: targetModel });
  useEffect(() => {
    const prev = prevTargetPropRef.current;
    const propChanged = prev.provider !== targetProvider || prev.model !== targetModel;
    prevTargetPropRef.current = { provider: targetProvider, model: targetModel };
    if (propChanged) {
      setServerPreview(null);
    }
    if (!protectedAuth) return;
    if (
      propChanged ||
      protectedAuth.target_provider !== effectiveTarget.target_provider ||
      protectedAuth.target_model !== effectiveTarget.target_model
    ) {
      setProtectedAuth(null);
      onProtectedAuthorizationChange?.(null);
    }
  }, [
    protectedAuth,
    targetProvider,
    targetModel,
    effectiveTarget.target_provider,
    effectiveTarget.target_model,
    onProtectedAuthorizationChange,
  ]);

  const loadAssets = () => {
    setAssets(loading());
    const mainPromise = libraryAssets({
      includeBuiltin: true,
      lang: zh ? "zh-CN" : "en",
    });
    const hiddenPromise = allowProtected && includeHiddenProtected
      ? listProtectedPersonalAssets().catch(() => ({ ok: false, assets: [] as LibraryAssetEntry[] }))
      : Promise.resolve({ ok: true, assets: [] as LibraryAssetEntry[] });

    Promise.all([mainPromise, hiddenPromise])
      .then(([body, personal]) => {
        if (!body.ok) throw new Error("library_assets_unavailable");
        const baseRows = body.assets || [];
        if (!allowProtected) {
          const rows = baseRows.filter((entry) => !isProtectedEntry(entry));
          setAssets({ state: rows.length ? "ready" : "empty", data: rows });
          return;
        }
        const seen = new Set<string>();
        const merged: LibraryAssetEntry[] = [];
        for (const entry of [...baseRows, ...(personal.assets || [])]) {
          if (protectedOnly && !isProtectedEntry(entry)) continue;
          const key = `${entry.asset_id}@${entry.version}`;
          if (seen.has(key)) continue;
          seen.add(key);
          merged.push(entry);
        }
        setAssets({ state: merged.length ? "ready" : "empty", data: merged });
      })
      .catch(() => setAssets({
        state: "error",
        code: "library_assets_unavailable",
        message: t("tasks.createAssetFailed"),
      }));
  };

  useEffect(() => { loadAssets(); }, [allowProtected, includeHiddenProtected, protectedOnly]);

  // The task inbox already has this capability. A project reads it only when
  // its optional picker is open and falls back to one on an older sidecar.
  const [runtimeLimit, setRuntimeLimit] = useState(1);
  useEffect(() => {
    if (maxJudgmentIds !== undefined) return;
    let current = true;
    void getTasks().then(snapshot => {
      if (current) setRuntimeLimit(snapshot.max_judgment_ids ?? 1);
    }).catch(() => {});
    return () => { current = false; };
  }, [maxJudgmentIds]);
  const limit = maxJudgmentIds ?? runtimeLimit;

  const rows = assets.data || [];
  const selected = rows.find(entry => `${entry.asset_id}@${entry.version}` === assetKey);
  const selectedIsProtected = isProtectedEntry(selected);
  const catalogRows = catalog.data?.catalog ?? [];
  const missingJudgments = catalog.state === "ready"
    && !judgmentIds.every(id => catalogRows.some(row => row.judgment_id === id));
  const initialUnavailable = Boolean(initialAssetKey && assetKey === initialAssetKey
    && (assets.state === "ready" || assets.state === "empty")
    && (selected?.state !== "enabled" || missingJudgments));
  const namedTitle = reference?.title.trim().toLowerCase();
  const wantedVersion = reference?.version_mode === "exact" ? reference.version : undefined;
  const matchesTitle = (entry: LibraryAssetEntry) => !!namedTitle && entry.title?.trim().toLowerCase() === namedTitle;
  const priority = (entry: LibraryAssetEntry) => matchesTitle(entry) ? (entry.version === wantedVersion ? 2 : 1) : 0;
  const displayRows = reference ? [...rows].sort((a, b) =>
    priority(b) - priority(a) || (matchesTitle(a) && matchesTitle(b) ? compareVersion(b.version, a.version) : 0),
  ) : rows;
  const matching = reference ? rows.filter(entry => matchesTitle(entry) && (!wantedVersion || entry.version === wantedVersion)) : [];
  const referenceMessage = !reference ? undefined
    : !matching.length ? wantedVersion ? "tasks.createAssetRequestedVersionMissing" : "tasks.createAssetRequestedTitleMissing"
    : !matching.some(entry => entry.state === "enabled") ? "tasks.createAssetRequestedUnavailable"
    : reference.version_mode === "exact" ? "tasks.createAssetRequestedExact"
    : reference.version_mode === "latest" ? "tasks.createAssetRequestedLatest"
    : "tasks.createAssetRequestedChoose";

  const unlockProtectedCatalog = (entry: LibraryAssetEntry, credential?: string) => {
    const request = ++catalogRequest.current;
    setCatalog({ state: "loading" });
    const passwordSlot = catalogPasswordSlot(entry);
    const recoverySlot = entry.protection?.recovery_slot_index;
    readProtectedTaskCatalog({
      asset_id: entry.asset_id,
      version: entry.version,
      ...(credential && passwordSlot ? { password: credential, slot_index: passwordSlot.index }
        : credential?.trim() ? { recovery_code: credential.trim(), slot_index: recoverySlot } : {}),
    })
      .then((result) => {
        if (request !== catalogRequest.current) return;
        if (!result.ok) {
          setCatalog({
            state: "error",
            code: result.code || result.error || "protected_catalog_failed",
            message: protectedTaskErrorMessage(result.code, i18n.language),
          });
          return;
        }
        const catalogRows = result.catalog || [];
        setCatalog({
          state: catalogRows.length ? "ready" : "empty",
          data: { ok: true, catalog: catalogRows },
        });
      })
      .catch(() => {
        if (request !== catalogRequest.current) return;
        setCatalog({
          state: "error",
          code: "protected_catalog_failed",
          message: protectedTaskErrorMessage(undefined, i18n.language),
        });
      });
  };

  const readPublicCatalog = useCallback((entry: LibraryAssetEntry) => {
    const request = ++catalogRequest.current;
    setCatalog({ state: "loading" });
    libraryNativeRead({
      asset_id: entry.asset_id,
      version: entry.version,
      mode: "catalog",
      budget: 1_000_000,
    })
      .then((result) => {
        if (request !== catalogRequest.current) return;
        if (!result.ok) {
          setCatalog({
            state: "error",
            code: result.control_code || result.error || "read_catalog_failed",
            message: t("tasks.createJudgmentFailed"),
          });
          return;
        }
        const rows = result.catalog || [];
        setCatalog({ state: rows.length ? "ready" : "empty", data: result });
      })
      .catch(() => {
        if (request !== catalogRequest.current) return;
        setCatalog({
          state: "error",
          code: "read_catalog_failed",
          message: t("tasks.createJudgmentFailed"),
        });
      });
  }, [t]);

  useEffect(() => {
    // A reopened draft starts with exact coordinates. Read their catalog only when the listed
    // asset matches its ID and version. Protected assets still require their explicit unlock.
    if (selected?.state === "enabled" && !selectedIsProtected && catalog.state === "idle") {
      readPublicCatalog(selected);
    }
  }, [selected, selectedIsProtected, catalog.state, readPublicCatalog]);

  const selectAsset = (entry: LibraryAssetEntry) => {
    if (entry.state !== "enabled") return;
    setMode(MODE_SELECTED);
    setAssetKey(`${entry.asset_id}@${entry.version}`);
    setJudgmentIds([]);
    setCatalogCredential("");
    clearProtectedAuth();
    onChange();
    if (isProtectedEntry(entry)) {
      catalogRequest.current++;
      setCatalog({ state: "idle" });
      return;
    }
    readPublicCatalog(entry);
  };

  const chooseNone = () => {
    catalogRequest.current++;
    setMode(MODE_NONE);
    setAssetKey("");
    setJudgmentIds([]);
    setCatalogCredential("");
    setCatalog({ state: "idle" });
    clearProtectedAuth();
    onChange();
  };

  const chooseSelected = () => {
    setMode(MODE_SELECTED);
    onChange();
  };

  const singleJudgment = limit === 1;
  const validJudgmentCount = judgmentIds.length >= 1 && judgmentIds.length <= limit;
  const changeJudgment = (id: string, checked: boolean) => {
    onChange();
    if (protectedAuth) clearProtectedAuth();
    if (singleJudgment) {
      setJudgmentIds([id]);
    } else {
      setJudgmentIds((current) => {
        if (!checked) return current.filter((item) => item !== id);
        if (current.includes(id) || current.length >= limit) return current;
        return [...current, id];
      });
    }
  };

  const protectedAuthMatchesSelection = Boolean(
    selected &&
      selectedIsProtected &&
      protectedAuth &&
      protectedAuth.authorized === true &&
      protectedAuth.disclosure_acknowledged === true &&
      protectedAuth.asset_id === selected.asset_id &&
      protectedAuth.asset_version === selected.version &&
      protectedAuth.selected_judgment_ids.length === judgmentIds.length &&
      protectedAuth.selected_judgment_ids.every((id) => judgmentIds.includes(id)) &&
      (!effectiveTarget.target_provider || protectedAuth.target_provider === effectiveTarget.target_provider) &&
      (!effectiveTarget.target_model || protectedAuth.target_model === effectiveTarget.target_model),
  );

  const selectionReady =
    mode === MODE_SELECTED &&
    selected?.state === "enabled" &&
    catalog.state === "ready" &&
    validJudgmentCount &&
    !missingJudgments &&
    (!selectedIsProtected || protectedAuthMatchesSelection);

  const choice: TaskJudgmentChoice | undefined = mode === MODE_NONE ? MODE_NONE
    : selectionReady && selected
      ? { asset_id: selected.asset_id, asset_version: selected.version, judgment_ids: [...judgmentIds] }
      : undefined;

  const selectedJudgmentOptions: ProtectedJudgmentOption[] = judgmentIds.map((id) => {
    const match = catalogRows.find((row) => row.judgment_id === id);
    return { judgment_id: id, focus: match?.focus };
  });

  const handleConfirmProtectedAuth = async (authorization: ProtectedTaskAuthorizationRequest) => {
    if (!selected) return;
    if (onVerifyProtectedAuthorization) {
      setAuthVerifying(true);
      setAuthError(null);
      try {
        const res = await onVerifyProtectedAuthorization(
          { asset_id: selected.asset_id, asset_version: selected.version, judgment_ids: [...judgmentIds] },
          authorization,
        );
        if (!res.ok) {
          setAuthError({ code: res.code, message: res.error });
          return;
        }
      } catch {
        setAuthError({ code: "KDNA_TASK_PROTECTED_UNLOCK_FAILED" });
        return;
      } finally {
        setAuthVerifying(false);
      }
    }
    setProtectedAuth(authorization);
    setAuthError(null);
    setAuthModalOpen(false);
    onProtectedAuthorizationChange?.(authorization);
    onChange();
  };

  const openProtectedAuthModal = () => {
    setAuthError(null);
    setAuthModalOpen(true);
    if (!selected || !judgmentIds.length) return;
    const req = ++previewRequest.current;
    const selectionPayload: TaskJudgmentSelection = {
      asset_id: selected.asset_id,
      asset_version: selected.version,
      judgment_ids: [...judgmentIds],
    };
    const previewCall = onPreviewProtectedAuthorization
      ? onPreviewProtectedAuthorization(selectionPayload)
      : previewProtectedTaskAuthorization({
          selection: selectionPayload,
          target_provider: targetProvider,
          target_model: targetModel,
        });
    void Promise.resolve(previewCall)
      .then((res) => {
        if (previewRequest.current !== req || !res || typeof res !== "object") return;
        if (res.ok) {
          setServerPreview(res);
          setAuthError(null);
        } else if (res.code) {
          setServerPreview(null);
          setAuthError({ code: res.code, message: res.error });
        }
      })
      .catch(() => {
        // Keep graceful local target fallback when backend preview is unavailable in isolated unit tests.
      });
  };

  const hasDeviceKeySlot =
    serverPreview?.unlock?.device_key_available !== undefined
      ? serverPreview.unlock.device_key_available
      : Boolean(selected?.protection?.key_ref?.account || !selected?.protection);
  const hasRecoverySlot =
    serverPreview?.unlock?.has_recovery !== undefined
      ? serverPreview.unlock.has_recovery
      : Boolean(selected?.protection?.has_recovery);
  const effectiveRecoverySlotIndex =
    serverPreview?.unlock?.recovery_slot_index !== undefined
      ? serverPreview.unlock.recovery_slot_index
      : selected?.protection?.recovery_slot_index;
  const usesPassword = Boolean(catalogPasswordSlot(selected));
  const catalogUnlockLabel = usesPassword ? pCopy.unlockPasswordBtn : pCopy.unlockRecoveryBtn;
  const catalogUnlockId = `${testPrefix}-protected-unlock-${usesPassword ? "password" : "recovery"}`;

  return (
    <>
      <fieldset className="min-w-0 space-y-t3" disabled={disabled}>
        {!protectedOnly && <div role="radiogroup" aria-label={t("tasks.createModeLabel")} className="space-y-t2">
          <div className="text-caption text-muted">{t("tasks.createModeLabel")}</div>
          <div className="flex flex-wrap gap-t2">
            <button type="button" role="radio" aria-checked={mode === MODE_SELECTED}
              className={CHIP + (mode === MODE_SELECTED ? " border-accent text-accent" : " border-line text-muted")}
              data-testid={`${testPrefix}-mode-selected`} onClick={chooseSelected}>
              {t("tasks.createModeSelected")}
            </button>
            <button type="button" role="radio" aria-checked={mode === MODE_NONE}
              className={CHIP + (mode === MODE_NONE ? " border-accent text-accent" : " border-line text-muted")}
              data-testid={`${testPrefix}-mode-none`} onClick={chooseNone}>
              {t("tasks.createModeNone")}
            </button>
          </div>
          {mode === MODE_NONE && (
            <p className="text-caption text-muted" data-testid={`${testPrefix}-none-note`}>{t("tasks.createNoneNote")}</p>
          )}
        </div>}

        {mode === MODE_SELECTED && (
          <div className="space-y-t2" data-testid={`${testPrefix}-selection`}>
            <div className="text-caption text-muted">{t("tasks.createAssetLabel")}</div>
            {referenceMessage && (assets.state === "ready" || assets.state === "empty") &&
              <p className="text-caption text-ink [overflow-wrap:anywhere]" role="status">
                {t(referenceMessage, { title: reference?.title, version: wantedVersion })}
              </p>}
            {initialUnavailable && <p className="text-caption text-muted" role="status">
              {t("workJudgment.currentSelectionUnavailable")}
            </p>}
            {assets.state === "loading" && <AsyncNote kind="loading" text={t("tasks.createAssetLoading")} testId={`${testPrefix}-assets-loading`} />}
            {assets.state === "error" && (
              <AsyncNote kind="error" text={`${assets.code}: ${assets.message || ""}`}
                onRetry={loadAssets} testId={`${testPrefix}-assets-error`} />
            )}
            {assets.state === "empty" && <p className="text-caption text-muted" data-testid={`${testPrefix}-assets-empty`}>
              {t(protectedOnly ? "tasks.phoneAuthorization.assetEmpty" : "tasks.createAssetEmpty")}
            </p>}
            {assets.state === "ready" && (
              <div className="space-y-t1 max-h-56 overflow-auto" data-testid={`${testPrefix}-assets`}>
                {displayRows.map((entry) => {
                  const key = `${entry.asset_id}@${entry.version}`;
                  const enabled = entry.state === "enabled";
                  const active = assetKey === key;
                  const entryProtected = isProtectedEntry(entry);
                  const source = matchesTitle(entry) ? ASSET_SOURCES.get(entry.source) : undefined;
                  const displayName = (entryProtected && entry.label?.trim()) || entry.title || entry.asset_id;
                  return (
                    <button type="button" key={key} disabled={!enabled}
                      aria-pressed={active}
                      className={[CARD, "w-full text-left p-t2", active ? "border-accent" : "", enabled ? "" : "opacity-50"].filter(Boolean).join(" ")}
                      data-testid={`${testPrefix}-asset-${key}`}
                      data-asset-state={entry.state}
                      data-asset-protected={entryProtected ? "true" : undefined}
                      onClick={() => selectAsset(entry)}>
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-body text-ink">{displayName}</span>
                        {entryProtected && (
                          <span
                            className="inline-flex items-center gap-1 rounded-pill border border-accent/40 bg-accent-soft px-t2 py-0.5 text-caption text-accent shrink-0"
                            data-testid={`${testPrefix}-asset-lock-${key}`}
                          >
                            <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" aria-hidden="true">
                              <rect x="4" y="11" width="16" height="10" rx="2" />
                              <path d="M8 11V7a4 4 0 0 1 8 0v4" />
                            </svg>
                            <span>{pCopy.lockedBadge}</span>
                          </span>
                        )}
                      </div>
                      <div className="text-caption text-muted [overflow-wrap:anywhere]">
                        {entry.asset_id} · {entry.version}{source ? ` · ${t(source)}` : ""}
                      </div>
                      {!enabled && <div className="text-caption text-danger" data-testid={`${testPrefix}-asset-disabled-${key}`}>{t("tasks.createAssetDisabled")}</div>}
                    </button>
                  );
                })}
              </div>
            )}

            {selected && selected.state === "enabled" && (
              <fieldset className="min-w-0 space-y-t1">
                <legend className="text-caption text-muted">{t(singleJudgment ? "tasks.createJudgmentSingleLabel" : "tasks.createJudgmentLabel", { max: limit })}</legend>
                {selectedIsProtected && catalog.state === "idle" && (
                  <div className={CARD + " p-t2 space-y-t2"} data-testid={`${testPrefix}-protected-unlock-panel`}>
                    <p className="text-caption text-muted">{pCopy.unlockCatalogTitle}</p>
                    <div className="flex flex-wrap items-center gap-t2">
                      {hasDeviceKeySlot && (
                        <button
                          type="button"
                          className="text-caption px-t2 py-t1 rounded-tok border border-accent text-accent"
                          data-testid={`${testPrefix}-protected-unlock-device`}
                          onClick={() => unlockProtectedCatalog(selected)}
                        >
                          {pCopy.unlockDeviceBtn}
                        </button>
                      )}
                      {(hasRecoverySlot || !hasDeviceKeySlot || usesPassword) && (
                        <div className="flex flex-wrap items-center gap-t1">
                          <input
                            type="password"
                            autoComplete="off"
                            spellCheck={false}
                            value={catalogCredential}
                            placeholder={usesPassword ? pCopy.passwordPlaceholder : pCopy.recoveryPlaceholder}
                            aria-label={catalogUnlockLabel}
                            className="rounded-tok border border-line bg-transparent px-t2 py-t1 text-caption text-ink"
                            data-testid={`${catalogUnlockId}-input`}
                            onChange={(event) => setCatalogCredential(event.target.value)}
                          />
                          <button
                            type="button"
                            disabled={!(usesPassword ? catalogCredential : catalogCredential.trim())}
                            className="text-caption px-t2 py-t1 rounded-tok border border-line text-ink disabled:opacity-40"
                            data-testid={catalogUnlockId}
                            onClick={() => unlockProtectedCatalog(selected, catalogCredential)}
                          >
                            {catalogUnlockLabel}
                          </button>
                        </div>
                      )}
                    </div>
                  </div>
                )}
                {catalog.state === "loading" && <AsyncNote kind="loading" text={t("tasks.createJudgmentLoading")} testId={`${testPrefix}-judgments-loading`} />}
                {catalog.state === "error" && (
                  <AsyncNote kind="error" text={`${catalog.code}: ${catalog.message || ""}`}
                    onRetry={() => selectedIsProtected ? unlockProtectedCatalog(selected, catalogCredential || undefined) : readPublicCatalog(selected)}
                    testId={`${testPrefix}-judgments-error`} />
                )}
                {catalog.state === "empty" && <p className="text-caption text-muted" data-testid={`${testPrefix}-judgments-empty`}>{t("tasks.createJudgmentEmpty")}</p>}
                {catalog.state === "ready" && (
                  <div className="max-h-56 overflow-auto p-1" data-testid={`${testPrefix}-judgments`}>
                    {catalogRows.map((row) => {
                      const checked = judgmentIds.includes(row.judgment_id) && (!singleJudgment || validJudgmentCount);
                      const atLimit = !singleJudgment && !checked && judgmentIds.length >= limit;
                      return (
                        <label key={row.judgment_id} className="flex min-h-11 items-center gap-t2 rounded-tok p-t1 text-caption text-ink focus-within:ring-1 focus-within:ring-inset focus-within:ring-accent sm:min-h-8">
                          <input
                            type={singleJudgment ? "radio" : "checkbox"}
                            name={judgmentGroupId}
                            value={row.judgment_id}
                            checked={checked}
                            disabled={atLimit}
                            className="shrink-0 accent-accent"
                            data-testid={`${testPrefix}-judgment-${row.judgment_id}`}
                            onChange={(event) => changeJudgment(row.judgment_id, event.target.checked)}
                          />
                          <span className="min-w-0 [overflow-wrap:anywhere]">
                            {row.focus || row.judgment_id}
                            {row.focus && <code className="block text-muted">{row.judgment_id}</code>}
                          </span>
                        </label>
                      );
                    })}
                  </div>
                )}

                {selectedIsProtected && validJudgmentCount && (
                  <div className={CARD + " p-t2 space-y-t1"} data-testid={`${testPrefix}-protected-auth-status`}>
                    {protectedAuthMatchesSelection && protectedAuth ? (
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span
                          className="text-caption text-accent font-medium"
                          data-testid={`${testPrefix}-protected-authorized-banner`}
                        >
                          {pCopy.authorizedBanner(`${protectedAuth.target_provider} / ${protectedAuth.target_model}`)}
                        </span>
                        <button
                          type="button"
                          className="text-caption px-t2 py-0.5 rounded-tok border border-line text-muted"
                          data-testid={`${testPrefix}-protected-revoke`}
                          onClick={clearProtectedAuth}
                        >
                          {pCopy.revokeBtn}
                        </button>
                      </div>
                    ) : (
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-caption text-muted">{pCopy.authRequiredNote}</span>
                        <button
                          type="button"
                          className="text-caption px-t2 py-t1 rounded-tok border border-accent bg-accent-soft text-accent font-medium"
                          data-testid={`${testPrefix}-protected-authorize`}
                          onClick={openProtectedAuthModal}
                        >
                          {pCopy.authorizeBtn}
                        </button>
                      </div>
                    )}
                  </div>
                )}
              </fieldset>
            )}
          </div>
        )}

      </fieldset>
      {selected && selectedIsProtected && (
        <ProtectedTaskAuthModal
          open={authModalOpen}
          asset={selected}
          selectedJudgments={selectedJudgmentOptions}
          targetProvider={effectiveTarget.target_provider}
          targetModel={effectiveTarget.target_model}
          deviceKeyAvailable={hasDeviceKeySlot}
          hasRecovery={hasRecoverySlot}
          recoverySlotIndex={effectiveRecoverySlotIndex}
          initialRecoveryCode={usesPassword ? undefined : catalogCredential.trim() || undefined}
          initialPassword={usesPassword ? catalogCredential || undefined : undefined}
          verifying={authVerifying}
          errorCode={authError?.code}
          errorMessage={authError?.message}
          onConfirm={handleConfirmProtectedAuth}
          onCancel={() => { setAuthModalOpen(false); setAuthError(null); }}
        />
      )}
      {children(choice, !!mode, selected, selectedIsProtected ? [] : selectedJudgmentOptions.flatMap(row => row.focus ? [row.focus] : []))}
    </>
  );
}
