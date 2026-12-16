import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  animateModeTransitionFallback,
  bindJudgmentDrawers,
  bytesToBase64,
  captureModeAnchorRect,
  createBrowserWorkerReadSource,
  createReadSession,
  createWorkKeychainSidecarReadSource,
  expansionReadView,
  issueDepth,
  projectProblemNavigation,
  protectedReadMessage,
  questionListStatus,
  renderJudgmentOverview,
  renderPage,
  resolveSectionHeaders,
  setLanguage,
  t as readerT,
  toggleAllJudgmentDrawers,
  type AssetView,
  type BrowserWorkerOpenTarget,
  type CatalogEntryView,
  type JudgmentView,
  type ModeTransitionDirection,
  type ReadSession,
  type ReaderLanguage,
  type ReaderPageId,
  type ReaderSource,
  type UnlockSlotInfo,
  type UnlockedReadMaterial,
  type WholeView,
  type WorkKeychainOpenTarget,
} from "../../kdna-reader-core";
import { getSidecarReadConnection } from "../../api";
import { MAX_KDNA_DROP_BYTES } from "../../openFile";
import {
  decodeBase64ToBytes,
  isTauri,
  readClaimedKdnaBytes,
  saveKdnaOriginal,
} from "../../tauri";
import { Icon } from "../Icon";
import {
  displayPersonalTitle,
  evidenceMismatch,
  personalErrorKey,
  recoverySlotIndex,
} from "../KdnaPersonalCopy";
import { KdnaSpecimenStage } from "./KdnaSpecimenStage";
import { KdnaUnlockModal } from "./KdnaUnlockModal";
import { KdnaReaderWorkBar } from "./KdnaReaderWorkBar";
import { ReaderViewStylePopover, useReaderViewStyle } from "./ReaderViewStyleSettings";
import { sanitizeReaderHtml } from "./sanitizeReaderHtml";
import {
  descriptorFileName,
  sanitizeReaderFileName,
  type ReaderSourceDescriptor,
  type WorkReaderActionHandlers,
} from "./kdnaReaderTypes";

const ASSET_PAGES: Array<{ id: Exclude<ReaderPageId, "overview">; labelKey: string }> = [
  { id: "view", labelKey: "kdnaReader.pageView" },
  { id: "kernel", labelKey: "kdnaReader.pageKernel" },
  { id: "boundary", labelKey: "kdnaReader.pageBoundary" },
  { id: "experience", labelKey: "kdnaReader.pageExperience" },
  { id: "file", labelKey: "kdnaReader.pageFile" },
];

function normalizeReaderLang(raw: string | undefined): ReaderLanguage {
  return raw && raw.toLowerCase().startsWith("en") ? "en" : "zh";
}

export interface KdnaReaderHostProps extends WorkReaderActionHandlers {
  tabId: string;
  active: boolean;
  descriptor: ReaderSourceDescriptor;
  initialEntry?: "asset" | "judgment";
  initialPage?: ReaderPageId;
  initialJudgmentId?: string | null;
  initialScrollY?: number;
  initialIssueQuery?: string;
  onBack?: () => void;
  onTabMetaChange?: (meta: {
    title?: string;
    version?: string;
    assetId?: string;
    sha256?: string;
    protected?: boolean;
    unlocked?: boolean;
  }) => void;
  onReadingStateChange?: (state: {
    activeEntry: "asset" | "judgment";
    activePage: ReaderPageId;
    activeJudgmentId: string | null;
    scrollY: number;
    issueQuery: string;
  }) => void;
  /** Optional dependency injection for unit tests. */
  readSourceOverride?: ReaderSource<unknown>;
  /** Optional export handler override for unit tests. */
  onSaveOriginalOverride?: (payload: {
    selectionIdOrBytesB64: string;
    suggestedFilename: string;
    bytes?: Uint8Array;
  }) => Promise<{ saved: boolean; cancelled: boolean; fileName: string }>;
}

export function KdnaReaderHost({
  tabId,
  active,
  descriptor,
  initialEntry = "asset",
  initialPage = "view",
  initialJudgmentId = null,
  initialScrollY = 0,
  initialIssueQuery = "",
  onTabMetaChange,
  onReadingStateChange,
  onStartTaskWithJudgment,
  onReviseAsset,
  onRerunTask,
  readSourceOverride,
  onSaveOriginalOverride,
}: KdnaReaderHostProps) {
  const { t, i18n } = useTranslation();
  const readerLang = normalizeReaderLang(i18n.resolvedLanguage || i18n.language);

  // Keep kdna-reader-core dictionary synchronously aligned with Work language.
  setLanguage(readerLang);

  // Sync both document theme and Atlas viewStyle (L1-L4 / D1-D4).
  const { theme, activeViewStyle } = useReaderViewStyle();

  const [activeEntry, setActiveEntry] = useState<"asset" | "judgment">(initialEntry);
  const [assetPage, setAssetPage] = useState<Exclude<ReaderPageId, "overview">>(
    initialPage === "overview" ? "view" : initialPage,
  );
  const [issueQuery, setIssueQuery] = useState(initialIssueQuery);
  const [activeJudgmentId, setActiveJudgmentId] = useState<string | null>(initialJudgmentId);

  const [phase, setPhase] = useState<
    "idle" | "loading" | "vault-locked" | "external-locked" | "ready" | "error"
  >(descriptor.kind === "library-protected" ? "vault-locked" : "loading");
  const [errorText, setErrorText] = useState("");
  const [asset, setAsset] = useState<AssetView | null>(null);
  const [whole, setWhole] = useState<WholeView | null>(null);
  const [currentJudgment, setCurrentJudgment] = useState<JudgmentView | null>(null);
  const [judgmentLoading, setJudgmentLoading] = useState(false);
  const [cacheVersion, setCacheVersion] = useState(0);

  // External password-protected `.kdna` lock payload (purely in-memory).
  const [lockedExternal, setLockedExternal] = useState<{
    bytes: Uint8Array;
    slots?: UnlockSlotInfo[];
    modalOpen: boolean;
  } | null>(null);

  // Personal encrypted vault unlock UI state (Keychain device key / recovery code).
  const vaultEntry = descriptor.kind === "library-protected" ? descriptor.entry : null;
  const vaultSlots = vaultEntry?.protection?.slots;
  const vaultRecoveryIdx = recoverySlotIndex(vaultSlots, vaultEntry?.protection?.recovery_slot_index);
  const [vaultShowCode, setVaultShowCode] = useState(!vaultEntry?.protection?.key_ref);
  const [vaultCode, setVaultCode] = useState("");
  const [vaultSlot, setVaultSlot] = useState<number | null>(null);
  const [vaultBusy, setVaultBusy] = useState(false);
  const [vaultError, setVaultError] = useState("");

  // Export original status feedback.
  const [exportStatus, setExportStatus] = useState<{ tone: "info" | "error"; text: string } | null>(
    null,
  );

  const sessionRef = useRef<ReadSession<unknown> | null>(null);
  const sourceRef = useRef<ReaderSource<unknown> | null>(null);
  const scrollHostRef = useRef<HTMLDivElement | null>(null);
  const contentScrollRef = useRef<HTMLDivElement | null>(null);
  const workspaceRef = useRef<HTMLDivElement | null>(null);
  const htmlStageRef = useRef<HTMLDivElement | null>(null);
  const railButtonsRef = useRef<Array<HTMLButtonElement | null>>([]);
  const subtabButtonsRef = useRef<Array<HTMLButtonElement | null>>([]);
  const pendingTransitionRef = useRef<{
    direction: ModeTransitionDirection;
    prevRect: DOMRect | null;
  } | null>(null);
  const savedScrollRef = useRef(initialScrollY);
  const aliveRef = useRef(true);
  const metaCallbackRef = useRef(onTabMetaChange);
  metaCallbackRef.current = onTabMetaChange;
  const stateCallbackRef = useRef(onReadingStateChange);
  stateCallbackRef.current = onReadingStateChange;

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
      setVaultCode("");
    };
  }, []);

  // Report reading state up to parent tab container.
  useEffect(() => {
    stateCallbackRef.current?.({
      activeEntry,
      activePage: activeEntry === "judgment" ? "overview" : assetPage,
      activeJudgmentId,
      scrollY: savedScrollRef.current,
      issueQuery,
    });
  }, [activeEntry, assetPage, activeJudgmentId, issueQuery]);

  // Restore scroll position when this tab becomes active.
  useEffect(() => {
    if (active && scrollHostRef.current) {
      scrollHostRef.current.scrollTop = savedScrollRef.current;
    }
  }, [active]);

  // Execute captured FLIP/WAAPI capsule glide immediately after React commits mode/page changes.
  useLayoutEffect(() => {
    const pending = pendingTransitionRef.current;
    if (!pending) return;
    pendingTransitionRef.current = null;
    animateModeTransitionFallback(workspaceRef.current, pending.direction, pending.prevRect);
  }, [activeEntry, assetPage]);

  const transitionToEntry = useCallback(
    (nextEntry: "asset" | "judgment", nextAssetPage?: Exclude<ReaderPageId, "overview">) => {
      const targetPage = nextAssetPage ?? assetPage;
      const modeChanged = nextEntry !== activeEntry;
      const introChanged =
        !modeChanged &&
        nextEntry === "asset" &&
        (assetPage === "view") !== (targetPage === "view");
      if (modeChanged || introChanged) {
        const direction: ModeTransitionDirection = modeChanged
          ? nextEntry === "judgment"
            ? "to-issues"
            : "to-asset"
          : targetPage === "view"
            ? "to-view"
            : "to-subpage";
        pendingTransitionRef.current = {
          direction,
          prevRect: captureModeAnchorRect(workspaceRef.current, direction),
        };
      }
      if (nextEntry === "asset" && nextAssetPage) {
        setAssetPage(nextAssetPage);
      }
      setActiveEntry(nextEntry);
    },
    [activeEntry, assetPage],
  );

  const disposeSession = useCallback(async () => {
    const prevSession = sessionRef.current;
    const prevSource = sourceRef.current;
    sessionRef.current = null;
    sourceRef.current = null;
    try {
      await prevSession?.close();
    } catch {
      // Ignore best-effort cleanup errors.
    }
    if (prevSource && prevSource !== readSourceOverride) {
      try {
        await prevSource.dispose();
      } catch {
        // Ignore best-effort cleanup errors.
      }
    }
  }, [readSourceOverride]);

  const buildOpenTarget = useCallback(
    (vaultCred?: { recoveryCode?: string; slotIndex?: number }): BrowserWorkerOpenTarget | WorkKeychainOpenTarget => {
      if (descriptor.kind === "library-protected") {
        return {
          kind: "library-protected",
          assetId: descriptor.entry.asset_id,
          version: descriptor.entry.version,
          name: descriptorFileName(descriptor),
          ...(vaultCred?.recoveryCode ? { recoveryCode: vaultCred.recoveryCode } : {}),
          ...(typeof vaultCred?.slotIndex === "number" ? { slotIndex: vaultCred.slotIndex } : {}),
        };
      }
      if (descriptor.kind === "library-public") {
        return {
          kind: "library-public",
          assetId: descriptor.entry.asset_id,
          version: descriptor.entry.version,
          name: descriptorFileName(descriptor),
        };
      }
      if (descriptor.kind === "selection") {
        return {
          kind: "selection",
          selectionId: descriptor.selectionId,
          name: sanitizeReaderFileName(descriptor.fileName),
        };
      }
      return {
        kind: "bytes",
        name: sanitizeReaderFileName(descriptor.fileName),
        bytes: descriptor.bytes,
      };
    },
    [descriptor],
  );

  const createSourceForDescriptor = useCallback((): ReaderSource<unknown> => {
    if (readSourceOverride) return readSourceOverride;
    const connection = getSidecarReadConnection();
    if (descriptor.kind === "library-protected") {
      return createWorkKeychainSidecarReadSource(connection) as unknown as ReaderSource<unknown>;
    }
    return createBrowserWorkerReadSource({
      ...connection,
      policy: { fileBytes: MAX_KDNA_DROP_BYTES },
      readClaimedBytes: async (selectionId) => {
        const claimed = await readClaimedKdnaBytes(selectionId);
        if (!claimed) throw new Error("reader.native-operation-failed");
        return {
          name: sanitizeReaderFileName(claimed.fileName),
          bytes: decodeBase64ToBytes(claimed.bytesBase64),
        };
      },
    }) as unknown as ReaderSource<unknown>;
  }, [descriptor.kind, readSourceOverride]);

  const loadWholeAndInitialJudgment = useCallback(
    async (session: ReadSession<unknown>, openedAsset: AssetView) => {
      const wholeOutcome = await session.readAsset();
      if (!aliveRef.current || sessionRef.current !== session) return;
      if (wholeOutcome.status === "available") {
        setWhole(wholeOutcome.data);
      }
      const targetId =
        (initialJudgmentId && openedAsset.catalog.some((row) => row.id === initialJudgmentId)
          ? initialJudgmentId
          : openedAsset.catalog[0]?.id) ?? null;
      if (targetId) {
        setActiveJudgmentId(targetId);
        const selected = await session.select(targetId);
        if (!aliveRef.current || sessionRef.current !== session) return;
        if (selected.status === "available") {
          setCurrentJudgment(selected.data);
          setCacheVersion((v) => v + 1);
        }
      }
    },
    [initialJudgmentId],
  );

  const openSession = useCallback(
    async (vaultCred?: { recoveryCode?: string; slotIndex?: number }) => {
      await disposeSession();
      if (!aliveRef.current) return;

      const isVault = descriptor.kind === "library-protected";
      if (isVault) {
        setVaultBusy(true);
        setVaultError("");
      } else {
        setPhase("loading");
        setErrorText("");
      }

      const source = createSourceForDescriptor();
      const session = createReadSession(source);
      sourceRef.current = source;
      sessionRef.current = session;

      const target = buildOpenTarget(vaultCred);
      const outcome = await session.open(target, {
        permission: "explicit-file-selection",
      });
      if (!aliveRef.current || sessionRef.current !== session) return;

      if (outcome.status === "available") {
        const openedAsset = outcome.data.asset;
        setAsset(openedAsset);
        setWhole(null);
        setCurrentJudgment(null);
        setLockedExternal(null);
        setVaultCode("");
        setVaultBusy(false);
        setVaultError("");
        setPhase("ready");
        metaCallbackRef.current?.({
          title:
            descriptor.kind === "library-protected"
              ? displayPersonalTitle(descriptor.entry, t("kdnaPersonal.neutralTitle"))
              : openedAsset.title || openedAsset.id,
          version: openedAsset.version,
          assetId: openedAsset.id,
          sha256: openedAsset.file?.sha256,
          protected: openedAsset.protected === true || isVault,
          unlocked: true,
        });
        await loadWholeAndInitialJudgment(session, openedAsset);
        return;
      }

      if (outcome.status === "locked") {
        const bytes = outcome.bytes ?? outcome.error?.bytes ?? null;
        if (bytes instanceof Uint8Array && bytes.length > 0) {
          setLockedExternal({
            bytes,
            slots: outcome.slots ?? outcome.error?.slots,
            modalOpen: true,
          });
          setPhase("external-locked");
          metaCallbackRef.current?.({ protected: true, unlocked: false });
          return;
        }
      }

      if (isVault) {
        setVaultBusy(false);
        const code = outcome.error?.code || "KDNA_PROTECTION_UNKNOWN";
        setVaultError(t(personalErrorKey(code)));
        if (
          !vaultCred?.recoveryCode &&
          (code === "KDNA_PROTECTION_KEY_MISSING" ||
            code === "KDNA_PROTECTION_DEVICE_KEY_REQUIRED" ||
            code === "KDNA_PROTECTION_KEYCHAIN_FAILED" ||
            code === "KDNA_PROTECTION_CREDENTIAL_REQUIRED")
        ) {
          setVaultShowCode(true);
        }
        setPhase("vault-locked");
        return;
      }

      const errCode = outcome.error?.code || "";
      setErrorText(
        errCode
          ? protectedReadMessage(errCode) || outcome.error?.message || t("kdnaReader.loadFailed")
          : t("kdnaReader.loadFailed"),
      );
      setPhase("error");
    },
    [
      buildOpenTarget,
      createSourceForDescriptor,
      descriptor,
      disposeSession,
      loadWholeAndInitialJudgment,
      t,
    ],
  );

  // Open immediately on mount for public library and local external `.kdna` tabs.
  // Personal encrypted vault tabs stay explicitly locked until user clicks unlock.
  useEffect(() => {
    if (descriptor.kind !== "library-protected") {
      void openSession();
    }
    return () => {
      void disposeSession();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tabId]);

  const handleExternalUnlocked = useCallback(
    async (material: UnlockedReadMaterial) => {
      const session = sessionRef.current;
      if (!session) return;
      setPhase("loading");
      const target = buildOpenTarget();
      const outcome = await session.openUnlocked(target, material, {
        permission: "explicit-file-selection",
      });
      if (!aliveRef.current || sessionRef.current !== session) return;
      if (outcome.status !== "available") {
        setErrorText(outcome.error?.message || t("kdnaReader.loadFailed"));
        setPhase("error");
        return;
      }
      const openedAsset = outcome.data.asset;
      setAsset(openedAsset);
      setLockedExternal(null);
      setPhase("ready");
      metaCallbackRef.current?.({
        title: openedAsset.title || openedAsset.id,
        version: openedAsset.version,
        assetId: openedAsset.id,
        sha256: openedAsset.file?.sha256,
        protected: true,
        unlocked: true,
      });
      await loadWholeAndInitialJudgment(session, openedAsset);
    },
    [buildOpenTarget, loadWholeAndInitialJudgment, t],
  );

  const selectJudgment = useCallback(
    async (judgmentId: string, { switchToJudgment = false } = {}) => {
      const session = sessionRef.current;
      if (!session || !judgmentId) return;
      if (switchToJudgment) transitionToEntry("judgment");
      setActiveJudgmentId(judgmentId);
      if (contentScrollRef.current) {
        contentScrollRef.current.scrollTop = 0;
      }
      const cached = session.cachedJudgments().get(judgmentId);
      if (cached) {
        setCurrentJudgment(cached);
        return;
      }
      setJudgmentLoading(true);
      try {
        const res = await session.select(judgmentId);
        if (!aliveRef.current || sessionRef.current !== session) return;
        if (res.status === "available") {
          setCurrentJudgment(res.data);
          setCacheVersion((v) => v + 1);
        }
      } finally {
        if (aliveRef.current) setJudgmentLoading(false);
      }
    },
    [transitionToEntry],
  );

  const handleExportOriginal = useCallback(async () => {
    const session = sessionRef.current;
    if (!session) return;
    setExportStatus({ tone: "info", text: t("kdnaReader.exportSaving") });
    try {
      const suggestedFilename = sanitizeReaderFileName(
        asset?.file?.name || descriptorFileName(descriptor),
      );

      if (onSaveOriginalOverride) {
        let payload = "";
        let rawBytes: Uint8Array | undefined;
        if (descriptor.kind === "selection") {
          payload = descriptor.selectionId;
        } else {
          const exported = await session.exportOriginal();
          if (exported.status !== "available") {
            setExportStatus({ tone: "error", text: t("kdnaReader.exportFailed") });
            return;
          }
          rawBytes = exported.data.bytes;
          payload = bytesToBase64(exported.data.bytes);
        }
        const res = await onSaveOriginalOverride({
          selectionIdOrBytesB64: payload,
          suggestedFilename,
          bytes: rawBytes,
        });
        if (!aliveRef.current) return;
        if (res.saved) {
          setExportStatus({
            tone: "info",
            text: t("kdnaReader.exportSaved", { name: res.fileName || suggestedFilename }),
          });
        } else if (res.cancelled) {
          setExportStatus({ tone: "info", text: t("kdnaReader.exportCancelled") });
        } else {
          setExportStatus({ tone: "error", text: t("kdnaReader.exportFailed") });
        }
        return;
      }

      if (isTauri()) {
        let payload = "";
        if (descriptor.kind === "selection") {
          payload = descriptor.selectionId;
        } else {
          const exported = await session.exportOriginal();
          if (exported.status !== "available") {
            setExportStatus({ tone: "error", text: t("kdnaReader.exportFailed") });
            return;
          }
          payload = bytesToBase64(exported.data.bytes);
        }
        const res = await saveKdnaOriginal(payload, suggestedFilename);
        if (!aliveRef.current) return;
        if (res?.saved) {
          setExportStatus({
            tone: "info",
            text: t("kdnaReader.exportSaved", { name: res.fileName || suggestedFilename }),
          });
        } else if (res?.cancelled) {
          setExportStatus({ tone: "info", text: t("kdnaReader.exportCancelled") });
        } else {
          setExportStatus({ tone: "error", text: t("kdnaReader.exportFailed") });
        }
        return;
      }

      // Non-Tauri browser fallback: trigger a local Blob download.
      const exported = await session.exportOriginal();
      if (!aliveRef.current) return;
      if (exported.status !== "available") {
        setExportStatus({ tone: "error", text: t("kdnaReader.exportFailed") });
        return;
      }
      const copy = new Uint8Array(exported.data.bytes.byteLength);
      copy.set(exported.data.bytes);
      const blob = new Blob([copy.buffer], { type: "application/vnd.kdna.asset" });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = suggestedFilename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      setExportStatus({
        tone: "info",
        text: t("kdnaReader.exportSaved", { name: suggestedFilename }),
      });
    } catch {
      if (aliveRef.current) {
        setExportStatus({ tone: "error", text: t("kdnaReader.exportFailed") });
      }
    }
  }, [asset?.file?.name, descriptor, onSaveOriginalOverride, t]);

  // Delegated click handler for interactive controls inside rendered Reader HTML:
  // `data-toggle-all-drawers`, `data-expand`, `data-question-link`, `data-page`,
  // `data-example-filter`, `data-save-original`, and outside clicks closing `data-judgment-info`.
  const handleStageClick = useCallback(
    (event: React.MouseEvent<HTMLDivElement>) => {
      const target = event.target as HTMLElement | null;
      if (!target) return;

      if (htmlStageRef.current) {
        for (const info of htmlStageRef.current.querySelectorAll<HTMLDetailsElement>("[data-judgment-info][open]")) {
          if (!info.contains(target)) info.open = false;
        }
      }

      const toggleAllBtn = target.closest<HTMLElement>("[data-toggle-all-drawers]");
      if (toggleAllBtn && htmlStageRef.current) {
        event.preventDefault();
        toggleAllJudgmentDrawers(htmlStageRef.current);
        return;
      }

      const saveBtn = target.closest<HTMLElement>("[data-save-original]");
      if (saveBtn) {
        event.preventDefault();
        void handleExportOriginal();
        return;
      }

      const questionLink = target.closest<HTMLElement>("[data-question-link]");
      if (questionLink) {
        const id = questionLink.dataset.questionLink;
        if (id) {
          event.preventDefault();
          event.stopPropagation();
          void selectJudgment(id, { switchToJudgment: true });
        }
        return;
      }

      const pageLink = target.closest<HTMLElement>("[data-page]");
      if (pageLink) {
        const nextPage = pageLink.dataset.page as ReaderPageId | undefined;
        if (nextPage) {
          event.preventDefault();
          if (nextPage === "overview") {
            transitionToEntry("judgment");
          } else {
            transitionToEntry("asset", nextPage);
          }
        }
        return;
      }

      const filterBtn = target.closest<HTMLElement>("[data-example-filter]");
      if (filterBtn && htmlStageRef.current) {
        const mode = filterBtn.dataset.exampleFilter || "all";
        const root = htmlStageRef.current;
        for (const pill of root.querySelectorAll<HTMLElement>("[data-example-filter]")) {
          const on = pill.dataset.exampleFilter === mode;
          pill.classList.toggle("is-active", on);
          pill.setAttribute("aria-pressed", String(on));
        }
        let visibleCount = 0;
        for (const card of root.querySelectorAll<HTMLElement>("[data-example-kind]")) {
          const show = mode === "all" || card.dataset.exampleKind === mode;
          card.hidden = !show;
          if (show) visibleCount += 1;
        }
        const emptyNote = root.querySelector<HTMLElement>("[data-example-filter-empty]");
        if (emptyNote) emptyNote.hidden = visibleCount > 0;
        return;
      }

      const expandBtn = target.closest<HTMLButtonElement>("[data-expand]");
      if (expandBtn) {
        const expansionId = expandBtn.dataset.expand;
        const session = sessionRef.current;
        if (!expansionId || !session || expandBtn.dataset.expanding === "true") return;
        expandBtn.dataset.expanding = "true";
        expandBtn.disabled = true;
        const originalText = expandBtn.textContent || "";
        void session
          .expand(expansionId)
          .then((res) => {
            if (!aliveRef.current || !expandBtn.isConnected) return;
            if (res.status === "available") {
              const container = htmlStageRef.current?.querySelector<HTMLElement>(
                `[data-expansion-content="${CSS.escape(expansionId)}"]`,
              );
              if (container) {
                container.innerHTML = sanitizeReaderHtml(
                  expansionReadView(
                    res.data.body as unknown as Record<string, unknown>,
                    originalText,
                  ),
                );
                expandBtn.hidden = true;
              }
            } else {
              delete expandBtn.dataset.expanding;
              expandBtn.disabled = false;
            }
          })
          .catch(() => {
            if (expandBtn.isConnected) {
              delete expandBtn.dataset.expanding;
              expandBtn.disabled = false;
            }
          });
      }
    },
    [handleExportOriginal, selectJudgment, transitionToEntry],
  );

  // `kdna.reading-sections/1` section headers + filtered catalog rows.
  const sectionHeaders = useMemo(
    () =>
      (asset ? resolveSectionHeaders(asset, { judgment: currentJudgment, whole }) : null) ??
      new Map(),
    [asset, currentJudgment, whole],
  );

  const catalog = asset?.catalog ?? [];
  const selectedCatalogIndex = useMemo(
    () => Math.max(0, catalog.findIndex((row) => row.id === activeJudgmentId)),
    [catalog, activeJudgmentId],
  );
  const problemNav = useMemo(
    () => projectProblemNavigation(catalog, selectedCatalogIndex, issueQuery),
    [catalog, selectedCatalogIndex, issueQuery],
  );

  const filteredRows: Array<{ entry: CatalogEntryView; originalIndex: number }> = useMemo(() => {
    const query = issueQuery.trim().toLocaleLowerCase();
    const out: Array<{ entry: CatalogEntryView; originalIndex: number }> = [];
    for (let i = 0; i < catalog.length; i += 1) {
      const entry = catalog[i];
      if (!query) {
        out.push({ entry, originalIndex: i });
        continue;
      }
      const sectionTitle = sectionHeaders.get(i)?.title || "";
      const hay = `${entry.question} ${entry.id} ${sectionTitle}`.toLocaleLowerCase();
      if (hay.includes(query)) out.push({ entry, originalIndex: i });
    }
    return out;
  }, [catalog, issueQuery, sectionHeaders]);

  const activeSectionTitle = useMemo(() => {
    if (!activeJudgmentId || !catalog.length) return undefined;
    const idx = catalog.findIndex((row) => row.id === activeJudgmentId);
    if (idx < 0) return undefined;
    let latest: string | undefined;
    for (const [startIdx, header] of sectionHeaders.entries()) {
      if (startIdx <= idx) latest = header.title;
    }
    return latest;
  }, [activeJudgmentId, catalog, sectionHeaders]);

  const handleRailKeyDown = useCallback(
    (event: React.KeyboardEvent<HTMLDivElement>) => {
      if (!filteredRows.length) return;
      const key = event.key;
      if (key !== "ArrowDown" && key !== "ArrowUp" && key !== "Home" && key !== "End") return;
      event.preventDefault();
      const currentIdx = filteredRows.findIndex((item) => item.entry.id === activeJudgmentId);
      let nextIdx = currentIdx < 0 ? 0 : currentIdx;
      if (key === "ArrowDown") nextIdx = Math.min(filteredRows.length - 1, nextIdx + 1);
      else if (key === "ArrowUp") nextIdx = Math.max(0, nextIdx - 1);
      else if (key === "Home") nextIdx = 0;
      else if (key === "End") nextIdx = filteredRows.length - 1;
      const target = filteredRows[nextIdx];
      if (!target) return;
      railButtonsRef.current[nextIdx]?.focus();
      void selectJudgment(target.entry.id);
    },
    [activeJudgmentId, filteredRows, selectJudgment],
  );

  const handleSubtabKeyDown = useCallback(
    (event: React.KeyboardEvent<HTMLDivElement>) => {
      const key = event.key;
      if (key !== "ArrowRight" && key !== "ArrowLeft" && key !== "Home" && key !== "End") return;
      event.preventDefault();
      const currentIdx = ASSET_PAGES.findIndex((p) => p.id === assetPage);
      let nextIdx = currentIdx < 0 ? 0 : currentIdx;
      if (key === "ArrowRight") nextIdx = (nextIdx + 1) % ASSET_PAGES.length;
      else if (key === "ArrowLeft") nextIdx = (nextIdx - 1 + ASSET_PAGES.length) % ASSET_PAGES.length;
      else if (key === "Home") nextIdx = 0;
      else if (key === "End") nextIdx = ASSET_PAGES.length - 1;
      const next = ASSET_PAGES[nextIdx];
      if (!next) return;
      subtabButtonsRef.current[nextIdx]?.focus();
      transitionToEntry("asset", next.id);
    },
    [assetPage, transitionToEntry],
  );

  const renderedAssetPageHtml = useMemo(() => {
    if (!asset || activeEntry !== "asset" || assetPage === "view") return "";
    return renderPage(assetPage, asset, whole);
  }, [asset, activeEntry, assetPage, whole, readerLang]);

  const renderedJudgmentHtml = useMemo(() => {
    if (!asset || !currentJudgment || activeEntry !== "judgment") return "";
    return renderJudgmentOverview(asset, currentJudgment, {
      whole,
      sectionTitle: activeSectionTitle,
    });
  }, [asset, currentJudgment, activeEntry, whole, activeSectionTitle, readerLang]);

  // Bind Judgment drawer toggle-all synchronization whenever judgment HTML updates.
  useEffect(() => {
    if (activeEntry !== "judgment" || !currentJudgment || !htmlStageRef.current) return;
    return bindJudgmentDrawers(htmlStageRef.current);
  }, [activeEntry, currentJudgment, renderedJudgmentHtml]);

  // Bind Kernel page concept/relationship search input (matching Reader app.js:728-749).
  useEffect(() => {
    if (activeEntry !== "asset" || assetPage !== "kernel" || !htmlStageRef.current) return;
    const root = htmlStageRef.current;
    const search = root.querySelector<HTMLInputElement>("[data-concept-search]");
    if (!search) return;
    const clear = root.querySelector<HTMLButtonElement>("[data-clear-concept-search]");
    const status = root.querySelector<HTMLElement>("[data-concept-search-status]");
    const ac = new AbortController();
    let composing = false;
    const draw = () => {
      const entries = [...root.querySelectorAll<HTMLElement>("[data-filter-entry]")];
      const query = search.value.trim().toLowerCase();
      let shown = 0;
      for (const entry of entries) {
        const match = !query || (entry.textContent || "").toLowerCase().includes(query);
        entry.hidden = !match;
        if (match) shown += 1;
      }
      if (clear) clear.hidden = !search.value;
      if (status) status.textContent = `${readerT("显示")} ${shown} / ${entries.length} ${readerT("个条目")}`;
    };
    search.addEventListener("compositionstart", () => { composing = true; }, { signal: ac.signal });
    search.addEventListener("input", (event) => {
      if (!composing && !(event as InputEvent).isComposing) draw();
    }, { signal: ac.signal });
    search.addEventListener("compositionend", () => { composing = false; draw(); }, { signal: ac.signal });
    search.addEventListener("keydown", (event) => {
      if (composing || event.isComposing) return;
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        search.value = "";
        draw();
      }
    }, { signal: ac.signal });
    clear?.addEventListener("click", () => {
      search.value = "";
      draw();
      search.focus();
    }, { signal: ac.signal });
    draw();
    return () => ac.abort();
  }, [activeEntry, assetPage, renderedAssetPageHtml]);

  const cachedJudgmentsMap = useMemo(() => {
    void cacheVersion;
    return sessionRef.current?.cachedJudgments() ?? new Map<string, JudgmentView>();
  }, [cacheVersion]);

  const authorDisplay = useMemo(() => {
    if (!asset) return "";
    if (typeof asset.author === "string" && asset.author.trim()) return asset.author.trim();
    if (asset.creator?.state === "provided" && typeof asset.creator.label === "string" && asset.creator.label.trim()) {
      return asset.creator.label.trim();
    }
    return "";
  }, [asset]);

  const isJudgmentMode = activeEntry === "judgment";
  const showIntro = activeEntry === "asset" && assetPage === "view";

  // Personal encrypted vault explicit unlock gate (Keychain device key / recovery code).
  if (phase === "vault-locked" && vaultEntry) {
    const slotReady = vaultRecoveryIdx !== null || vaultSlot !== null || !vaultSlots?.length;
    const staleEvidence = evidenceMismatch(vaultEntry);
    const title = displayPersonalTitle(vaultEntry, t("kdnaPersonal.neutralTitle"));
    return (
      <div
        className="kdna-real-reader"
        data-testid={active ? "kdna-real-reader" : "kdna-reader-inactive-tab"}
        data-locked="true"
      >
        <section className="kdna-personal-recovery kdna-personal-unlock" data-testid="kdna-personal-unlock">
          <div className="kdna-personal-recovery-heading">
            <span className="kdna-personal-lock" aria-hidden="true">
              <Icon name="shield" size={20} />
            </span>
            <div>
              <h2>{title}</h2>
              <p className="kdna-personal-boundary">{t("kdnaReader.vaultUnlockHint")}</p>
            </div>
          </div>
          {staleEvidence && (
            <p className="kdna-personal-pending" data-testid="kdna-personal-reader-stale">
              <strong>{t("kdnaPersonal.evidenceMismatch")}</strong>{" "}
              <span>{t("kdnaPersonal.evidenceMismatchHint")}</span>
            </p>
          )}
          {vaultEntry.protection?.key_ref && (
            <button
              type="button"
              className="kdna-reader-btn is-primary"
              disabled={vaultBusy}
              onClick={() => void openSession()}
              data-testid="kdna-personal-device-unlock"
            >
              {t("kdnaPersonal.deviceUnlock")}
            </button>
          )}
          {vaultShowCode ? (
            <form
              className="kdna-personal-form"
              onSubmit={(event) => {
                event.preventDefault();
                if (!vaultCode.trim() || !slotReady || vaultBusy) return;
                const chosenSlot = vaultRecoveryIdx ?? vaultSlot;
                void openSession({
                  recoveryCode: vaultCode.trim(),
                  ...(chosenSlot === null ? {} : { slotIndex: chosenSlot }),
                });
              }}
            >
              {vaultRecoveryIdx === null && !!vaultSlots?.length && (
                <label className="kdna-unlock-field">
                  <span>{t("kdnaPersonal.slotLabel")}</span>
                  <select
                    value={vaultSlot ?? ""}
                    onChange={(event) => setVaultSlot(Number(event.target.value))}
                    data-testid="kdna-personal-unlock-slot"
                  >
                    <option value="" disabled>
                      {t("kdnaPersonal.slotHint")}
                    </option>
                    {vaultSlots.map((row) => (
                      <option key={row.index} value={row.index}>
                        #{row.index} · {row.slot} · {row.kdf_profile}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              <label className="kdna-unlock-field">
                <span>{t("kdnaPersonal.codeLabel")}</span>
                <input
                  type="password"
                  autoComplete="off"
                  spellCheck={false}
                  value={vaultCode}
                  onChange={(event) => setVaultCode(event.target.value)}
                  placeholder={t("kdnaPersonal.codePlaceholder")}
                  data-testid="kdna-personal-unlock-code"
                />
              </label>
              <button
                type="submit"
                className="kdna-reader-btn is-primary"
                disabled={vaultBusy || !vaultCode.trim() || !slotReady}
                data-testid="kdna-personal-unlock-submit"
              >
                {vaultBusy ? t("kdnaPersonal.unlocking") : t("kdnaPersonal.unlockButton")}
              </button>
            </form>
          ) : (
            <button
              type="button"
              className="kdna-reader-btn"
              onClick={() => setVaultShowCode(true)}
              data-testid="kdna-personal-use-code"
            >
              {t("kdnaPersonal.recoveryUnlock")}
            </button>
          )}
          {vaultError && (
            <p className="kdna-reader-status-banner is-error" role="alert" data-testid="kdna-personal-read-failure">
              {vaultError}
            </p>
          )}
        </section>
      </div>
    );
  }

  const workBarNode = asset ? (
    <KdnaReaderWorkBar
      asset={asset}
      whole={whole}
      currentJudgment={currentJudgment}
      currentSectionTitle={activeSectionTitle}
      descriptor={descriptor}
      compact
      inJudgmentMode={isJudgmentMode}
      leadingSlot={activeEntry === "asset" && assetPage === "view" ? <ReaderViewStylePopover /> : undefined}
      onStartTaskWithJudgment={onStartTaskWithJudgment}
      onReviseAsset={onReviseAsset}
      onRerunTask={onRerunTask}
    />
  ) : null;

  return (
    <div
      className="kdna-reader-host"
      data-testid={
        !active
          ? "kdna-reader-inactive-tab"
          : descriptor.kind === "library-public" || descriptor.kind === "library-protected"
            ? "kdna-real-reader"
            : "kdna-reader-host"
      }
      data-reader-tab-id={tabId}
      data-reader-entry={activeEntry}
      data-reader-page={isJudgmentMode ? "overview" : assetPage}
      data-reader-intro={showIntro ? "visible" : "hidden"}
    >
      {phase === "loading" && (
        <div className="kdna-reader-status-banner" role="status" data-testid="kdna-reader-loading">
          {t("kdnaReader.loading")}
        </div>
      )}

      {phase === "error" && (
        <div className="kdna-reader-status-banner is-error" role="alert" data-testid="kdna-reader-error">
          <span>{errorText || t("kdnaReader.loadFailed")}</span>
          <button
            type="button"
            className="kdna-reader-btn"
            onClick={() => void openSession()}
            data-testid="kdna-reader-retry"
          >
            {t("kdnaReader.retry")}
          </button>
        </div>
      )}

      {phase === "external-locked" && lockedExternal && (
        <>
          <div className="kdna-reader-empty" data-testid="kdna-reader-locked-banner">
            <Icon name="shield" size={24} />
            <h3>{t("kdnaReader.lockedPromptTitle")}</h3>
            <p>{descriptorFileName(descriptor)}</p>
            <button
              type="button"
              className="kdna-reader-btn is-primary"
              data-testid="kdna-reader-reopen-unlock"
              onClick={() =>
                setLockedExternal((prev) => (prev ? { ...prev, modalOpen: true } : prev))
              }
            >
              {t("kdnaReader.lockedPromptAction")}
            </button>
          </div>
          <KdnaUnlockModal
            open={lockedExternal.modalOpen}
            fileName={descriptorFileName(descriptor)}
            bytes={lockedExternal.bytes}
            slots={lockedExternal.slots}
            onUnlocked={(material) => void handleExternalUnlocked(material)}
            onCancel={() =>
              setLockedExternal((prev) => (prev ? { ...prev, modalOpen: false } : prev))
            }
          />
        </>
      )}

      {phase === "ready" && asset && (
        <div
          ref={scrollHostRef}
          className="kdna-reader-stage-scroll"
          onScroll={(event) => {
            savedScrollRef.current = event.currentTarget.scrollTop;
          }}
        >
          {exportStatus && (
            <div
              className={`kdna-reader-status-banner${exportStatus.tone === "error" ? " is-error" : ""}`}
              role="status"
              data-testid="kdna-reader-export-status"
            >
              <span>{exportStatus.text}</span>
              <button
                type="button"
                className="kdna-reader-btn"
                onClick={() => setExportStatus(null)}
              >
                {t("kdnaReader.close")}
              </button>
            </div>
          )}

          {/* Editorial Asset Intro — visible ONLY on Asset -> View, matching KDNA Reader v0.3.7 */}
          {showIntro && (
            <header className="asset-intro kdna-reader-intro" data-testid="kdna-reader-asset-intro">
              <div className="asset-identity">
                <p className="asset-type">
                  {readerT("判断资产")}
                  {asset.version ? ` · v${asset.version}` : ""}
                </p>
                <h1>{asset.title || asset.id}</h1>
                {asset.summary && <p className="asset-summary">{asset.summary}</p>}
              </div>
              <dl className="asset-file-meta">
                {asset.version && (
                  <div>
                    <dt>{readerT("版本")}</dt>
                    <dd>{asset.version}</dd>
                  </div>
                )}
                <div>
                  <dt>{readerT("判断条目")}</dt>
                  <dd>{catalog.length}</dd>
                </div>
                {authorDisplay && (
                  <div>
                    <dt>{readerT("作者")}</dt>
                    <dd>{authorDisplay}</dd>
                  </div>
                )}
              </dl>
            </header>
          )}

          <div
            ref={workspaceRef}
            className="reader-workspace reading-stage"
            data-reader-section-mode={isJudgmentMode ? "issues" : "asset"}
            data-testid={isJudgmentMode ? "kdna-reader-judgment-layout" : "kdna-reader-asset-layout"}
          >
            <aside className="reader-sidebar" aria-label={readerT("阅读导航")}>
              <div className="reader-sidebar-sticky">
                <div
                  className="reader-mode-switch"
                  role="group"
                  aria-label={t("kdnaReader.tabsAria")}
                  data-testid="kdna-reader-entrybar"
                >
                  <button
                    type="button"
                    id="mode-asset"
                    data-reader-entry="asset"
                    aria-pressed={!isJudgmentMode}
                    data-testid="kdna-reader-entry-asset"
                    onClick={() => transitionToEntry("asset")}
                  >
                    {t("kdnaReader.entryAsset")}
                  </button>
                  <button
                    type="button"
                    id="page-overview"
                    data-reader-entry="issues"
                    aria-pressed={isJudgmentMode}
                    data-testid="kdna-reader-entry-judgment"
                    onClick={() => transitionToEntry("judgment")}
                  >
                    {t("kdnaReader.entryJudgment")}
                  </button>
                </div>

                {!isJudgmentMode && (
                  <>
                    <nav className="reader-asset-nav" aria-label={t("kdnaReader.entryAsset")}>
                      <div
                        role="tablist"
                        aria-label={t("kdnaReader.entryAsset")}
                        aria-orientation="horizontal"
                        onKeyDown={handleSubtabKeyDown}
                      >
                        {ASSET_PAGES.map((pageDef, idx) => {
                          const isCurrent = assetPage === pageDef.id;
                          return (
                            <button
                              key={pageDef.id}
                              ref={(el) => {
                                subtabButtonsRef.current[idx] = el;
                              }}
                              type="button"
                              role="tab"
                              id={`page-${pageDef.id}`}
                              tabIndex={isCurrent ? 0 : -1}
                              aria-selected={isCurrent}
                              className={`reader-asset-link${isCurrent ? " is-active" : ""}`}
                              data-testid={`kdna-reader-subpage-${pageDef.id}`}
                              onClick={() => transitionToEntry("asset", pageDef.id)}
                            >
                              <span className="asset-nav-indicator" aria-hidden="true" />
                              {t(pageDef.labelKey)}
                            </button>
                          );
                        })}
                      </div>
                    </nav>
                    <div className="kdna-reader-bar-controls">{workBarNode}</div>
                  </>
                )}

                {isJudgmentMode && (
                  <section
                    className="stage-column problem-column"
                    data-testid="kdna-reader-problem-rail"
                    onKeyDown={handleRailKeyDown}
                  >
                    <div className="problem-sticky">
                      <header className="problem-heading">
                        <h2 className="stage-title">
                          {readerT("议题数量")}{" "}
                          <span data-problem-count>
                            {Math.min(selectedCatalogIndex + 1, catalog.length)}/{catalog.length}
                          </span>
                        </h2>
                      </header>

                      <div className="problem-search">
                        <Icon name="search" size={14} />
                        <input
                          type="search"
                          value={issueQuery}
                          onChange={(event) => setIssueQuery(event.target.value)}
                          placeholder={t("kdnaReader.searchPlaceholder")}
                          aria-label={t("kdnaReader.searchPlaceholder")}
                          data-testid="kdna-reader-search-input"
                        />
                        {issueQuery && (
                          <button
                            type="button"
                            onClick={() => setIssueQuery("")}
                            aria-label={t("kdnaReader.searchClear")}
                            data-testid="kdna-reader-search-clear"
                          >
                            ×
                          </button>
                        )}
                      </div>

                      <p className="problem-rail-status" role="status" data-testid="kdna-reader-rail-status">
                        {questionListStatus(
                          filteredRows.length,
                          catalog.length,
                          Boolean(issueQuery.trim()),
                        )}
                        {problemNav.progress ? ` · ${problemNav.progress}` : ""}
                      </p>

                      <div className="stage-panel problem-panel problem-panel-list">
                        <div className="problem-track">
                          <div
                            className="problem-list-viewport"
                            role="listbox"
                            aria-label={t("kdnaReader.entryJudgment")}
                          >
                            {filteredRows.length === 0 ? (
                              <p className="reading-note" data-testid="kdna-reader-search-empty">
                                {t("kdnaReader.searchNoResults")}
                              </p>
                            ) : (
                              filteredRows.map(({ entry: row, originalIndex }, visibleIndex) => {
                                const sectionHeader = sectionHeaders.get(originalIndex);
                                const depth = issueDepth(row, catalog);
                                const isCurrent = row.id === activeJudgmentId;
                                return (
                                  <div key={row.id} className="kdna-problem-row-group">
                                    {sectionHeader && (
                                      <div
                                        className="problem-section-header"
                                        data-testid="kdna-reader-section-header"
                                        data-section-num={sectionHeader.num}
                                      >
                                        <span>
                                          {String(sectionHeader.num).padStart(2, "0")} · {sectionHeader.title}
                                        </span>
                                        {sectionHeader.range && (
                                          <span className="problem-section-range">{sectionHeader.range}</span>
                                        )}
                                      </div>
                                    )}
                                    <button
                                      ref={(el) => {
                                        railButtonsRef.current[visibleIndex] = el;
                                      }}
                                      type="button"
                                      role="option"
                                      aria-selected={isCurrent}
                                      aria-pressed={isCurrent}
                                      className={`problem-option${isCurrent ? " is-current" : ""}${depth > 0 ? " is-nested" : ""}`}
                                      data-testid={
                                        active ? "kdna-real-catalog-row" : "kdna-reader-inactive-catalog-row"
                                      }
                                      data-judgment-id={row.id}
                                      onClick={() => void selectJudgment(row.id)}
                                    >
                                      <span className="problem-option-num">
                                        #{String(originalIndex + 1).padStart(2, "0")}
                                      </span>
                                      <strong>{row.question}</strong>
                                    </button>
                                  </div>
                                );
                              })
                            )}
                          </div>
                        </div>
                      </div>
                    </div>
                  </section>
                )}
              </div>
            </aside>

            <div
              ref={contentScrollRef}
              className="reader-content"
              onScroll={(event) => {
                if (isJudgmentMode) {
                  savedScrollRef.current = event.currentTarget.scrollTop;
                }
              }}
            >
              {!isJudgmentMode && assetPage === "view" && (
                <KdnaSpecimenStage
                  asset={asset}
                  whole={whole}
                  cachedJudgments={cachedJudgmentsMap}
                  session={sessionRef.current}
                  theme={theme}
                  viewStyle={activeViewStyle}
                  language={readerLang}
                  onInspectJudgment={(judgmentId) => {
                    void selectJudgment(judgmentId, { switchToJudgment: true });
                  }}
                />
              )}

              {!isJudgmentMode && assetPage !== "view" && (
                <div
                  ref={htmlStageRef}
                  data-testid={`kdna-reader-asset-page-${assetPage}`}
                  onClick={handleStageClick}
                  dangerouslySetInnerHTML={{ __html: sanitizeReaderHtml(renderedAssetPageHtml) }}
                />
              )}

              {isJudgmentMode && (
                <div className="kdna-judgment-content-wrap">
                  <div className="kdna-judgment-work-strip">{workBarNode}</div>
                  <div
                    ref={htmlStageRef}
                    data-testid="kdna-reader-judgment-stage"
                    onClick={handleStageClick}
                  >
                    {judgmentLoading && !currentJudgment ? (
                      <div className="kdna-reader-status-banner" role="status">
                        {t("kdnaReader.loading")}
                      </div>
                    ) : currentJudgment ? (
                      <>
                        {currentJudgment.exceptions?.unlinked && (
                          <div
                            className="kdna-reader-status-banner"
                            data-testid="kdna-reader-exception-unlinked-banner"
                          >
                            <span className="kdna-reader-pill is-accent">
                              {t("kdnaReader.exceptionUnlinkedBadge")}
                            </span>
                          </div>
                        )}
                        <div
                          dangerouslySetInnerHTML={{
                            __html: sanitizeReaderHtml(renderedJudgmentHtml),
                          }}
                        />
                      </>
                    ) : (
                      <div className="kdna-reader-empty">
                        <p>{t("kdnaReader.searchNoResults")}</p>
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
