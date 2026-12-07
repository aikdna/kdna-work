import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type DragEvent } from "react";
import { useTranslation } from "react-i18next";
import type { SessionInfo } from "../types";
import { releaseKdnaSelection } from "../tauri";
import { PageBack, PageTitle } from "./PageShell";
import { Icon } from "./Icon";
import { LineIllustration } from "./LineIllustration";
import type { KdnaNavigationView } from "./KdnaNavigationModel";
import { KdnaStudio } from "./KdnaStudio";
import { KdnaJourney } from "./KdnaJourney";
import { KdnaReaderView } from "./KdnaLibraryViews";
import type { JourneyPreviewController } from "./KdnaJourneyPreview";
import { getJourneyUi } from "../locales/kdnaJourneyUi";
import { KdnaRealLibrarySection } from "./KdnaRealLibrary";
import {
  KDNA_CLOSE_RECENT_EVENT,
  KdnaReaderTabs,
  descriptorFileName,
  descriptorInitialTitle,
  descriptorTabKey,
  isSoulFileName,
  isWhitepaperFileName,
  publishKdnaReaderState,
  readRecentShelf,
  recordRecentShelf,
  removeRecentShelf,
  selectBundledSample,
  type ExternalReaderOpenInput,
  type ReaderRevisionContext,
  type ReaderSourceDescriptor,
  type ReaderTabItem,
  type RecentShelfItem,
  type StartTaskJudgmentOptions,
} from "./KdnaEmbeddedReader";
import { readSoulRawBytes } from "../api/soulMemoryNotes";
import {
  getAssistantSessions,
  getSessions,
  libraryAssets,
  libraryEncyclopediaRawBytes,
  libraryNativeRead,
  libraryPersonalAssets,
  type LibraryAssetEntry,
} from "../api";
import {
  addStudioMaterial,
  createStudioFromSessions,
  createStudioSession,
  deleteStudioSession,
  getStudioSession,
  ingestStudioFeedbackMaterials,
  ingestStudioGitMaterials,
  iterateStudioMasterVault,
  listStudioMasterVaults,
  listStudioSessions,
  uploadStudioMaterialFiles,
} from "../api/creationStudio";
import type { AssetTaskRerunPayload } from "../api/kdnaFeedback";
import {
  CREATION_DOMAIN_PRESETS,
  epistemicModeForPath,
  findMatchingLibraryAssets,
  isProtectedLibraryAsset,
  parseLinesList,
  parsePublicHttpsUrls,
} from "./KdnaStudioModel";
import type {
  CreationStartingPath,
  CreationStudioSeed,
  MaterialOwnership,
  PersonalSaveReceipt,
  StudioDocument,
  StudioDraftSession,
  StudioDraftSummary,
  StudioMasterVaultSummary,
} from "./KdnaStudioTypes";
import { KdnaPersonalSavePanel } from "./KdnaPersonalSavePanel";
import { nextPersonalVersion, protectedEntry } from "./KdnaPersonalCopy";
import "./KdnaStudio.css";
import "./KdnaPageIntro.css";
import "./KdnaPersonal.css";

export type { CreationStudioSeed } from "./KdnaStudioTypes";

export type KdnaWorkspaceRequest = {
  key: number;
  path?: string;
  documentId?: string;
  view?: KdnaNavigationView;
};

export type KdnaReaderJumpRequest = {
  key: number;
  assetId: string;
  version?: string;
  judgmentId?: string | null;
  title?: string;
};

type View =
  | "manage"
  | "journey"
  | "journey-preview"
  | "create"
  | "create-input"
  | "studio"
  | "notes"
  | "real-detail"
  | "personal-save";

type PersonalDraft = {
  document: StudioDocument;
  existing?: PersonalSaveReceipt;
  existingEntry?: LibraryAssetEntry;
  returnView: View;
};

type FragmentedNote = {
  id: string;
  text: string;
  createdAt: string;
};

type EntryMaterialTab = "paste" | "local_paths" | "git" | "obsidian" | "feishu" | "web";

const NOTES_STORAGE_KEY = "kdna-work:fragmented-notes";

function readFragmentedNotes(): FragmentedNote[] {
  try {
    const raw = localStorage.getItem(NOTES_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (item): item is FragmentedNote =>
        Boolean(item && typeof item.id === "string" && typeof item.text === "string"),
    );
  } catch {
    return [];
  }
}

function writeFragmentedNotes(notes: FragmentedNote[]) {
  try {
    localStorage.setItem(NOTES_STORAGE_KEY, JSON.stringify(notes));
  } catch {
    // Ignore storage quota / private mode failures.
  }
}

const cloneDocument = (doc: StudioDocument): StudioDocument => ({
  ...doc,
  domains: doc.domains ? [...doc.domains] : undefined,
  issues: doc.issues.map((issue) => ({ ...issue })),
  changes: [...doc.changes],
  realSave: doc.realSave ? { ...doc.realSave } : undefined,
  personalSave: doc.personalSave ? { ...doc.personalSave } : undefined,
});

export interface KdnaWorkspaceProps {
  onViewChange?: (view: string) => void;
  onReaderTabCountChange?: (count: number) => void;
  active: boolean;
  assetRequest?: KdnaWorkspaceRequest;
  externalOpenRequest?: { key: number; files: ExternalReaderOpenInput[] };
  onExternalOpenHandled?: (key: number) => void;
  readerJumpRequest?: KdnaReaderJumpRequest;
  onReaderJumpHandled?: (key: number) => void;
  openLibraryKey?: number;
  onAssetOpened?: (asset: { path: string; name: string }) => void;
  ownerId?: string;
  journey?: JourneyPreviewController;
  onStartTask?: (asset: { path: string; name: string }, options?: StartTaskJudgmentOptions) => void;
  onRerunTask?: (payload: AssetTaskRerunPayload) => void;
  /** Pre-seeded Creation Studio launch payload from Notes, Library, or Feedback sheet. */
  initialSeed?: CreationStudioSeed | null;
  onSeedConsumed?: () => void;
  /** Routes Soul KDNA card click up to SoulKdnaScreen hosted by KdnaPanel/App. */
  onOpenSoul?: () => void;
  /** Called when the user clicks ← Back in the Reader topbar. */
  onBackFromReader?: () => void;
  /** Called when closing the last open Reader tab automatically returns to Library. */
  onAllReaderTabsClosed?: () => void;
}

export function KdnaWorkspace({
  active,
  assetRequest,
  externalOpenRequest,
  onExternalOpenHandled,
  readerJumpRequest,
  onReaderJumpHandled,
  openLibraryKey = 0,
  onAssetOpened,
  onViewChange,
  onReaderTabCountChange,
  ownerId = "",
  journey,
  onStartTask,
  onRerunTask,
  initialSeed = null,
  onSeedConsumed,
  onOpenSoul,
  onBackFromReader,
  onAllReaderTabsClosed,
}: KdnaWorkspaceProps) {
  const { t, i18n } = useTranslation();
  const journeyUi = getJourneyUi(i18n.language);
  const [view, setView] = useState<View>("manage");
  const [previewVersion, setPreviewVersion] = useState<string | null>(null);
  const previewDocuments = journey?.ready ? journey.state.documents : [];
  const latestPreview = previewDocuments[0];
  const selectedPreview = previewVersion === null
    ? latestPreview
    : previewDocuments.find((document) => document.version === previewVersion);

  // Persisted Creation Studio drafts (backed by /v1/kdna/studio/sessions)
  const [draftSummaries, setDraftSummaries] = useState<StudioDraftSummary[]>([]);
  const [draftsLoading, setDraftsLoading] = useState(false);
  const [draftsOffline, setDraftsOffline] = useState(false);
  const [activeStudioSession, setActiveStudioSession] = useState<StudioDraftSession | null>(null);

  // Two-step creation flow state (zero ghost draft until user confirms Start in Step 2)
  const [selectedChannels, setSelectedChannels] = useState<Array<"interview" | "ideas" | "materials" | "revise">>([
    "interview",
  ]);
  const [selectedNoteIds, setSelectedNoteIds] = useState<string[]>([]);
  const [pendingVoiceDelete, setPendingVoiceDelete] = useState<{
    draftId: string;
    title: string;
    voiceCount: number;
  } | null>(null);
  const [voiceDeleteBusy, setVoiceDeleteBusy] = useState(false);

  // Entry setup state (retained across active flips)
  const [entryTitle, setEntryTitle] = useState("");
  const [entryDomain, setEntryDomain] = useState("");
  const [entryOpeningText, setEntryOpeningText] = useState("");
  const [entryOwnership, setEntryOwnership] = useState<MaterialOwnership>("works");
  const [entryFiles, setEntryFiles] = useState<File[]>([]);
  const [entryMaterialTab, setEntryMaterialTab] = useState<EntryMaterialTab>("paste");
  const [entryMaterialExtra, setEntryMaterialExtra] = useState("");
  const [entryIncludeFeedback, setEntryIncludeFeedback] = useState(false);
  const [entryResearchUrls, setEntryResearchUrls] = useState("");
  const [entryResearchQueries, setEntryResearchQueries] = useState("");
  const [entryDragOver, setEntryDragOver] = useState(false);
  const [entryBusy, setEntryBusy] = useState(false);
  const [entryError, setEntryError] = useState("");

  // Work records picker state (`work_records` path)
  const [workSessions, setWorkSessions] = useState<SessionInfo[]>([]);
  const [workSessionsLoading, setWorkSessionsLoading] = useState(false);
  const [selectedWorkSessionIds, setSelectedWorkSessionIds] = useState<string[]>([]);

  // Revise / Derive library picker & persistent Master Vault state (`revise_or_derive` path)
  const [editableLibraryAssets, setEditableLibraryAssets] = useState<LibraryAssetEntry[]>([]);
  const [masterVaults, setMasterVaults] = useState<StudioMasterVaultSummary[]>([]);
  const [reviseMode, setReviseMode] = useState<"revise" | "derive">("revise");
  const [reviseSearch, setReviseSearch] = useState("");
  const [revisePassphrase, setRevisePassphrase] = useState("");

  // Library / Personal Vault / Fallback Notes / Embedded Reader state
  const [libraryRefreshKey, setLibraryRefreshKey] = useState(0);
  const [personalStateKey, setPersonalStateKey] = useState(0);
  const [personalDraft, setPersonalDraft] = useState<PersonalDraft | null>(null);
  const [personalLinkError, setPersonalLinkError] = useState("");
  const [readerJumpUnavailable, setReaderJumpUnavailable] = useState(false);
  const [notes, setNotes] = useState<FragmentedNote[]>(() => readFragmentedNotes());
  const [noteInput, setNoteInput] = useState("");

  const entryFileInputRef = useRef<HTMLInputElement | null>(null);
  const exploreButton = useRef<HTMLButtonElement>(null);
  const previewButton = useRef<HTMLButtonElement>(null);
  const serial = useRef(0);
  const consumedSeedRef = useRef<CreationStudioSeed | null>(null);

  const [readerTabs, setReaderTabs] = useState<ReaderTabItem[]>([]);
  const readerTabsRef = useRef<ReaderTabItem[]>(readerTabs);
  readerTabsRef.current = readerTabs;
  const [activeReaderTabId, setActiveReaderTabId] = useState<string | null>(null);
  const [recentShelf, setRecentShelf] = useState<RecentShelfItem[]>(() => readRecentShelf());
  const readerTabSerial = useRef(0);

  // Keep imperative callback props in refs so reader open callbacks stay identity-stable
  // across parent re-renders and never re-trigger consumed navigation effects.
  const onAssetOpenedRef = useRef(onAssetOpened);
  onAssetOpenedRef.current = onAssetOpened;
  const onExternalOpenHandledRef = useRef(onExternalOpenHandled);
  onExternalOpenHandledRef.current = onExternalOpenHandled;
  const onReaderJumpHandledRef = useRef(onReaderJumpHandled);
  onReaderJumpHandledRef.current = onReaderJumpHandled;
  const onAllReaderTabsClosedRef = useRef(onAllReaderTabsClosed);
  onAllReaderTabsClosedRef.current = onAllReaderTabsClosed;

  const handledAssetRequestKeyRef = useRef(0);
  const handledOpenLibraryKeyRef = useRef(0);
  const handledExternalOpenKeyRef = useRef(0);
  const handledReaderJumpKeyRef = useRef(0);

  const refreshDraftSummaries = useCallback(async () => {
    setDraftsLoading(true);
    const res = await listStudioSessions();
    setDraftsLoading(false);
    if (!res.ok) {
      setDraftsOffline(res.code === "KDNA_WORK_BACKEND_UNAVAILABLE");
      return;
    }
    setDraftsOffline(false);
    setDraftSummaries(res.sessions);
  }, []);

  const loadLibraryCatalogForPicker = useCallback(async () => {
    try {
      const [pubRes, protRes, vaultsRes] = await Promise.all([
        libraryAssets().catch(() => ({ ok: false, assets: [] as LibraryAssetEntry[] })),
        libraryPersonalAssets().catch(() => ({ ok: false, assets: [] as LibraryAssetEntry[] })),
        listStudioMasterVaults().catch(() => ({ ok: false, vaults: [] as StudioMasterVaultSummary[] })),
      ]);
      setEditableLibraryAssets([...(pubRes.assets || []), ...(protRes.assets || [])]);
      setMasterVaults(vaultsRes.vaults || []);
    } catch {
      setEditableLibraryAssets([]);
      setMasterVaults([]);
    }
  }, []);

  const loadWorkSessionsForPicker = useCallback(async () => {
    setWorkSessionsLoading(true);
    try {
      const [regular, assistant] = await Promise.all([
        getSessions().catch(() => [] as SessionInfo[]),
        getAssistantSessions().catch(() => [] as SessionInfo[]),
      ]);
      const byId = new Map<string, SessionInfo>();
      for (const s of [...regular, ...assistant]) {
        if (s?.session_id && !byId.has(s.session_id)) byId.set(s.session_id, s);
      }
      const list = [...byId.values()].sort((a, b) =>
        (b.updated_at || "").localeCompare(a.updated_at || ""),
      );
      setWorkSessions(list);
    } finally {
      setWorkSessionsLoading(false);
    }
  }, []);

  // Load persistent drafts whenever Creation Studio home becomes active
  useEffect(() => {
    if (active && view === "create") {
      void refreshDraftSummaries();
    }
  }, [active, view, refreshDraftSummaries]);

  // Load Work sessions or Library assets when their channels are active on Step 2
  const ideasChannelActive = selectedChannels.includes("ideas");
  const materialsChannelActive = selectedChannels.includes("materials");
  const reviseChannelActive = selectedChannels.includes("revise");

  useEffect(() => {
    if (!active || view !== "create-input") return;
    if (ideasChannelActive) {
      setNotes(readFragmentedNotes());
      void loadWorkSessionsForPicker();
    }
    if (reviseChannelActive) {
      void loadLibraryCatalogForPicker();
    }
  }, [active, view, ideasChannelActive, reviseChannelActive, loadWorkSessionsForPicker, loadLibraryCatalogForPicker]);

  useEffect(() => {
    onReaderTabCountChange?.(readerTabs.length);
  }, [readerTabs.length, onReaderTabCountChange]);

  useEffect(() => {
    return () => {
      for (const tab of readerTabsRef.current) {
        if (tab.descriptor.kind === "selection") {
          void Promise.resolve(releaseKdnaSelection(tab.descriptor.selectionId)).catch(() => {});
        }
      }
    };
  }, []);

  useEffect(() => {
    const onLibChanged = () => {
      setLibraryRefreshKey((k) => k + 1);
      setPersonalStateKey((k) => k + 1);
    };
    window.addEventListener("coworker:library-changed", onLibChanged);
    return () => window.removeEventListener("coworker:library-changed", onLibChanged);
  }, []);

  useLayoutEffect(() => {
    const reported =
      view === "personal-save"
        ? "manage"
        : view === "create-input"
          ? "create"
          : view === "real-detail"
            ? "reader"
            : view;
    onViewChange?.(reported);
  }, [view, onViewChange]);

  useEffect(() => {
    if ((view === "journey" && (!active || !journey?.ready)) || (view === "journey-preview" && !selectedPreview)) {
      setView("manage");
    }
  }, [active, view, journey?.ready, selectedPreview]);

  const tabRecentPath = useCallback((tab: ReaderTabItem): string => {
    if (tab.descriptor.kind === "library-public" || tab.descriptor.kind === "library-protected") {
      return tab.descriptor.entry.file || `${tab.descriptor.entry.asset_id}@${tab.descriptor.entry.version}`;
    }
    return tab.fileName;
  }, []);

  const openDescriptorsInReader = useCallback(
    (
      descriptors: ReaderSourceDescriptor[],
      options?: { initialEntry?: "asset" | "judgment"; initialJudgmentId?: string | null },
    ) => {
      if (!descriptors.length) return;
      const neutralTitle = t("kdnaPersonal.neutralTitle");
      const next = [...readerTabsRef.current];
      let targetActiveId: string | null = null;
      const shelfEntries: Array<Omit<RecentShelfItem, "openedAt">> = [];
      for (const descriptor of descriptors) {
        const key = descriptorTabKey(descriptor);
        const existingIdx = next.findIndex((item) => item.tabKey === key);
        if (existingIdx >= 0) {
          const existing = next[existingIdx];
          if (options?.initialEntry || options?.initialJudgmentId) {
            next[existingIdx] = {
              ...existing,
              activeEntry: options.initialEntry ?? existing.activeEntry,
              activeJudgmentId:
                options.initialJudgmentId !== undefined
                  ? options.initialJudgmentId
                  : existing.activeJudgmentId,
            };
          }
          targetActiveId = existing.tabId;
          onAssetOpenedRef.current?.({
            path: tabRecentPath(existing),
            name: existing.title || existing.fileName,
          });
          continue;
        }
        const tabId = `reader-tab-${++readerTabSerial.current}`;
        const title = descriptorInitialTitle(descriptor, neutralTitle);
        const fileName = descriptorFileName(descriptor);
        const isVault = descriptor.kind === "library-protected";
        const isLib = descriptor.kind === "library-public" || isVault;
        const isSoul = !isLib && isSoulFileName(fileName);
        const tab: ReaderTabItem = {
          tabId,
          tabKey: key,
          title,
          fileName,
          version: isLib ? descriptor.entry.version : descriptor.version,
          assetId: isLib ? descriptor.entry.asset_id : undefined,
          sha256: isLib
            ? descriptor.entry.asset_sha256 || descriptor.entry.sha256
            : descriptor.sha256,
          protected: isVault || isSoul,
          descriptor,
          activeEntry: options?.initialEntry ?? (options?.initialJudgmentId ? "judgment" : "asset"),
          activePage: "view",
          activeJudgmentId: options?.initialJudgmentId ?? null,
          scrollY: 0,
          issueQuery: "",
          unlocked: !isVault,
          openedAt: Date.now(),
        };
        next.push(tab);
        targetActiveId = tabId;
        shelfEntries.push({
          key,
          kind: isVault ? "library-protected" : isLib ? "library-public" : "local",
          title,
          fileName,
          assetId: tab.assetId,
          version: tab.version,
          sha256: tab.sha256,
          protected: tab.protected,
        });
        if (onAssetOpenedRef.current) {
          const recPath = isLib
            ? descriptor.entry.file || `${descriptor.entry.asset_id}@${descriptor.entry.version}`
            : fileName;
          onAssetOpenedRef.current({ path: recPath, name: title || fileName });
        }
      }
      readerTabsRef.current = next;
      setReaderTabs(next);
      if (targetActiveId) setActiveReaderTabId(targetActiveId);
      if (shelfEntries.length) {
        let latestShelf: RecentShelfItem[] | null = null;
        for (const shelfEntry of shelfEntries) {
          latestShelf = recordRecentShelf(shelfEntry);
        }
        if (latestShelf) setRecentShelf(latestShelf);
      }
      setView("real-detail");
    },
    [tabRecentPath, t],
  );

  const openLibraryEntryInReader = useCallback(
    (
      assetEntry: LibraryAssetEntry,
      options?: { initialEntry?: "asset" | "judgment"; initialJudgmentId?: string | null },
    ) => {
      const descriptor: ReaderSourceDescriptor = protectedEntry(assetEntry)
        ? { kind: "library-protected", entry: assetEntry }
        : { kind: "library-public", entry: assetEntry };
      openDescriptorsInReader([descriptor], options);
    },
    [openDescriptorsInReader],
  );

  useEffect(() => {
    const activeTab =
      readerTabs.find((tab) => tab.tabId === activeReaderTabId) ??
      readerTabs[readerTabs.length - 1] ??
      null;
    publishKdnaReaderState({
      activePath: view === "real-detail" && activeTab ? tabRecentPath(activeTab) : null,
      activeTitle: view === "real-detail" && activeTab ? activeTab.title : null,
      openPaths: readerTabs.map(tabRecentPath),
    });
  }, [activeReaderTabId, readerTabs, tabRecentPath, view]);

  useEffect(() => {
    const onCloseRecent = (event: Event) => {
      const targetPath = (event as CustomEvent<{ path?: string }>).detail?.path;
      if (!targetPath) return;
      const matchingTabs = readerTabsRef.current.filter(
        (tab) =>
          tabRecentPath(tab) === targetPath ||
          tab.fileName === targetPath ||
          `${tab.assetId}@${tab.version}` === targetPath,
      );
      if (matchingTabs.length > 0) {
        for (const tab of matchingTabs) {
          if (tab.descriptor.kind === "selection") {
            void Promise.resolve(releaseKdnaSelection(tab.descriptor.selectionId)).catch(() => {});
          }
          setRecentShelf(removeRecentShelf(tab.tabKey));
        }
        const closingIds = new Set(matchingTabs.map((tab) => tab.tabId));
        const remaining = readerTabsRef.current.filter((tab) => !closingIds.has(tab.tabId));
        readerTabsRef.current = remaining;
        setReaderTabs(remaining);
        if (activeReaderTabId && closingIds.has(activeReaderTabId)) {
          setActiveReaderTabId(remaining[remaining.length - 1]?.tabId ?? null);
        }
        if (remaining.length === 0 && view === "real-detail") {
          setView("manage");
          onAllReaderTabsClosedRef.current?.();
        }
      } else {
        const shelfItem = readRecentShelf().find(
          (item) => item.fileName === targetPath || `${item.assetId}@${item.version}` === targetPath,
        );
        if (shelfItem) setRecentShelf(removeRecentShelf(shelfItem.key));
      }
    };
    window.addEventListener(KDNA_CLOSE_RECENT_EVENT, onCloseRecent);
    return () => window.removeEventListener(KDNA_CLOSE_RECENT_EVENT, onCloseRecent);
  }, [activeReaderTabId, tabRecentPath, view]);

  const openPathInReader = useCallback(
    async (rawPath: string) => {
      const target = rawPath.trim();
      if (!target) {
        setView("real-detail");
        return;
      }
      const existingTab = readerTabsRef.current.find(
        (tab) =>
          tabRecentPath(tab) === target ||
          tab.fileName === target ||
          `${tab.assetId}@${tab.version}` === target ||
          (tab.descriptor.kind === "library-public" && tab.descriptor.entry.file === target) ||
          (tab.descriptor.kind === "library-protected" && tab.descriptor.entry.file === target),
      );
      if (existingTab) {
        setActiveReaderTabId(existingTab.tabId);
        setView("real-detail");
        return;
      }
      if (isSoulFileName(target)) {
        try {
          const res = await readSoulRawBytes();
          if (res.ok && res.bytes) {
            openDescriptorsInReader([
              {
                kind: "bytes",
                fileName: res.filename || "soul.kdna",
                bytes: res.bytes,
                title: t("kdnaLibrary.real.soulAssetTitle"),
                version: res.version,
                sha256: res.sha256,
              },
            ]);
            return;
          }
        } catch {
          // Fall through to library lookup below.
        }
      }
      if (isWhitepaperFileName(target)) {
        const isEn = /(?:^|[-._])en(?:\.kdna|$)/i.test(target) && !target.toLowerCase().includes("zh");
        const slug = isEn ? "kdna-whitepaper-en" : "kdna-whitepaper";
        const displayTitle = isEn ? t("kdnaReader.whitepaperTitleEn") : t("kdnaReader.whitepaperTitleZh");
        try {
          const bundled = await selectBundledSample(slug);
          if (bundled?.openInput) {
            openDescriptorsInReader([
              { ...bundled.openInput, title: bundled.openInput.title || displayTitle, builtIn: true },
            ]);
            return;
          }
        } catch {
          // Fall through to raw bytes endpoint.
        }
        try {
          const raw = await libraryEncyclopediaRawBytes(isEn ? "en" : "zh-CN");
          if (raw.ok) {
            openDescriptorsInReader([
              {
                kind: "bytes",
                fileName: raw.fileName,
                bytes: raw.bytes,
                title: displayTitle,
                builtIn: true,
                sha256: raw.sha256,
              },
            ]);
            return;
          }
        } catch {
          // Fall through to library lookup below.
        }
      }
      try {
        const [pubRes, protRes] = await Promise.all([
          libraryAssets().catch(() => ({ ok: false, assets: [] as LibraryAssetEntry[] })),
          libraryPersonalAssets().catch(() => ({ ok: false, assets: [] as LibraryAssetEntry[] })),
        ]);
        const all = [...(pubRes.assets || []), ...(protRes.assets || [])];
        const base = target.split(/[\\/]/).pop() || target;
        const matched = all.find(
          (a) =>
            a.file === target ||
            `${a.asset_id}@${a.version}` === target ||
            a.asset_id === target ||
            (a.file && a.file.split(/[\\/]/).pop() === base),
        );
        if (matched) {
          openLibraryEntryInReader(matched);
          return;
        }
      } catch {
        // Fall through to Reader Tabs where user can pick/open local files.
      }
      setView("real-detail");
    },
    [openDescriptorsInReader, openLibraryEntryInReader, tabRecentPath, t],
  );

  useEffect(() => {
    if (!assetRequest?.key || assetRequest.key === handledAssetRequestKeyRef.current) return;
    handledAssetRequestKeyRef.current = assetRequest.key;
    if (assetRequest.path) {
      void openPathInReader(assetRequest.path);
      return;
    }
    if (assetRequest.view === "reader") {
      setView("real-detail");
    } else if (assetRequest.view === "create") {
      setView("create");
    } else if (assetRequest.view === "notes") {
      setView("notes");
    } else {
      setView("manage");
    }
  }, [assetRequest, openPathInReader]);

  useEffect(() => {
    if (openLibraryKey && openLibraryKey !== handledOpenLibraryKeyRef.current) {
      handledOpenLibraryKeyRef.current = openLibraryKey;
      setView("manage");
    }
  }, [openLibraryKey]);

  useEffect(() => {
    if (
      !externalOpenRequest?.key ||
      !externalOpenRequest.files.length ||
      externalOpenRequest.key === handledExternalOpenKeyRef.current
    ) {
      return;
    }
    handledExternalOpenKeyRef.current = externalOpenRequest.key;
    openDescriptorsInReader(externalOpenRequest.files);
    onExternalOpenHandledRef.current?.(externalOpenRequest.key);
  }, [externalOpenRequest, openDescriptorsInReader]);

  useEffect(() => {
    if (!readerJumpRequest?.key || readerJumpRequest.key === handledReaderJumpKeyRef.current) return;
    setReaderJumpUnavailable(false);
    let cancelled = false;
    void (async () => {
      try {
        const [pubRes, protRes] = await Promise.all([
          libraryAssets().catch(() => ({ ok: false, assets: [] as LibraryAssetEntry[] })),
          libraryPersonalAssets().catch(() => ({ ok: false, assets: [] as LibraryAssetEntry[] })),
        ]);
        if (cancelled) return;
        handledReaderJumpKeyRef.current = readerJumpRequest.key;
        const all = [...(pubRes.assets || []), ...(protRes.assets || [])];
        const matched =
          all.find(
            (a) =>
              a.asset_id === readerJumpRequest.assetId &&
              (!readerJumpRequest.version || a.version === readerJumpRequest.version),
          );
        if (matched) {
          openLibraryEntryInReader(matched, {
            initialEntry: readerJumpRequest.judgmentId ? "judgment" : "asset",
            initialJudgmentId: readerJumpRequest.judgmentId ?? null,
          });
        } else {
          setReaderJumpUnavailable(true);
          setView("manage");
        }
      } finally {
        if (!cancelled) onReaderJumpHandledRef.current?.(readerJumpRequest.key);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [readerJumpRequest, openLibraryEntryInReader]);

  // Launch a pre-seeded Creation Studio session (from Notes, Library, or Feedback Sheet)
  const launchSeed = useCallback(
    async (seed: CreationStudioSeed) => {
      setEntryError("");
      setEntryBusy(true);
      try {
        if (seed.startingPath === "work_records" && seed.sessionIds && seed.sessionIds.length > 0) {
          const res = await createStudioFromSessions({
            session_ids: seed.sessionIds,
            domain: seed.domainName,
          });
          if (res.ok && res.session) {
            setActiveStudioSession(res.session);
            setView("studio");
            void refreshDraftSummaries();
            return;
          }
        }

        const shouldLaunchDirect = Boolean(
          seed.sourceAssetId ||
            (seed.noteItems && seed.noteItems.length > 0) ||
            (seed.sessionIds && seed.sessionIds.length > 0) ||
            seed.openingText,
        );

        if (shouldLaunchDirect) {
          const res = await createStudioSession({
            starting_path: seed.startingPath,
            epistemic_mode: seed.epistemicMode ?? epistemicModeForPath(seed.startingPath),
            domain: seed.domainName,
            language: i18n.resolvedLanguage || i18n.language || "zh",
            opening_text: seed.openingText,
            source_asset_id: seed.sourceAssetId,
            source_asset_version: seed.sourceAssetVersion,
            source_asset_title: seed.sourceAssetTitle,
            revision_mode: seed.revisionMode || "revise",
            note_items: seed.noteItems,
            session_ids: seed.sessionIds,
          });
          if (res.ok && res.session) {
            setActiveStudioSession(res.session);
            setView("studio");
            void refreshDraftSummaries();
            return;
          }
          setEntryError(res.error || t("kdnaStudio.createFailed"));
        }

        // Fall back to pre-populated Step 2 channel view
        if (seed.domainName) setEntryDomain(seed.domainName);
        if (seed.openingText) setEntryOpeningText(seed.openingText);
        if (seed.revisionMode) setReviseMode(seed.revisionMode);
        if (seed.startingPath === "revise_or_derive") {
          setSelectedChannels(["revise"]);
        } else if (seed.startingPath === "work_records") {
          setSelectedChannels(["ideas"]);
        } else if (seed.startingPath === "materials" || seed.startingPath === "research") {
          setSelectedChannels(["materials"]);
          setEntryOwnership(seed.startingPath === "research" ? "research" : "works");
        } else if (seed.startingPath === "data_interview") {
          setSelectedChannels(["interview", "materials"]);
        } else {
          setSelectedChannels(["interview"]);
        }
        setView("create-input");
      } finally {
        setEntryBusy(false);
      }
    },
    [i18n.language, i18n.resolvedLanguage, refreshDraftSummaries, t],
  );

  // Consume initialSeed prop from KdnaPanel / Notes / Library
  useEffect(() => {
    if (!initialSeed || initialSeed === consumedSeedRef.current) return;
    consumedSeedRef.current = initialSeed;
    onSeedConsumed?.();
    void launchSeed(initialSeed);
  }, [initialSeed, onSeedConsumed, launchSeed]);

  // Listen to FeedbackToJudgmentSheet's "Continue in Creation Studio" custom event
  useEffect(() => {
    const handler = (event: Event) => {
      const detail = (event as CustomEvent<CreationStudioSeed>).detail;
      if (detail?.startingPath) void launchSeed(detail);
    };
    window.addEventListener("coworker:open-creation-studio", handler);
    return () => window.removeEventListener("coworker:open-creation-studio", handler);
  }, [launchSeed]);

  const toggleChannel = (channel: "interview" | "ideas" | "materials" | "revise") => {
    setEntryError("");
    if (channel === "revise") {
      setSelectedChannels(["revise"]);
      return;
    }
    setSelectedChannels((prev) => {
      const base = prev.filter((c) => c !== "revise");
      const exists = base.includes(channel);
      const next = exists ? base.filter((c) => c !== channel) : [...base, channel];
      return next.length > 0 ? next : [channel];
    });
  };

  const advanceToStep2 = () => {
    setEntryError("");
    setView("create-input");
  };

  const resumeDraft = async (draftId: string) => {
    setEntryError("");
    const res = await getStudioSession(draftId);
    if (res.ok && res.session) {
      setActiveStudioSession(res.session);
      setView("studio");
    } else {
      setEntryError(res.error || t("kdnaStudio.draftOffline"));
    }
  };

  const executeDeleteDraft = async (draftId: string) => {
    const res = await deleteStudioSession(draftId);
    if (res.ok) {
      setDraftSummaries((prev) => prev.filter((item) => item.draft_id !== draftId));
      if (activeStudioSession?.draft_id === draftId) {
        setActiveStudioSession(null);
      }
    }
  };

  const removeDraft = async (draftId: string) => {
    const summary = draftSummaries.find((item) => item.draft_id === draftId);
    const activeVoiceCount =
      activeStudioSession?.draft_id === draftId
        ? activeStudioSession.messages.filter(
            (m) => m.role === "user" && (m.kind === "voice" || Boolean(m.raw_text) || Boolean(m.audio_id)),
          ).length
        : 0;
    const voiceCount = Math.max(summary?.voice_message_count || 0, activeVoiceCount);
    if (summary?.has_voice_messages || voiceCount > 0) {
      setPendingVoiceDelete({
        draftId,
        title: summary?.title || activeStudioSession?.title || t("kdnaStudio.untitled"),
        voiceCount: Math.max(1, voiceCount),
      });
      return;
    }
    await executeDeleteDraft(draftId);
  };

  const confirmDeleteDraftSavingVoice = async (saveVoiceToNotes: boolean) => {
    if (!pendingVoiceDelete || voiceDeleteBusy) return;
    setVoiceDeleteBusy(true);
    try {
      if (saveVoiceToNotes) {
        const res = await getStudioSession(pendingVoiceDelete.draftId);
        const voiceMessages = (res.session?.messages || []).filter(
          (m) => m.role === "user" && (m.kind === "voice" || Boolean(m.raw_text) || Boolean(m.audio_id)),
        );
        const extractedLines = voiceMessages
          .map((m) => (m.raw_text || m.text || "").trim())
          .filter(Boolean);
        if (extractedLines.length > 0) {
          const existing = readFragmentedNotes();
          const created: FragmentedNote = {
            id: `note-voice-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
            text: `[${pendingVoiceDelete.title}]\n${extractedLines.join("\n")}`,
            createdAt: new Date().toISOString(),
          };
          const next = [created, ...existing];
          setNotes(next);
          writeFragmentedNotes(next);
        }
      }
      await executeDeleteDraft(pendingVoiceDelete.draftId);
      setPendingVoiceDelete(null);
    } finally {
      setVoiceDeleteBusy(false);
    }
  };

  const startCombinedSession = async (opts: { directInterview?: boolean } = {}) => {
    if (entryBusy) return;
    setEntryError("");

    const useInterview = opts.directInterview || selectedChannels.includes("interview");
    const useIdeas = !opts.directInterview && selectedChannels.includes("ideas");
    const useMaterials = !opts.directInterview && selectedChannels.includes("materials");
    const isResearch = useMaterials && entryOwnership === "research";

    if (isResearch && entryResearchUrls.trim()) {
      const { invalid } = parsePublicHttpsUrls(entryResearchUrls);
      if (invalid.length > 0) {
        setEntryError(t("kdnaStudio.researchUrlsInvalid", { urls: invalid.join(", ") }));
        return;
      }
    }

    // Pure Work sessions path (when only Work sessions are picked)
    const pickedNotes = useIdeas
      ? notes
          .filter((n) => selectedNoteIds.includes(n.id))
          .map((n) => ({ id: n.id, text: n.text, originalText: n.text, domainName: entryDomain.trim() || undefined }))
      : [];
    const pickedSessionIds = useIdeas ? selectedWorkSessionIds : [];

    setEntryBusy(true);
    try {
      let currentSession: StudioDraftSession | null = null;

      if (
        useIdeas &&
        !useInterview &&
        !useMaterials &&
        pickedSessionIds.length > 0 &&
        pickedNotes.length === 0 &&
        !entryOpeningText.trim()
      ) {
        const res = await createStudioFromSessions({
          session_ids: pickedSessionIds,
          title: entryTitle.trim() || undefined,
          domain: entryDomain.trim() || undefined,
        });
        if (!res.ok || !res.session) {
          setEntryError(res.error || t("kdnaStudio.createFailed"));
          return;
        }
        currentSession = res.session;
      } else {
        const resolvedPath: CreationStartingPath = isResearch
          ? "research"
          : useMaterials && useInterview
            ? "data_interview"
            : useMaterials
              ? "materials"
              : useIdeas && pickedSessionIds.length > 0 && !useInterview
                ? "work_records"
                : useIdeas && pickedNotes.length > 0 && !useInterview
                  ? "materials"
                  : "interview";
        const resolvedMode = epistemicModeForPath(resolvedPath, useMaterials ? entryOwnership : "works");
        const opening = entryOpeningText.trim();

        const created = await createStudioSession({
          starting_path: resolvedPath,
          epistemic_mode: resolvedMode,
          title: entryTitle.trim() || undefined,
          domain: entryDomain.trim() || undefined,
          language: i18n.resolvedLanguage || i18n.language || "zh",
          opening_text: opening || undefined,
          ...(pickedNotes.length ? { note_items: pickedNotes } : {}),
          ...(pickedSessionIds.length ? { session_ids: pickedSessionIds } : {}),
        });
        if (!created.ok || !created.session) {
          setEntryError(created.error || t("kdnaStudio.createFailed"));
          return;
        }
        currentSession = created.session;

        // Upload queued local files if materials channel is active
        if (useMaterials && entryFiles.length > 0) {
          const uploaded = await uploadStudioMaterialFiles(
            currentSession.draft_id,
            entryFiles,
            entryOwnership,
          );
          if (uploaded.ok && uploaded.session) currentSession = uploaded.session;
        }

        // Ingest optional pasted text / local folder / Git repo / Obsidian / Feishu / URL
        const extra = entryMaterialExtra.trim();
        if (useMaterials && extra) {
          if (entryMaterialTab === "git") {
            const gitRes = await ingestStudioGitMaterials(currentSession.draft_id, { repo_path: extra });
            if (gitRes.ok && gitRes.session) currentSession = gitRes.session;
          } else {
            const lines = parseLinesList(extra);
            const added = await addStudioMaterial(currentSession.draft_id, {
              origin: entryMaterialTab,
              ownership: entryMaterialTab === "web" ? "research" : entryOwnership,
              ...(entryMaterialTab === "paste" ? { text: extra, content: extra } : {}),
              ...(entryMaterialTab === "local_paths" ? { local_paths: lines } : {}),
              ...(entryMaterialTab === "obsidian"
                ? {
                    obsidian: {
                      vault: lines[0] || extra,
                      ...(lines.length > 1 ? { paths: lines.slice(1) } : {}),
                    },
                  }
                : {}),
              ...(entryMaterialTab === "feishu" ? { feishu: { doc: extra } } : {}),
              ...(entryMaterialTab === "web" ? { urls: parsePublicHttpsUrls(extra).valid } : {}),
            });
            if (added.ok && added.session) currentSession = added.session;
          }
        }

        // Optional Rank 1 historical feedback import
        if (useMaterials && entryIncludeFeedback) {
          const fbRes = await ingestStudioFeedbackMaterials(currentSession.draft_id);
          if (fbRes.ok && fbRes.session) currentSession = fbRes.session;
        }

        // Pre-populate research plan draft URLs & queries locally for the K05 Authorization Gate
        if (isResearch) {
          const validUrls = parsePublicHttpsUrls(entryResearchUrls).valid;
          const queries = parseLinesList(entryResearchQueries);
          if (validUrls.length || queries.length || opening) {
            currentSession = {
              ...currentSession,
              research_plan: {
                approved: false,
                scope_summary: opening || currentSession.summary || currentSession.title,
                urls: validUrls,
                queries,
              },
            };
          }
        }
      }

      setActiveStudioSession(currentSession);
      setEntryFiles([]);
      setEntryMaterialExtra("");
      setEntryOpeningText("");
      setEntryTitle("");
      setSelectedNoteIds([]);
      setSelectedWorkSessionIds([]);
      setView("studio");
      void refreshDraftSummaries();
    } finally {
      setEntryBusy(false);
    }
  };

  const startReviseOrDeriveSession = async (asset: LibraryAssetEntry, explicitMode?: "revise" | "derive") => {
    if (entryBusy) return;
    setEntryBusy(true);
    setEntryError("");
    const chosenMode = explicitMode ?? reviseMode;
    try {
      const res = await createStudioSession({
        starting_path: "revise_or_derive",
        epistemic_mode: "works",
        title: chosenMode === "revise" ? asset.title : undefined,
        domain: asset.domain || entryDomain.trim() || undefined,
        language: i18n.resolvedLanguage || i18n.language || "zh",
        source_asset_id: asset.asset_id,
        source_asset_version: asset.version,
        source_asset_title: asset.title,
        revision_mode: chosenMode,
        ...(revisePassphrase.trim() ? { source_passphrase: revisePassphrase.trim() } : {}),
      });
      if (!res.ok || !res.session) {
        setEntryError(res.error || t("kdnaStudio.createFailed"));
        return;
      }
      setActiveStudioSession(res.session);
      setRevisePassphrase("");
      setView("studio");
      void refreshDraftSummaries();
    } finally {
      setEntryBusy(false);
    }
  };

  const updateReaderTab = (tabId: string, patch: Partial<ReaderTabItem>) => {
    const prev = readerTabsRef.current;
    const idx = prev.findIndex((item) => item.tabId === tabId);
    if (idx < 0) return;
    const cur = prev[idx];
    const changed = (Object.keys(patch) as Array<keyof ReaderTabItem>).some((key) => cur[key] !== patch[key]);
    if (!changed) return;
    const updated = { ...cur, ...patch };
    const next = [...prev];
    next[idx] = updated;
    readerTabsRef.current = next;
    setReaderTabs(next);
    if (patch.title || patch.version || patch.assetId || patch.sha256) {
      setRecentShelf(
        recordRecentShelf({
          key: updated.tabKey,
          kind:
            updated.descriptor.kind === "library-protected"
              ? "library-protected"
              : updated.descriptor.kind === "library-public"
                ? "library-public"
                : "local",
          title: updated.title,
          fileName: updated.fileName,
          assetId: updated.assetId,
          version: updated.version,
          sha256: updated.sha256,
          protected: updated.protected,
        }),
      );
      if (patch.title && onAssetOpenedRef.current) {
        onAssetOpenedRef.current({
          path: tabRecentPath(updated),
          name: updated.title || updated.fileName,
        });
      }
    }
  };

  const closeReaderTab = (tabId: string) => {
    const prev = readerTabsRef.current;
    const idx = prev.findIndex((item) => item.tabId === tabId);
    if (idx < 0) return;
    const next = prev.filter((item) => item.tabId !== tabId);
    readerTabsRef.current = next;
    setReaderTabs(next);
    if (activeReaderTabId === tabId) {
      const neighbor = next[Math.min(idx, next.length - 1)] ?? null;
      setActiveReaderTabId(neighbor?.tabId ?? null);
    }
    if (next.length === 0 && view === "real-detail") {
      setView("manage");
      onAllReaderTabsClosedRef.current?.();
    }
  };

  const openShelfItemInReader = (item: RecentShelfItem) => {
    if ((item.kind === "library-public" || item.kind === "library-protected") && item.assetId && item.version) {
      void Promise.all([
        libraryAssets().catch(() => ({ ok: false, assets: [] as LibraryAssetEntry[] })),
        libraryPersonalAssets().catch(() => ({ ok: false, assets: [] as LibraryAssetEntry[] })),
      ])
        .then(([pubRes, protRes]) => {
          const matched = [...(pubRes.assets || []), ...(protRes.assets || [])].find(
            (e) => e.asset_id === item.assetId && e.version === item.version,
          );
          if (matched) openLibraryEntryInReader(matched);
        })
        .catch(() => {});
    }
  };

  const buildStudioDocFromReader = (ctx: ReaderRevisionContext): StudioDocument => {
    const judgments = ctx.whole?.judgments?.length
      ? ctx.whole.judgments
      : ctx.currentJudgment
        ? [ctx.currentJudgment]
        : [];
    const issues = judgments.length
      ? judgments.map((j) => ({
          id: j.id,
          question: j.question || j.id,
          judgment: j.statement || "",
          why: j.reasons?.map((r) => r.statement).filter(Boolean).join("\n") || "",
          conditions: j.boundaries?.statements?.join("\n") || "",
          source: ctx.asset.title || ctx.asset.id,
        }))
      : ctx.asset.catalog.map((row) => ({
          id: row.id,
          question: row.question || row.id,
          judgment: "",
          why: "",
          conditions: "",
          source: ctx.asset.title || ctx.asset.id,
        }));
    const nextVersion = nextPersonalVersion(ctx.libraryEntry?.version || ctx.asset.version || "1.0.0");
    return {
      id: `reader-rev-${++serial.current}`,
      assetId: ctx.libraryEntry?.asset_id || ctx.asset.id,
      title: ctx.asset.title || ctx.libraryEntry?.title || t("kdnaStudio.untitled"),
      summary: ctx.asset.summary || ctx.libraryEntry?.summary || "",
      domain: ctx.libraryEntry?.domain || t("kdnaSpace.domains.unclassified"),
      relation: "mine",
      stage: "draft",
      version: nextVersion,
      updated: t("kdnaStudio.savedWindow"),
      author: t("kdnaStudio.currentCreation"),
      source: `${t("kdnaStudio.derivedFrom")} ${ctx.asset.title || ctx.asset.id} · ${ctx.asset.version || ""}`,
      issues,
      changes: [t("kdnaStudio.reviseChange")],
    };
  };

  const openPersonalSave = (
    document: StudioDocument,
    existing?: PersonalSaveReceipt,
    existingEntry?: LibraryAssetEntry,
  ) => {
    setPersonalLinkError("");
    setPersonalDraft({
      document: cloneDocument(document),
      existing: existing || document.personalSave,
      existingEntry,
      returnView: view,
    });
    setView("personal-save");
  };

  const closePersonalSave = () => {
    const target = personalDraft;
    setPersonalDraft(null);
    setView(target?.returnView || "manage");
  };

  const personalSaved = (receipt: PersonalSaveReceipt) => {
    setPersonalLinkError("");
    if (personalDraft?.returnView === "journey" || personalDraft?.returnView === "journey-preview") {
      const { id, version } = personalDraft.document;
      const linked = journey?.update((previous) => ({
        ...previous,
        documents: previous.documents.map((document) => document.id === id && document.version === version
          ? { ...document, personalSave: receipt }
          : document),
      }), { preserveOnFailure: true });
      if (!linked) setPersonalLinkError(journeyUi.linkSaveFailed);
    }
    setPersonalStateKey((key) => key + 1);
    setLibraryRefreshKey((key) => key + 1);
  };

  const showPreview = (document: StudioDocument) => {
    setPreviewVersion(document.version);
    setView("journey-preview");
  };

  const editPreview = () => {
    journey?.update((previous) => ({ ...previous, status: "progress", step: 0 }));
    setView("journey");
  };

  const closePreview = () => {
    setView("manage");
    requestAnimationFrame(() => (previewButton.current || exploreButton.current)?.focus());
  };

  const reviseFromReader = (ctx: ReaderRevisionContext) => {
    if (ctx.libraryEntry && protectedEntry(ctx.libraryEntry)) {
      const entry = ctx.libraryEntry;
      const doc = buildStudioDocFromReader(ctx);
      openPersonalSave(doc, { asset_id: entry.asset_id, version: entry.version, label: entry.label }, entry);
      return;
    }
    void launchSeed({
      startingPath: "revise_or_derive",
      sourceAssetId: ctx.libraryEntry?.asset_id || ctx.asset.id,
      sourceAssetVersion: ctx.libraryEntry?.version || ctx.asset.version,
      sourceAssetTitle: ctx.asset.title || ctx.libraryEntry?.title,
      domainName: ctx.libraryEntry?.domain,
      revisionMode: "revise",
    });
  };

  const protectLibraryAsset = useCallback(
    async (assetEntry: LibraryAssetEntry) => {
      let issues: StudioDocument["issues"] = [];
      try {
        const res = await libraryNativeRead({
          asset_id: assetEntry.asset_id,
          version: assetEntry.version,
          mode: "catalog",
        });
        if (res?.ok && Array.isArray(res.catalog)) {
          issues = res.catalog.map((row) => ({
            id: row.judgment_id,
            question: row.focus || row.judgment_id,
            judgment: "",
            why: "",
            conditions: "",
            source: assetEntry.title || assetEntry.asset_id,
          }));
        }
      } catch {
        // Proceed with metadata-only draft if catalog read is unavailable.
      }
      const doc: StudioDocument = {
        id: `protect-${++serial.current}`,
        assetId: assetEntry.asset_id,
        title: assetEntry.title || assetEntry.asset_id,
        summary: assetEntry.summary || "",
        domain: assetEntry.domain || t("kdnaSpace.domains.unclassified"),
        relation: "mine",
        stage: "draft",
        version: assetEntry.version || "1.0.0",
        updated: t("kdnaStudio.savedWindow"),
        author: t("kdnaStudio.currentCreation"),
        source: `${assetEntry.title || assetEntry.asset_id} · ${assetEntry.version}`,
        issues,
        changes: [t("kdnaStudio.reviseChange")],
      };
      openPersonalSave(doc);
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [t],
  );

  const openPersonalReader = (assetEntry: LibraryAssetEntry) => {
    setPersonalDraft(null);
    openLibraryEntryInReader(assetEntry);
  };

  const back = () => {
    if (view === "studio") {
      void refreshDraftSummaries();
      setView("create");
    } else if (view === "create-input") {
      setView("create");
    } else if (view === "personal-save") {
      setView(personalDraft?.returnView || "manage");
    } else {
      setView("manage");
    }
  };

  const saveNote = () => {
    const trimmed = noteInput.trim();
    if (!trimmed) return;
    const next: FragmentedNote[] = [
      {
        id: `note-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        text: trimmed,
        createdAt: new Date().toISOString(),
      },
      ...notes,
    ];
    setNotes(next);
    writeFragmentedNotes(next);
    setNoteInput("");
  };

  const deleteNote = (id: string) => {
    const next = notes.filter((n) => n.id !== id);
    setNotes(next);
    writeFragmentedNotes(next);
  };

  const distillNoteToStudio = (note: FragmentedNote) => {
    void launchSeed({
      startingPath: "materials",
      noteItems: [{ id: note.id, text: note.text, originalText: note.text }],
    });
  };

  const libraryMatches = useMemo(
    () =>
      findMatchingLibraryAssets(editableLibraryAssets, {
        domainName: entryDomain,
        query: reviseSearch,
      }),
    [editableLibraryAssets, entryDomain, reviseSearch],
  );

  const handleEntryDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setEntryDragOver(false);
    const droppedFiles = Array.from(event.dataTransfer.files);
    if (droppedFiles.length) setEntryFiles((previous) => [...previous, ...droppedFiles]);
  };

  return (
    <div className="kdna-space kdna-studio-space" data-testid="kdna-space">
      <div className="kdna-workspace-content" hidden={view === "journey"}>
        {personalLinkError && (
          <p role="status" className="kdna-personal-error" data-testid="kdna-personal-link-error">
            {personalLinkError}
          </p>
        )}
        {active && view === "personal-save" && (
          <PageBack label={t("kdnaPersonal.cancel")} onClick={closePersonalSave} testId="kdna-personal-back" />
        )}
        {active && view !== "manage" && view !== "real-detail" && view !== "personal-save" &&
          view !== "journey" && view !== "journey-preview" && (
          <>
            <PageBack
              label={t(
                view === "create-input" || view === "studio"
                  ? "kdnaStudio.backCreateHome"
                  : "kdnaStudio.backLibrary",
              )}
              onClick={back}
              testId={view === "create-input" || view === "studio" ? "kdna-back-creation-home" : undefined}
            />
            <PageTitle>
              {view === "notes"
                ? t("kdnaSpace.notesTitle")
                : view === "studio"
                  ? activeStudioSession?.title || t("kdnaStudio.untitled")
                  : view === "create-input"
                    ? entryTitle.trim() || t("kdnaStudio.step2Heading")
                    : t("kdnaSpace.pillarStudio")}
            </PageTitle>
          </>
        )}

        {/* Pillar 1: Unified Judgment Asset Library (Default KDNA View) */}
        <section hidden={view !== "manage"} data-testid="kdna-manager" className="kdna-studio-library">
          {readerJumpUnavailable && (
            <p role="status" className="kdna-personal-error" data-testid="kdna-reader-jump-unavailable">
              {t("workJudgment.sourceUnavailable")}
            </p>
          )}
          <KdnaRealLibrarySection
            active={active && view === "manage"}
            ownerId={ownerId}
            refreshKey={libraryRefreshKey + personalStateKey}
            onOpen={openLibraryEntryInReader}
            onOpenExternal={(descriptor) => openDescriptorsInReader([descriptor])}
            onCreate={() => setView("create")}
            previewEntry={journey?.ready && (
              journey.storageError === "read" ? (
                <p className="kdna-journey-entry" role="status" data-testid="kdna-journey-unreadable">{journeyUi.readError}</p>
              ) : (
                <div className="kdna-journey-entry">
                  <div>
                    <strong>{latestPreview?.title || journeyUi.previewTitle}</strong>
                    <p>{journey.storageError === "save" ? journeyUi.saveError : latestPreview ? journeyUi.previewBadge : journeyUi.journeyHint}</p>
                  </div>
                  <div className="kdna-journey-entry-actions">
                    {latestPreview && (
                      <button type="button" className="btn" ref={previewButton} data-testid="kdna-personal-preview"
                        onClick={() => showPreview(latestPreview)}>
                        {journeyUi.viewPreview}
                      </button>
                    )}
                    {journey.state.status !== "complete" && (
                      <button type="button" className="btn" ref={exploreButton} data-testid="kdna-journey-resume"
                        onClick={(event) => { event.currentTarget.focus({ preventScroll: true }); setView("journey"); }}>
                        {journey.state.status === "new" ? journeyUi.startJourney : journeyUi.continueJourney}
                      </button>
                    )}
                  </div>
                </div>
              )
            )}
            onOpenSoul={onOpenSoul}
            onCreateSoul={() => {
              if (onOpenSoul) onOpenSoul();
              else setView("create");
            }}
            onProtectAsset={(entry) => void protectLibraryAsset(entry)}
            onRerunTask={onRerunTask}
            onLibraryMutated={() => {
              setLibraryRefreshKey((key) => key + 1);
              setPersonalStateKey((key) => key + 1);
            }}
          />
        </section>

        {/* Pillar 2: Creation Studio Home — 6 Clean Starting Paths + Persistent Drafts */}
        {view === "create" && (
          <section
            className={`kdna-studio-home is-entry kdna-page-home${draftSummaries.length ? " has-drafts" : ""}`}
            data-testid="kdna-creation"
          >
            {draftsOffline && (
              <p className="kdna-studio-offline-banner" role="status" data-testid="kdna-drafts-offline">
                {t("kdnaStudio.draftOffline")}
              </p>
            )}

            {draftSummaries.length > 0 && (
              <div className="kdna-studio-resume" data-testid="kdna-draft-list">
                <div>
                  <h2>{t("kdnaStudio.continue")}</h2>
                  <span>
                    {t("kdnaStudio.savedLocally")} · {t("kdnaStudio.draftCount", { count: draftSummaries.length })}
                  </span>
                </div>
                {draftSummaries.map((draft) => (
                  <div className="kdna-studio-resume-row" key={draft.draft_id} data-testid={`kdna-draft-row-${draft.draft_id}`}>
                    <button
                      type="button"
                      className="kdna-studio-resume-open"
                      onClick={() => void resumeDraft(draft.draft_id)}
                      data-testid="kdna-resume"
                    >
                      <span className="kdna-studio-resume-icon">
                        <Icon name="pencil" size={17} />
                      </span>
                      <span>
                        <strong>{draft.title || t("kdnaStudio.untitled")}</strong>
                        <small>
                          {t(`kdnaStudio.starts.${draft.starting_path}.title`)} ·{" "}
                          {t("kdnaStudio.adoptedCount", { count: draft.adopted_count })} /{" "}
                          {draft.judgment_count} {t("kdnaStudio.topics")}
                          {draft.material_count > 0 && (
                            <> · {t("kdnaStudio.materialCountLabel", { count: draft.material_count })}</>
                          )}
                        </small>
                      </span>
                      <Icon name="chevronRight" size={17} />
                    </button>
                    <button
                      type="button"
                      className="kdna-studio-resume-delete"
                      aria-label={t("kdnaStudio.deleteDraft")}
                      onClick={() => void removeDraft(draft.draft_id)}
                      data-testid={`kdna-delete-draft-${draft.draft_id}`}
                    >
                      <Icon name="trash" size={14} />
                    </button>
                  </div>
                ))}
              </div>
            )}

            {draftsLoading && draftSummaries.length === 0 && (
              <p className="kdna-studio-drafts-loading" role="status">
                {t("kdnaStudio.draftLoading")}
              </p>
            )}

            <div className="kdna-page-intro kdna-page-intro--center">
              {!draftSummaries.length && (
                <LineIllustration
                  name="judgment-co-create"
                  className="kdna-page-intro-illustration"
                />
              )}
              <h2 className="kdna-page-intro-title">{t("kdnaStudio.homeTitle")}</h2>

              {/* Step 1: Lightweight "New Judgment File" card (ZERO ghost draft until Step 2 Start) */}
              <form
                className="kdna-step-card"
                data-testid="kdna-create-step1"
                onSubmit={(e) => {
                  e.preventDefault();
                  advanceToStep2();
                }}
              >
                <span className="kdna-step-eyebrow">{t("kdnaStudio.step1Badge")}</span>
                <label className="kdna-studio-field">
                  <span>{t("kdnaStudio.step1TitleLabel")}</span>
                  <input
                    type="text"
                    value={entryTitle}
                    placeholder={t("kdnaStudio.step1TitlePlaceholder")}
                    onChange={(e) => setEntryTitle(e.target.value)}
                    data-testid="kdna-step1-title"
                  />
                </label>

                <div className="kdna-studio-field">
                  <span>{t("kdnaStudio.step1DomainLabel")}</span>
                  <div className="kdna-domain-presets" role="group" aria-label={t("kdnaStudio.step1DomainLabel")}>
                    {CREATION_DOMAIN_PRESETS.map((preset) => {
                      const label = i18n.language.startsWith("zh") ? preset.zh : preset.en;
                      const activePreset = entryDomain.trim() === label;
                      return (
                        <button
                          key={preset.id}
                          type="button"
                          className={`kdna-domain-chip${activePreset ? " is-active" : ""}`}
                          aria-pressed={activePreset}
                          onClick={() => setEntryDomain(activePreset ? "" : label)}
                          data-testid={`kdna-domain-preset-${preset.id}`}
                        >
                          {label}
                        </button>
                      );
                    })}
                  </div>
                  <input
                    type="text"
                    value={entryDomain}
                    placeholder={t("kdnaStudio.step1DomainCustomPlaceholder")}
                    onChange={(e) => setEntryDomain(e.target.value)}
                    data-testid="kdna-step1-domain"
                  />
                </div>

                <div className="kdna-step-cta-center">
                  <button
                    type="submit"
                    className="kdna-studio-primary"
                    data-testid="kdna-step1-next"
                  >
                    {t("kdnaStudio.step1Next")}
                    <Icon name="chevronRight" size={15} />
                  </button>
                  <small className="text-caption text-muted">{t("kdnaStudio.step1NoGhostHint")}</small>
                </div>
              </form>
            </div>
          </section>
        )}

        {/* Step 2: 4 Straight-Talking, Combinable Co-Creation Channels */}
        {view === "create-input" && (
          <section className="kdna-studio-entry-input" data-testid="kdna-create-step2">
            <div className="kdna-step2-meta-bar">
              <div>
                <span className="kdna-step-eyebrow">{t("kdnaStudio.step2Badge")}</span>
                <strong>{entryTitle.trim() || t("kdnaStudio.untitled")}</strong>
                {entryDomain.trim() && <span className="text-caption text-muted"> · {entryDomain.trim()}</span>}
              </div>
              <button
                type="button"
                className="kdna-studio-text-button"
                onClick={() => setView("create")}
                data-testid="kdna-step2-edit-meta"
              >
                {t("kdnaStudio.step2EditMeta")}
              </button>
            </div>

            <div className="kdna-step2-channels" role="group" aria-label={t("kdnaStudio.beginWith")}>
              {(
                [
                  { id: "interview" as const, icon: "mic" as const, key: "interview" },
                  { id: "ideas" as const, icon: "clock" as const, key: "ideasAndTasks" },
                  { id: "materials" as const, icon: "folder" as const, key: "importMaterials" },
                  { id: "revise" as const, icon: "branch" as const, key: "reviseOrDerive" },
                ] as const
              ).map((ch) => {
                const selected = selectedChannels.includes(ch.id);
                return (
                  <button
                    key={ch.id}
                    type="button"
                    aria-pressed={selected}
                    className={`kdna-channel-card${selected ? " is-selected" : ""}`}
                    onClick={() => toggleChannel(ch.id)}
                    data-testid={`kdna-channel-${ch.id}`}
                  >
                    <Icon name={ch.icon} size={18} />
                    <strong>{t(`kdnaStudio.channels.${ch.key}.title`)}</strong>
                    <span>{t(`kdnaStudio.channels.${ch.key}.hint`)}</span>
                  </button>
                );
              })}
            </div>

            {reviseChannelActive ? (
              /* Channel 4: Revise existing Judgment File (1.0.N) or Derive (derived_from) */
              <div className="kdna-entry-panel" data-testid="kdna-revise-derive-picker">
                <div className="kdna-ownership-cards" role="group" aria-label={t("kdnaStudio.channels.reviseOrDerive.title")}>
                  <button
                    type="button"
                    className={reviseMode === "revise" ? "is-active" : ""}
                    onClick={() => setReviseMode("revise")}
                    data-testid="kdna-lineage-mode-revise"
                  >
                    <strong>{t("kdnaStudio.reviseModeRevise")}</strong>
                    <small>{t("kdnaStudio.reviseModeReviseHint")}</small>
                  </button>
                  <button
                    type="button"
                    className={reviseMode === "derive" ? "is-active" : ""}
                    onClick={() => setReviseMode("derive")}
                    data-testid="kdna-lineage-mode-derive"
                  >
                    <strong>{t("kdnaStudio.reviseModeDerive")}</strong>
                    <small>{t("kdnaStudio.reviseModeDeriveHint")}</small>
                  </button>
                </div>

                <label className="kdna-studio-field">
                  <span>{t("kdnaStudio.reviseSearchPlaceholder")}</span>
                  <input
                    type="search"
                    value={reviseSearch}
                    placeholder={t("kdnaStudio.reviseSearchPlaceholder")}
                    onChange={(e) => setReviseSearch(e.target.value)}
                    data-testid="kdna-revise-search"
                  />
                </label>

                {libraryMatches.excludedOnlineCount > 0 && (
                  <p className="kdna-entry-sub" data-testid="kdna-revise-online-excluded">
                    {t("kdnaStudio.reviseOnlineExcluded", { count: libraryMatches.excludedOnlineCount })}
                  </p>
                )}

                {masterVaults.length > 0 && (
                  <div className="kdna-revise-group" data-testid="kdna-vault-list">
                    <h3>{t("kdnaStudio.masterVaultsTitle")}</h3>
                    <p className="kdna-entry-sub">{t("kdnaStudio.masterVaultsHint")}</p>
                    {masterVaults.map((vault) => (
                      <div key={vault.asset_uid} className="kdna-revise-asset-row is-recommended">
                        <div>
                          <strong>{vault.title || vault.asset_uid}</strong>
                          <small>
                            {vault.current_version ? `v${vault.current_version} · ` : ""}
                            {t("kdnaStudio.masterVaultStats", {
                              audio: vault.audio_count,
                              sources: vault.source_count,
                              releases: vault.release_count,
                            })}
                          </small>
                        </div>
                        <button
                          type="button"
                          className="kdna-studio-primary"
                          disabled={entryBusy}
                          onClick={() => {
                            void (async () => {
                              setEntryError("");
                              setEntryBusy(true);
                              try {
                                const res = await iterateStudioMasterVault(vault.asset_uid, {
                                  ...(revisePassphrase.trim() ? { source_passphrase: revisePassphrase.trim() } : {}),
                                });
                                if (!res.ok || !res.session) {
                                  setEntryError(res.error || t("kdnaStudio.createFailed"));
                                  return;
                                }
                                setActiveStudioSession(res.session);
                                setView("studio");
                                void refreshDraftSummaries();
                              } finally {
                                setEntryBusy(false);
                              }
                            })();
                          }}
                          data-testid={`kdna-vault-iterate-${vault.asset_uid}`}
                        >
                          {t("kdnaStudio.masterVaultIterateCta")}
                          <Icon name="chevronRight" size={14} />
                        </button>
                      </div>
                    ))}
                  </div>
                )}

                {libraryMatches.sameDomain.length > 0 && (
                  <div className="kdna-revise-group" data-testid="kdna-revise-same-domain">
                    <h3>{t("kdnaStudio.revisePrioritizedTitle")}</h3>
                    {libraryMatches.sameDomain.map((asset) => (
                      <div key={asset.asset_id} className="kdna-revise-asset-row is-recommended">
                        <div>
                          <strong>{asset.title || asset.asset_id}</strong>
                          <small>
                            {asset.domain || t("kdnaSpace.domains.unclassified")} · {asset.version}
                          </small>
                        </div>
                        <button
                          type="button"
                          className="kdna-studio-primary"
                          disabled={entryBusy}
                          onClick={() => void startReviseOrDeriveSession(asset, "revise")}
                          data-testid={`kdna-revise-continue-${asset.asset_id}`}
                        >
                          {t("kdnaStudio.reviseContinueWork", { title: asset.title || asset.asset_id })}
                          <Icon name="chevronRight" size={14} />
                        </button>
                      </div>
                    ))}
                  </div>
                )}

                {libraryMatches.otherEditable.length > 0 && (
                  <div className="kdna-revise-group" data-testid="kdna-revise-other-assets">
                    <h3>{t("kdnaStudio.reviseOtherTitle")}</h3>
                    {libraryMatches.otherEditable.map((asset) => (
                      <div key={asset.asset_id} className="kdna-revise-asset-row">
                        <div>
                          <strong>{asset.title || asset.asset_id}</strong>
                          <small>
                            {asset.domain || t("kdnaSpace.domains.unclassified")} · {asset.version}
                          </small>
                        </div>
                        <button
                          type="button"
                          className={reviseMode === "revise" ? "kdna-studio-primary" : "kdna-studio-secondary"}
                          disabled={entryBusy}
                          onClick={() => void startReviseOrDeriveSession(asset, reviseMode)}
                          data-testid={`kdna-revise-pick-${asset.asset_id}`}
                        >
                          {reviseMode === "revise"
                            ? t("kdnaStudio.reviseContinueWork", { title: asset.title || asset.asset_id })
                            : t("kdnaStudio.deriveStartAction")}
                          <Icon name="chevronRight" size={14} />
                        </button>
                      </div>
                    ))}
                  </div>
                )}

                {libraryMatches.sameDomain.length === 0 && libraryMatches.otherEditable.length === 0 && (
                  <p className="kdna-studio-material-empty" data-testid="kdna-revise-empty">
                    {t("kdnaStudio.reviseNoAssets")}
                  </p>
                )}

                {editableLibraryAssets.some(isProtectedLibraryAsset) && (
                  <label className="kdna-studio-field">
                    <span>{t("kdnaStudio.reviseProtectedPassphrase")}</span>
                    <input
                      type="password"
                      value={revisePassphrase}
                      onChange={(e) => setRevisePassphrase(e.target.value)}
                      data-testid="kdna-revise-passphrase"
                    />
                  </label>
                )}

                {entryError && (
                  <p role="alert" className="kdna-studio-form-error" data-testid="kdna-entry-error">
                    {entryError}
                  </p>
                )}
              </div>
            ) : (
              /* Combinable Channels 1 + 2 + 3: Voice/Text Interview + Ideas/Work History + Local Materials */
              <div className="kdna-entry-panel" data-testid="kdna-combined-channels-panel">
                {ideasChannelActive && (
                  <div className="kdna-entry-section" data-testid="kdna-work-records-picker">
                    <h3>{t("kdnaStudio.ideasPickTitle")}</h3>
                    {notes.length === 0 ? (
                      <p className="kdna-entry-sub">{t("kdnaStudio.ideasEmpty")}</p>
                    ) : (
                      <div className="kdna-work-session-list">
                        {notes.map((n) => {
                          const checked = selectedNoteIds.includes(n.id);
                          return (
                            <label key={n.id} className={`kdna-work-session-row${checked ? " is-selected" : ""}`}>
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={(e) =>
                                  setSelectedNoteIds((prev) =>
                                    e.target.checked ? [...prev, n.id] : prev.filter((id) => id !== n.id),
                                  )
                                }
                              />
                              <span>
                                <strong>{n.text.slice(0, 80)}</strong>
                              </span>
                            </label>
                          );
                        })}
                      </div>
                    )}

                    <h3>{t("kdnaStudio.workRecordsTitle")}</h3>
                    <p className="kdna-entry-sub">{t("kdnaStudio.workRecordsHint")}</p>
                    {workSessionsLoading ? (
                      <p role="status">{t("kdnaStudio.workRecordsLoading")}</p>
                    ) : workSessions.length === 0 ? (
                      <p className="kdna-studio-material-empty" data-testid="kdna-work-records-empty">
                        {t("kdnaStudio.workRecordsEmpty")}
                      </p>
                    ) : (
                      <div className="kdna-work-session-list">
                        {workSessions.map((ws) => {
                          const checked = selectedWorkSessionIds.includes(ws.session_id);
                          return (
                            <label
                              key={ws.session_id}
                              className={`kdna-work-session-row${checked ? " is-selected" : ""}`}
                              data-testid={`kdna-work-session-${ws.session_id}`}
                            >
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={(e) =>
                                  setSelectedWorkSessionIds((prev) =>
                                    e.target.checked
                                      ? [...prev, ws.session_id]
                                      : prev.filter((id) => id !== ws.session_id),
                                  )
                                }
                              />
                              <span>
                                <strong>{ws.title || ws.session_id}</strong>
                                <small>
                                  {t("kdnaStudio.workRecordsMessages", { count: ws.messages })}
                                  {ws.updated_at ? ` · ${ws.updated_at.slice(0, 10)}` : ""}
                                </small>
                              </span>
                            </label>
                          );
                        })}
                      </div>
                    )}
                  </div>
                )}

                {materialsChannelActive && (
                  <div className="kdna-entry-section" data-testid="kdna-materials-channel-panel">
                    <div className="kdna-ownership-cards" role="group" aria-label={t("kdnaStudio.ownershipLabel")}>
                      <button
                        type="button"
                        className={entryOwnership === "works" ? "is-active" : ""}
                        onClick={() => setEntryOwnership("works")}
                        data-testid="kdna-entry-ownership-works"
                      >
                        <strong>{t("kdnaStudio.ownershipWorks")}</strong>
                        <small>{t("kdnaStudio.ownershipWorksHint")}</small>
                      </button>
                      <button
                        type="button"
                        className={entryOwnership === "research" ? "is-active" : ""}
                        onClick={() => setEntryOwnership("research")}
                        data-testid="kdna-entry-ownership-research"
                      >
                        <strong>{t("kdnaStudio.ownershipResearch")}</strong>
                        <small>{t("kdnaStudio.ownershipResearchHint")}</small>
                      </button>
                    </div>

                    {entryOwnership === "research" && (
                      <>
                        <p className="kdna-research-k05" data-testid="kdna-entry-research-k05">
                          <Icon name="shield" size={14} />
                          <span>{t("kdnaStudio.researchGateK05Notice")}</span>
                        </p>
                        <label className="kdna-studio-field">
                          <span>{t("kdnaStudio.researchUrlsLabel")}</span>
                          <textarea
                            rows={2}
                            value={entryResearchUrls}
                            placeholder={t("kdnaStudio.researchUrlsPlaceholder")}
                            onChange={(e) => {
                              setEntryResearchUrls(e.target.value);
                              setEntryError("");
                            }}
                            data-testid="kdna-entry-research-urls"
                          />
                        </label>
                        <label className="kdna-studio-field">
                          <span>{t("kdnaStudio.researchQueriesLabel")}</span>
                          <input
                            type="text"
                            value={entryResearchQueries}
                            placeholder={t("kdnaStudio.researchQueriesPlaceholder")}
                            onChange={(e) => setEntryResearchQueries(e.target.value)}
                            data-testid="kdna-entry-research-queries"
                          />
                        </label>
                      </>
                    )}

                    <div
                      className={`kdna-dropzone${entryDragOver ? " is-drag-over" : ""}`}
                      onDragOver={(e) => {
                        e.preventDefault();
                        setEntryDragOver(true);
                      }}
                      onDragLeave={() => setEntryDragOver(false)}
                      onDrop={handleEntryDrop}
                      data-testid="kdna-entry-dropzone"
                    >
                      <input
                        ref={entryFileInputRef}
                        type="file"
                        multiple
                        accept=".md,.txt,.pdf,.docx,.xlsx,.pptx"
                        hidden
                        onChange={(event) => {
                          const selectedFiles = Array.from(event.currentTarget.files ?? []);
                          event.currentTarget.value = "";
                          if (selectedFiles.length) setEntryFiles((previous) => [...previous, ...selectedFiles]);
                        }}
                      />
                      <Icon name="folder" size={20} />
                      <strong>{t("kdnaStudio.dropzoneTitle")}</strong>
                      <small>{t("kdnaStudio.dropzoneHint")}</small>
                      <button
                        type="button"
                        className="kdna-studio-secondary"
                        onClick={() => entryFileInputRef.current?.click()}
                      >
                        {t("kdnaStudio.pickFiles")}
                      </button>
                    </div>

                    {entryFiles.length > 0 && (
                      <ul className="kdna-entry-file-chips" data-testid="kdna-entry-files">
                        {entryFiles.map((file, idx) => (
                          <li key={`${file.name}-${idx}`}>
                            <span>{file.name}</span>
                            <button
                              type="button"
                              aria-label={`${t("kdnaStudio.remove")} ${file.name}`}
                              onClick={() => setEntryFiles((prev) => prev.filter((_, i) => i !== idx))}
                            >
                              <Icon name="x" size={12} />
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}

                    <div className="kdna-material-source-tabs" role="tablist">
                      {(
                        [
                          ["paste", "kdnaStudio.tabPaste"],
                          ["local_paths", "kdnaStudio.tabPaths"],
                          ["git", "kdnaStudio.tabGit"],
                          ["obsidian", "kdnaStudio.tabObsidian"],
                          ["feishu", "kdnaStudio.tabFeishu"],
                          ["web", "kdnaStudio.tabUrl"],
                        ] as const
                      ).map(([tabId, labelKey]) => (
                        <button
                          key={tabId}
                          type="button"
                          role="tab"
                          aria-selected={entryMaterialTab === tabId}
                          onClick={() => setEntryMaterialTab(tabId)}
                          data-testid={`kdna-entry-material-tab-${tabId}`}
                        >
                          {t(labelKey)}
                        </button>
                      ))}
                    </div>
                    <textarea
                      rows={4}
                      className="kdna-entry-textarea"
                      value={entryMaterialExtra}
                      onChange={(e) => setEntryMaterialExtra(e.target.value)}
                      placeholder={t(
                        entryMaterialTab === "paste"
                          ? "kdnaStudio.pasteLongPlaceholder"
                          : entryMaterialTab === "local_paths"
                            ? "kdnaStudio.pathsPlaceholder"
                            : entryMaterialTab === "git"
                              ? "kdnaStudio.gitRepoPlaceholder"
                              : entryMaterialTab === "obsidian"
                                ? "kdnaStudio.obsidianPlaceholder"
                                : entryMaterialTab === "feishu"
                                  ? "kdnaStudio.feishuPlaceholder"
                                  : "kdnaStudio.urlPlaceholder",
                      )}
                      data-testid="kdna-entry-material-extra"
                    />
                    <label className="kdna-entry-feedback-check">
                      <input
                        type="checkbox"
                        checked={entryIncludeFeedback}
                        onChange={(e) => setEntryIncludeFeedback(e.target.checked)}
                        data-testid="kdna-entry-include-feedback"
                      />
                      <span>{t("kdnaStudio.importFeedbackRank1")}</span>
                    </label>
                  </div>
                )}

                {/* Opening prompt / intent composer */}
                <div className="kdna-studio-home-composer" data-testid="kdna-intent-composer">
                  <textarea
                    rows={3}
                    className="kdna-entry-textarea"
                    value={entryOpeningText}
                    onChange={(e) => setEntryOpeningText(e.target.value)}
                    placeholder={t("kdnaStudio.placeholder", {
                      example: t("kdnaStudio.starts.interview.prompt"),
                    })}
                    data-testid="kdna-entry-opening-input"
                  />
                </div>

                {entryError && (
                  <p role="alert" className="kdna-studio-form-error" data-testid="kdna-entry-error">
                    {entryError}
                  </p>
                )}

                <div className="kdna-entry-actions">
                  <button
                    type="button"
                    className="kdna-studio-primary"
                    disabled={entryBusy}
                    onClick={() => void startCombinedSession()}
                    data-testid="kdna-create-submit"
                  >
                    {entryBusy ? t("kdnaStudio.creatingSession") : t("kdnaStudio.combinedStartCta")}
                    <Icon name="chevronRight" size={15} />
                  </button>
                </div>
              </div>
            )}
          </section>
        )}

        {/* Proactive Voice-to-Notes Prompt before Deleting a Draft with Spoken Transcripts */}
        {pendingVoiceDelete && (
          <div
            className="kdna-voice-delete-modal-backdrop"
            role="dialog"
            aria-modal="true"
            aria-label={t("kdnaStudio.deleteVoiceModalTitle")}
            data-testid="kdna-voice-delete-modal"
          >
            <div className="kdna-voice-delete-modal">
              <h3 className="text-title font-semibold text-ink">{t("kdnaStudio.deleteVoiceModalTitle")}</h3>
              <p className="text-body text-muted">
                {t("kdnaStudio.deleteVoiceModalBody", { count: pendingVoiceDelete.voiceCount })}
              </p>
              <div className="kdna-voice-delete-modal-actions">
                <button
                  type="button"
                  className="kdna-studio-text-button"
                  disabled={voiceDeleteBusy}
                  onClick={() => setPendingVoiceDelete(null)}
                >
                  {t("kdnaStudio.cancel")}
                </button>
                <button
                  type="button"
                  className="kdna-studio-secondary"
                  disabled={voiceDeleteBusy}
                  onClick={() => void confirmDeleteDraftSavingVoice(false)}
                  data-testid="kdna-voice-delete-confirm-btn"
                >
                  {t("kdnaStudio.deleteVoiceJustDelete")}
                </button>
                <button
                  type="button"
                  className="kdna-studio-primary"
                  disabled={voiceDeleteBusy}
                  onClick={() => void confirmDeleteDraftSavingVoice(true)}
                  data-testid="kdna-voice-delete-save-btn"
                >
                  {t("kdnaStudio.deleteVoiceSaveAndDelete")}
                </button>
              </div>
            </div>
          </div>
        )}

        {/* Active Split-Pane Creation & Revision Studio */}
        {activeStudioSession && (
          <div className="kdna-studio-retained" hidden={view !== "studio"}>
            <KdnaStudio
              key={activeStudioSession.draft_id}
              active={active && view === "studio"}
              session={activeStudioSession}
              onSessionChange={(next) => {
                setActiveStudioSession(next);
                setDraftSummaries((prev) => {
                  const adopted = next.judgments.filter(
                    (j) => j.adoption === "personal" || j.adoption === "research",
                  ).length;
                  const summary: StudioDraftSummary = {
                    draft_id: next.draft_id,
                    starting_path: next.starting_path,
                    epistemic_mode: next.epistemic_mode,
                    title: next.title,
                    summary: next.summary,
                    domain: next.domain,
                    judgment_count: next.judgments.length,
                    adopted_count: adopted,
                    material_count: next.materials.length,
                    source_asset: next.source_asset,
                    published_asset: next.published_asset,
                    updated_at: next.updated_at,
                  };
                  const exists = prev.some((item) => item.draft_id === next.draft_id);
                  return exists
                    ? prev.map((item) => (item.draft_id === next.draft_id ? summary : item))
                    : [summary, ...prev];
                });
              }}
              onPublished={() => {
                setLibraryRefreshKey((key) => key + 1);
                setPersonalStateKey((key) => key + 1);
                void refreshDraftSummaries();
              }}
              onReadReal={(assetEntry) => openLibraryEntryInReader(assetEntry)}
            />
          </div>
        )}

        {/* Fallback Fragmented Notes view (when KdnaWorkspace is rendered directly with view="notes") */}
        {view === "notes" && (
          <section className="max-w-3xl mx-auto py-4 space-y-5" data-testid="kdna-notes-view">
            <div>
              <h2 className="text-title font-semibold text-ink">{t("kdnaSpace.notesTitle")}</h2>
              <p className="text-body text-muted mt-1">{t("kdnaSpace.notesSub")}</p>
            </div>
            <form
              className="rounded-tokcard border border-line bg-panel p-4 space-y-3"
              onSubmit={(event) => {
                event.preventDefault();
                saveNote();
              }}
            >
              <textarea
                className="w-full min-h-[96px] rounded-tok border border-line bg-paper px-3 py-2 text-body text-ink outline-none focus:border-accent resize-y"
                placeholder={t("kdnaSpace.notesPlaceholder")}
                value={noteInput}
                onChange={(event) => setNoteInput(event.target.value)}
                data-testid="kdna-notes-input"
              />
              <div className="flex items-center justify-end gap-2">
                <button
                  type="submit"
                  className="btn primary"
                  disabled={!noteInput.trim()}
                  data-testid="kdna-notes-save"
                >
                  {t("kdnaSpace.notesSave")}
                </button>
              </div>
            </form>
            {notes.length === 0 ? (
              <p className="text-body text-muted py-6 text-center" data-testid="kdna-notes-empty">
                {t("kdnaSpace.notesEmpty")}
              </p>
            ) : (
              <ul className="space-y-3" data-testid="kdna-notes-list">
                {notes.map((note) => (
                  <li
                    key={note.id}
                    className="rounded-tokcard border border-line bg-panel p-4 flex flex-col gap-2"
                    data-testid="kdna-note-item"
                  >
                    <p className="text-body text-ink whitespace-pre-wrap">{note.text}</p>
                    <div className="flex items-center justify-between gap-2 text-caption text-muted">
                      <time>{new Date(note.createdAt).toLocaleString(i18n.language)}</time>
                      <div className="flex items-center gap-3">
                        <button
                          type="button"
                          className="text-accent hover:underline"
                          onClick={() => distillNoteToStudio(note)}
                        >
                          {t("kdnaSpace.notesToStudio")}
                        </button>
                        <button
                          type="button"
                          className="text-muted hover:text-ink"
                          onClick={() => deleteNote(note.id)}
                        >
                          {t("kdnaSpace.notesDelete")}
                        </button>
                      </div>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        )}

        {view === "personal-save" && personalDraft && (
          <section data-testid="kdna-personal-save">
            <KdnaPersonalSavePanel
              draft={personalDraft.document}
              existing={personalDraft.existing}
              existingEntry={personalDraft.existingEntry}
              language={i18n.language}
              ownerId={ownerId}
              defaultLabel={personalDraft.returnView === "journey" || personalDraft.returnView === "journey-preview"
                ? journeyUi.personal
                : ""}
              onClose={closePersonalSave}
              onSaved={personalSaved}
              onOpenReader={openPersonalReader}
              onStateChanged={() => setPersonalStateKey((key) => key + 1)}
            />
          </section>
        )}

        {view === "journey-preview" && selectedPreview && (
          <section className="kdna-studio-library">
            {active && <PageBack label={t("kdnaStudio.backLibrary")} onClick={closePreview} testId="kdna-preview-back" />}
            <PageTitle>{selectedPreview.title}</PageTitle>
            <KdnaReaderView document={selectedPreview} documents={previewDocuments} onRevise={editPreview}
              previewOnly onSavePersonal={(document) => openPersonalSave(document)} />
          </section>
        )}

        {/* Pillar 4: Authoritative Embedded Reader (KdnaReaderTabs -> KdnaReaderHost) */}
        {(view === "real-detail" || readerTabs.length > 0) && (
          <section data-testid="kdna-real-detail" hidden={view !== "real-detail"}>
            <KdnaReaderTabs
              tabs={readerTabs}
              activeTabId={activeReaderTabId}
              recentShelf={recentShelf}
              onSelectTab={setActiveReaderTabId}
              onCloseTab={closeReaderTab}
              onUpdateTab={updateReaderTab}
              onBackToLibrary={() => {
                setView("manage");
                onBackFromReader?.();
              }}
              onOpenExternalFiles={(files) => openDescriptorsInReader(files)}
              onOpenShelfItem={openShelfItemInReader}
              onRemoveShelfItem={(key) => setRecentShelf(removeRecentShelf(key))}
              onStartTaskWithJudgment={onStartTask}
              onReviseAsset={reviseFromReader}
              onRerunTask={onRerunTask}
            />
          </section>
        )}
      </div>
      {active && view === "journey" && journey?.ready && (
        <KdnaJourney controller={journey} onClose={closePreview}
          onOpen={(document, edit) => edit ? editPreview() : showPreview(document)}
          onSavePersonal={(document) => openPersonalSave(document)} />
      )}
    </div>
  );
}
