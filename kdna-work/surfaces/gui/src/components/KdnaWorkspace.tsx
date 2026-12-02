import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { Attachment } from "../types";
import { releaseKdnaSelection } from "../tauri";
import { PageBack, PageTitle } from "./PageShell";
import { Icon, type IconName } from "./Icon";
import { Composer, type ComposerDraft } from "./Composer";
import { LineIllustration } from "./LineIllustration";
import { getStudioExamples } from "./KdnaStudioExamples";
import type { KdnaNavigationView } from "./KdnaNavigationModel";
import { KdnaStudio } from "./KdnaStudio";
import { KdnaRealLibrarySection } from "./KdnaRealLibrary";
import {
  KdnaReaderTabs,
  descriptorFileName,
  descriptorInitialTitle,
  descriptorTabKey,
  readRecentShelf,
  recordRecentShelf,
  removeRecentShelf,
  type ExternalReaderOpenInput,
  type ReaderRevisionContext,
  type ReaderSourceDescriptor,
  type ReaderTabItem,
  type RecentShelfItem,
  type StartTaskJudgmentOptions,
} from "./KdnaEmbeddedReader";
import {
  kdnaCreateExtract,
  libraryAssets,
  libraryAuthorCreate,
  libraryAuthorRevise,
  libraryPersonalAssets,
  type LibraryAssetEntry,
  type LibraryAuthorCreateResult,
  type LibraryAuthorReviseResult,
  type RealSaveResult,
} from "../api";
import type { AssetTaskRerunPayload } from "../api/kdnaFeedback";
import {
  ensureWorkAssetId,
  findExistingAsset,
  mapAuthorCreateFailure,
  mapAuthorCreateSuccess,
  mapRevisionFailure,
  mapRevisionSuccess,
  newWorkAssetId,
  receiptFromResult,
} from "./KdnaRealSave";
import type {
  PersonalSaveReceipt,
  StudioDocument,
  StudioEntry,
  StudioMaterialReview,
  StudioRevisionDocument,
  StudioSession,
} from "./KdnaStudioTypes";
import { KdnaPersonalSection } from "./KdnaPersonalSection";
import { KdnaPersonalSavePanel } from "./KdnaPersonalSavePanel";
import { nextPersonalVersion, protectedEntry } from "./KdnaPersonalCopy";
import "./KdnaStudio.css";
import "./KdnaPageIntro.css";
import "./KdnaPersonal.css";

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
  | "create"
  | "create-input"
  | "studio"
  | "notes"
  | "real-detail"
  | "personal-save";

type PersonalDraft = {
  document: StudioDocument;
  origin: "studio";
  sessionId?: string;
  existing?: PersonalSaveReceipt;
  existingEntry?: LibraryAssetEntry;
  returnView: View;
};

type FragmentedNote = {
  id: string;
  text: string;
  createdAt: string;
};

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

const STARTS: { id: StudioEntry; icon: IconName }[] = [
  { id: "materials", icon: "folder" },
  { id: "personal", icon: "pencil" },
  { id: "interview", icon: "chat" },
  { id: "research", icon: "search" },
];

const cloneDocument = (doc: StudioDocument): StudioDocument => ({
  ...doc,
  domains: doc.domains ? [...doc.domains] : undefined,
  issues: doc.issues.map((issue) => ({ ...issue })),
  changes: [...doc.changes],
  realSave: doc.realSave ? { ...doc.realSave } : undefined,
  personalSave: doc.personalSave ? { ...doc.personalSave } : undefined,
});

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
  onStartTask,
  onRerunTask,
}: {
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
  onStartTask?: (asset: { path: string; name: string }, options?: StartTaskJudgmentOptions) => void;
  onRerunTask?: (payload: AssetTaskRerunPayload) => void;
}) {
  const { t, i18n } = useTranslation();
  const [view, setView] = useState<View>("manage");
  const [entry, setEntry] = useState<StudioEntry>("personal");
  const [sessions, setSessions] = useState<StudioSession[]>([]);
  const [currentId, setCurrentId] = useState("");
  const [prefill, setPrefill] = useState<{ text: string; nonce: number }>();
  const [libraryRefreshKey, setLibraryRefreshKey] = useState(0);
  const [personalStateKey, setPersonalStateKey] = useState(0);
  const [personalDraft, setPersonalDraft] = useState<PersonalDraft | null>(null);
  const [personalLinkError, setPersonalLinkError] = useState("");
  const [notes, setNotes] = useState<FragmentedNote[]>(() => readFragmentedNotes());
  const [noteInput, setNoteInput] = useState("");
  const intentDraft = useRef<ComposerDraft>({ text: "", attachments: [] });
  const realSaving = useRef<Set<string>>(new Set());
  const extracting = useRef<Set<string>>(new Set());
  const serial = useRef(0);

  const examples = useMemo(
    () => getStudioExamples(i18n.language).map((doc) => ({ ...doc, example: true })),
    [i18n.language],
  );
  const current = sessions.find((session) => session.id === currentId);

  const [readerTabs, setReaderTabs] = useState<ReaderTabItem[]>([]);
  const readerTabsRef = useRef<ReaderTabItem[]>(readerTabs);
  readerTabsRef.current = readerTabs;
  const [activeReaderTabId, setActiveReaderTabId] = useState<string | null>(null);
  const [recentShelf, setRecentShelf] = useState<RecentShelfItem[]>(() => readRecentShelf());
  const readerTabSerial = useRef(0);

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

  // Listen to backend library_changed events (from filesystem watcher) to refresh cleanly.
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
          continue;
        }
        const tabId = `reader-tab-${++readerTabSerial.current}`;
        const title = descriptorInitialTitle(descriptor, neutralTitle);
        const fileName = descriptorFileName(descriptor);
        const isVault = descriptor.kind === "library-protected";
        const isLib = descriptor.kind === "library-public" || isVault;
        const tab: ReaderTabItem = {
          tabId,
          tabKey: key,
          title,
          fileName,
          version: isLib ? descriptor.entry.version : undefined,
          assetId: isLib ? descriptor.entry.asset_id : undefined,
          sha256: isLib
            ? descriptor.entry.asset_sha256 || descriptor.entry.sha256
            : descriptor.sha256,
          protected: isVault,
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
        if (onAssetOpened) {
          const recPath = isLib
            ? descriptor.entry.file || `${descriptor.entry.asset_id}@${descriptor.entry.version}`
            : fileName;
          onAssetOpened({ path: recPath, name: title || fileName });
        }
      }
      readerTabsRef.current = next;
      setReaderTabs(next);
      if (targetActiveId) setActiveReaderTabId(targetActiveId);
      if (shelfEntries.length) {
        let latestShelf = recentShelf;
        for (const shelfEntry of shelfEntries) {
          latestShelf = recordRecentShelf(shelfEntry);
        }
        setRecentShelf(latestShelf);
      }
      setView("real-detail");
    },
    [onAssetOpened, recentShelf, t],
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

  const openPathInReader = useCallback(
    async (rawPath: string) => {
      const target = rawPath.trim();
      if (!target) {
        setView("real-detail");
        return;
      }
      // First check if a tab is already open for this asset/path.
      const existingTab = readerTabsRef.current.find(
        (tab) =>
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
    [openLibraryEntryInReader],
  );

  // Route sidebar navigation & recent `.kdna` clicks directly to the 4 clean pillars (never KdnaFileCollection!).
  useEffect(() => {
    if (!assetRequest?.key) return;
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
    if (openLibraryKey) setView("manage");
  }, [openLibraryKey]);

  // Handle cold/hot double-click & window drag-drop `.kdna` handover directly into reader tabs.
  useEffect(() => {
    if (!externalOpenRequest?.key || !externalOpenRequest.files.length) return;
    openDescriptorsInReader(externalOpenRequest.files);
    onExternalOpenHandled?.(externalOpenRequest.key);
  }, [externalOpenRequest, openDescriptorsInReader, onExternalOpenHandled]);

  // Handle direct jump from Work citation cards / ReadTrace into exact judgment in KdnaReaderHost.
  useEffect(() => {
    if (!readerJumpRequest?.key) return;
    let cancelled = false;
    void (async () => {
      try {
        const [pubRes, protRes] = await Promise.all([
          libraryAssets().catch(() => ({ ok: false, assets: [] as LibraryAssetEntry[] })),
          libraryPersonalAssets().catch(() => ({ ok: false, assets: [] as LibraryAssetEntry[] })),
        ]);
        if (cancelled) return;
        const all = [...(pubRes.assets || []), ...(protRes.assets || [])];
        const matched =
          all.find(
            (a) =>
              a.asset_id === readerJumpRequest.assetId &&
              (!readerJumpRequest.version || a.version === readerJumpRequest.version),
          ) || all.find((a) => a.asset_id === readerJumpRequest.assetId);
        if (matched) {
          openLibraryEntryInReader(matched, {
            initialEntry: readerJumpRequest.judgmentId ? "judgment" : "asset",
            initialJudgmentId: readerJumpRequest.judgmentId ?? null,
          });
        } else {
          setView("manage");
        }
      } finally {
        if (!cancelled) onReaderJumpHandled?.(readerJumpRequest.key);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [readerJumpRequest, openLibraryEntryInReader, onReaderJumpHandled]);

  const startEntry = (next: StudioEntry) => {
    setEntry(next);
    setView("create-input");
  };

  const openExample = () => {
    const id = "example-personal";
    if (!sessions.some((session) => session.id === id)) {
      const example = cloneDocument(examples[0]);
      example.summary = t("kdnaStudio.initialSummary");
      example.issues = example.issues.map((issue) =>
        issue.id === "opening"
          ? {
              ...issue,
              judgment: t("kdnaStudio.revisedUncertain"),
              why: t("kdnaStudio.initialWhy"),
              conditions: t("kdnaStudio.initialConditions"),
              source: t("kdnaStudio.initialSource"),
            }
          : issue,
      );
      setSessions((items) => [
        ...items,
        {
          id,
          entry: "personal",
          intent: t("kdnaStudio.sampleIntent"),
          example: true,
          document: { ...example, stage: "draft" },
          materials: [],
          notes: [],
        },
      ]);
    }
    setCurrentId(id);
    setView("studio");
  };

  const extractMaterial = async (id: string, title: string, content: string) => {
    if (extracting.current.has(id)) return;
    extracting.current.add(id);
    const initial: StudioMaterialReview = { title, status: "loading", candidates: [], rejected: [] };
    const update = (materialReview: StudioMaterialReview) =>
      setSessions((items) => items.map((item) => (item.id === id ? { ...item, materialReview } : item)));
    update(initial);
    try {
      const result = await kdnaCreateExtract(t("kdnaStudio.materialExtractIntent"), [
        { source: "paste", title, content },
      ]);
      if (result.ok && result.candidates?.length && /^sha256:[0-9a-f]{64}$/.test(result.source_digest ?? "")) {
        update({ ...initial, status: "ready", candidates: result.candidates, digest: result.source_digest });
      } else {
        update({ ...initial, status: "error", error: result.error });
      }
    } catch {
      update({ ...initial, status: "error" });
    } finally {
      extracting.current.delete(id);
    }
  };

  const begin = (text: string, attachments: Attachment[] = []) => {
    const id = `draft-${++serial.current}`;
    const content = text.trim();
    const materials = attachments.map((item) => item.name);
    const canExtract = entry === "materials" && !!content && !materials.length;
    const materialTitle = t("kdnaStudio.pastedMaterialLabel");
    const title = canExtract
      ? t("kdnaStudio.materialDraftTitle")
      : content.split(/\n/)[0].slice(0, 60) || t("kdnaStudio.untitled");
    const doc: StudioDocument = {
      id,
      title,
      summary: canExtract ? "" : content,
      domain: t("kdnaSpace.domains.unclassified"),
      relation: "mine",
      stage: "draft",
      version: "0.1",
      updated: t("kdnaStudio.savedWindow"),
      author: t("kdnaStudio.savedWindow"),
      source: t("kdnaStudio.manualSource"),
      issues: [],
      changes: [],
    };
    setSessions((items) => [
      ...items,
      { id, entry, intent: content, example: false, document: doc, materials, notes: [] },
    ]);
    if (canExtract) void extractMaterial(id, materialTitle, content);
    intentDraft.current = { ...intentDraft.current, text: "", attachments: [] };
    setCurrentId(id);
    setView("studio");
    return true;
  };

  const nextDraftVersion = (doc: StudioDocument) => {
    const versions = sessions
      .map((s) => s.document)
      .filter((item) => item.id === doc.id)
      .map((item) => item.version);
    const parsedMajor = Number.parseInt(doc.version);
    const major = Number.isFinite(parsedMajor) ? parsedMajor : 1;
    let minor = (Number.parseInt(doc.version.split(".")[1]) || 0) + 1;
    while (versions.includes(`${major}.${minor}`)) minor++;
    return `${major}.${minor}`;
  };

  const updateSession = (next: StudioSession) => {
    const previous = sessions.find((item) => item.id === next.id);
    const contentChanged = previous && JSON.stringify(previous.document) !== JSON.stringify(next.document);
    const updated =
      previous?.document.stage === "saved" && contentChanged
        ? { ...next, document: { ...next.document, stage: "draft" as const, version: nextDraftVersion(previous.document) } }
        : next;
    setSessions((items) => items.map((item) => (item.id === updated.id ? updated : item)));
  };

  const saveRealDocument = async (sessionId: string, doc: StudioDocument): Promise<RealSaveResult> => {
    const session = sessions.find((item) => item.id === sessionId);
    if (!session) return { ok: false, code: "KDNA_WORK_SESSION_MISSING", error: "draft session not found" };
    if (session.document.realSave)
      return { ok: false, code: "KDNA_WORK_REVISION_REQUIRED", error: "this draft already has a real version" };
    if (session.materials.length > 0)
      return {
        ok: false,
        code: "KDNA_WORK_ATTACHMENTS_UNSUPPORTED",
        error: "materials are not supported by the current native create",
      };
    if (realSaving.current.has(sessionId))
      return { ok: false, code: "KDNA_WORK_SAVE_IN_PROGRESS", error: "a save is already in progress" };
    realSaving.current.add(sessionId);
    try {
      const assetId = session.document.assetId || newWorkAssetId();
      const withId = ensureWorkAssetId({ ...doc, assetId });
      if (!session.document.assetId) {
        setSessions((items) =>
          items.map((item) => (item.id === sessionId ? { ...item, document: { ...item.document, assetId } } : item)),
        );
      }
      let existing;
      try {
        existing = await libraryAssets();
      } catch (exc) {
        return {
          ok: false,
          code: "KDNA_WORK_BACKEND_UNAVAILABLE",
          error: exc instanceof Error ? exc.message : String(exc),
        };
      }
      if (!existing.ok) return { ok: false, code: "KDNA_WORK_BACKEND_UNAVAILABLE", error: "the library index is unreadable" };
      if (findExistingAsset(existing.assets, assetId)) {
        return { ok: false, code: "KDNA_WORK_REVISION_REQUIRED", error: `${assetId} already exists in the real library` };
      }
      let response: LibraryAuthorCreateResult;
      const materialSource =
        session.materialReview && withId.issues.some((issue) => issue.material_source_digest)
          ? { title: session.materialReview.title, content: session.intent }
          : undefined;
      try {
        response = await libraryAuthorCreate({
          draft: materialSource ? { ...withId, material_source: materialSource } : withId,
          language: i18n.language || "en",
          asset_id: assetId,
          choice: session.skipped ? "uncertain" : session.confirmedChoice || session.choice,
        });
      } catch (exc) {
        return {
          ok: false,
          code: "KDNA_WORK_BACKEND_UNAVAILABLE",
          error: exc instanceof Error ? exc.message : String(exc),
        };
      }
      if (!response.ok) return mapAuthorCreateFailure(response);
      const success = mapAuthorCreateSuccess(response);
      if (!success.ok || !success.entry) return success;
      const receipt = receiptFromResult(success, withId.title);
      if (!receipt) return { ok: false, code: "KDNA_WORK_ENTRY_MISSING", error: "the save receipt could not be formed" };
      const savedDoc: StudioDocument = {
        ...cloneDocument(withId),
        version: success.version || withId.version,
        stage: "saved",
        assetId,
        realSave: receipt,
      };
      setSessions((items) => items.map((item) => (item.id === sessionId ? { ...item, document: savedDoc } : item)));
      setLibraryRefreshKey((key) => key + 1);
      return success;
    } finally {
      realSaving.current.delete(sessionId);
    }
  };

  const reviseRealDocument = async (
    sessionId: string,
    doc: StudioRevisionDocument,
    note: string,
  ): Promise<RealSaveResult> => {
    const session = sessions.find((item) => item.id === sessionId);
    if (!session) return { ok: false, code: "KDNA_WORK_SESSION_MISSING", error: "draft session not found" };
    const receipt = session.document.realSave;
    if (!receipt)
      return { ok: false, code: "KDNA_WORK_REVISION_BASE_MISSING", error: "this draft has no real version to revise" };
    if (session.materials.length > 0)
      return {
        ok: false,
        code: "KDNA_WORK_ATTACHMENTS_UNSUPPORTED",
        error: "materials are not supported by the current native create",
      };
    if (realSaving.current.has(sessionId))
      return { ok: false, code: "KDNA_WORK_SAVE_IN_PROGRESS", error: "a save is already in progress" };
    realSaving.current.add(sessionId);
    try {
      let response: LibraryAuthorReviseResult;
      const savedLimitIds = new Set(
        session.document.issues.filter((issue) => issue.replacement_limit).map((issue) => issue.id),
      );
      const editedLimitIds = new Set(doc.replacement_limit_edits);
      const requestIssues = doc.issues.map((issue) => {
        if (!savedLimitIds.has(issue.id) || editedLimitIds.has(issue.id)) return issue;
        const { replacement_limit: _savedLimit, ...rest } = issue;
        return rest;
      });
      try {
        response = await libraryAuthorRevise({
          draft: { ...doc, issues: requestIssues },
          asset_id: receipt.asset_id,
          base_version: receipt.version,
          language: i18n.language || "en",
          choice: session.skipped ? "uncertain" : session.confirmedChoice || session.choice,
          note,
        });
      } catch (exc) {
        return {
          ok: false,
          code: "KDNA_WORK_BACKEND_UNAVAILABLE",
          error: exc instanceof Error ? exc.message : String(exc),
        };
      }
      if (!response.ok) return mapRevisionFailure(response);
      const success = mapRevisionSuccess(response);
      if (!success.ok || !success.entry) return success;
      const newReceipt = receiptFromResult(success, doc.title);
      if (!newReceipt)
        return { ok: false, code: "KDNA_WORK_ENTRY_MISSING", error: "the revision receipt could not be formed" };
      const { withdrawn_judgment_ids = [], replacement_limit_edits: _limitEdits, ...revisedDocument } = doc;
      const activeIssues = revisedDocument.issues.filter((issue) => !withdrawn_judgment_ids.includes(issue.id));
      const savedDoc: StudioDocument = {
        ...cloneDocument({ ...revisedDocument, issues: activeIssues }),
        version: success.version || doc.version,
        stage: "saved",
        assetId: receipt.asset_id,
        realSave: newReceipt,
      };
      setSessions((items) => items.map((item) => (item.id === sessionId ? { ...item, document: savedDoc } : item)));
      setLibraryRefreshKey((key) => key + 1);
      return success;
    } finally {
      realSaving.current.delete(sessionId);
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
      ...(ctx.libraryEntry && !protectedEntry(ctx.libraryEntry)
        ? {
            realSave: {
              asset_id: ctx.libraryEntry.asset_id,
              version: ctx.libraryEntry.version,
              title: ctx.libraryEntry.title || ctx.asset.title || ctx.libraryEntry.asset_id,
              file: ctx.libraryEntry.file || "",
              sha256: ctx.libraryEntry.asset_sha256 || ctx.libraryEntry.sha256 || "",
              saved_at: ctx.libraryEntry.added_at || new Date().toISOString(),
            },
          }
        : {}),
    };
  };

  const openPersonalSave = (
    document: StudioDocument,
    sessionId?: string,
    existing?: PersonalSaveReceipt,
    existingEntry?: LibraryAssetEntry,
  ) => {
    setPersonalLinkError("");
    setPersonalDraft({
      document: cloneDocument(document),
      origin: "studio",
      sessionId,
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
    if (personalDraft?.sessionId) {
      const sessionId = personalDraft.sessionId;
      setSessions((items) =>
        items.map((item) =>
          item.id === sessionId ? { ...item, document: { ...item.document, personalSave: receipt } } : item,
        ),
      );
    }
    setPersonalStateKey((key) => key + 1);
    setLibraryRefreshKey((key) => key + 1);
  };

  const sourceForPersonalEntry = (assetEntry: LibraryAssetEntry): PersonalDraft | null => {
    const session = sessions.find(
      (item) =>
        item.document.personalSave?.asset_id === assetEntry.asset_id &&
        item.document.personalSave.version === assetEntry.version,
    );
    if (session) {
      return {
        document: session.document,
        origin: "studio",
        sessionId: session.id,
        existing: session.document.personalSave,
        existingEntry: assetEntry,
        returnView: "real-detail",
      };
    }
    return null;
  };

  const reviseFromReader = (ctx: ReaderRevisionContext) => {
    if (ctx.libraryEntry && protectedEntry(ctx.libraryEntry)) {
      const existingSource = sourceForPersonalEntry(ctx.libraryEntry);
      if (existingSource) {
        openPersonalSave(
          existingSource.document,
          existingSource.sessionId,
          existingSource.existing,
          existingSource.existingEntry,
        );
        return;
      }
      const doc = buildStudioDocFromReader(ctx);
      openPersonalSave(doc, undefined, undefined, ctx.libraryEntry);
      return;
    }
    const doc = buildStudioDocFromReader(ctx);
    const id = `revision-${++serial.current}`;
    setSessions((items) => [
      ...items,
      { id, entry: "personal", intent: doc.title, example: false, document: doc, materials: [], notes: [] },
    ]);
    setCurrentId(id);
    setView("studio");
  };

  const savePublicToVaultFromReader = (ctx: ReaderRevisionContext) => {
    const doc = buildStudioDocFromReader(ctx);
    openPersonalSave(doc);
  };

  const openPersonalReader = (assetEntry: LibraryAssetEntry) => {
    setPersonalDraft(null);
    openLibraryEntryInReader(assetEntry);
  };

  const back = () =>
    setView(
      view === "create-input"
        ? "create"
        : view === "personal-save"
          ? personalDraft?.returnView || "manage"
          : "manage",
    );

  const saveNote = () => {
    const trimmed = noteInput.trim();
    if (!trimmed) return;
    const next: FragmentedNote[] = [
      { id: `note-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`, text: trimmed, createdAt: new Date().toISOString() },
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

  const distillNoteToStudio = (text: string) => {
    setEntry("materials");
    setPrefill({ text, nonce: ++serial.current });
    setView("create-input");
  };

  return (
    <div className="kdna-space kdna-studio-space" data-testid="kdna-space">
      <div className="kdna-workspace-content">
        {personalLinkError && (
          <p role="status" className="kdna-personal-error" data-testid="kdna-personal-link-error">
            {personalLinkError}
          </p>
        )}
        {active && view === "personal-save" && (
          <PageBack label={t("kdnaPersonal.cancel")} onClick={closePersonalSave} testId="kdna-personal-back" />
        )}
        {active && view === "real-detail" && (
          <>
            <PageBack label={t("kdnaReader.backToLibrary")} onClick={() => setView("manage")} testId="kdna-real-back" />
            <PageTitle>
              {(readerTabs.find((tab) => tab.tabId === activeReaderTabId) ?? readerTabs[readerTabs.length - 1])
                ?.title || t("kdnaSpace.pillarLibrary")}
            </PageTitle>
          </>
        )}
        {active && view !== "manage" && view !== "real-detail" && view !== "personal-save" && (
          <>
            <PageBack
              label={t(view === "create-input" ? "kdnaStudio.backCreateHome" : "kdnaStudio.backLibrary")}
              onClick={back}
              testId={view === "create-input" ? "kdna-back-creation-home" : undefined}
            />
            <PageTitle>
              {view === "notes"
                ? t("kdnaSpace.notesTitle")
                : view === "studio"
                  ? current?.document.title
                  : view === "create-input"
                    ? t(`kdnaStudio.starts.${entry}.title`)
                    : t("kdnaSpace.pillarStudio")}
            </PageTitle>
          </>
        )}

        {/* Pillar 1: Redesigned Judgment Asset Library (Default KDNA View) */}
        <section hidden={view !== "manage"} data-testid="kdna-manager" className="kdna-studio-library">
          <KdnaRealLibrarySection
            active={active && view === "manage"}
            refreshKey={libraryRefreshKey}
            onOpen={openLibraryEntryInReader}
            onOpenExternal={(descriptor) => openDescriptorsInReader([descriptor])}
            onCreate={() => setView("create")}
            onCreateSoul={() => {
              setEntry("personal");
              setView("create-input");
            }}
            onRerunTask={onRerunTask}
            openReaderTabCount={readerTabs.length}
            onReturnToReader={() => setView("real-detail")}
            onOpenLocalReader={() => setView("real-detail")}
            onLibraryMutated={() => {
              setLibraryRefreshKey((key) => key + 1);
              setPersonalStateKey((key) => key + 1);
            }}
          />
          <KdnaPersonalSection
            active={active && view === "manage"}
            ownerId={ownerId}
            refreshKey={libraryRefreshKey}
            stateKey={personalStateKey}
            onOpen={openLibraryEntryInReader}
            onCreate={() => setView("create")}
            onChanged={() => {
              setLibraryRefreshKey((key) => key + 1);
              setPersonalStateKey((key) => key + 1);
            }}
          />
        </section>

        {/* Pillar 2: Creation Studio */}
        {view === "create" && (
          <section
            className={`kdna-studio-home is-entry kdna-page-home${sessions.length ? " has-drafts" : ""}`}
            data-testid="kdna-creation"
          >
            {sessions.length > 0 && (
              <div className="kdna-studio-resume">
                <div>
                  <h2>{t("kdnaStudio.continue")}</h2>
                  <span>{t("kdnaStudio.savedWindow")}</span>
                </div>
                {sessions
                  .slice(-3)
                  .reverse()
                  .map((session) => (
                    <button
                      type="button"
                      key={session.id}
                      onClick={() => {
                        setCurrentId(session.id);
                        setView("studio");
                      }}
                      data-testid="kdna-resume"
                    >
                      <span className="kdna-studio-resume-icon">
                        <Icon name="pencil" size={18} />
                      </span>
                      <span>
                        <strong>{session.document.title}</strong>
                        <small>
                          {session.document.realSave
                            ? t("kdnaStudio.realSavedState")
                            : session.example
                              ? t("kdnaStudio.example")
                              : t(session.document.stage === "saved" ? "kdnaStudio.savedState" : "kdnaStudio.notStarted")}{" "}
                          · {t("kdnaStudio.topics")} {session.document.issues.length}
                        </small>
                      </span>
                      <Icon name="chevronRight" size={17} />
                    </button>
                  ))}
              </div>
            )}
            <div className="kdna-page-intro kdna-page-intro--center">
              {!sessions.length && (
                <LineIllustration
                  name={entry === "materials" ? "material-distillation" : "judgment-co-create"}
                  className="kdna-page-intro-illustration"
                />
              )}
              <h2 className="kdna-page-intro-title">{t("kdnaStudio.homeTitle")}</h2>
              <p className="kdna-page-intro-description">{t("kdnaStudio.homeIntro")}</p>
              <div className="kdna-studio-starts" aria-label={t("kdnaStudio.beginWith")}>
                {STARTS.map((start) => (
                  <button
                    type="button"
                    key={start.id}
                    onClick={() => startEntry(start.id)}
                    data-testid={`kdna-start-${start.id}`}
                  >
                    <Icon name={start.icon} size={19} />
                    <strong>{t(`kdnaStudio.starts.${start.id}.title`)}</strong>
                    <span>{t(`kdnaStudio.starts.${start.id}.hint`)}</span>
                  </button>
                ))}
              </div>
              <div className="kdna-studio-home-links">
                <button type="button" onClick={openExample} data-testid="kdna-example-start">
                  <Icon name="play" size={14} />
                  {t("kdnaStudio.sample")}
                  <Icon name="chevronRight" size={13} />
                </button>
                <span aria-hidden="true" />
                <button type="button" onClick={() => setView("manage")} data-testid="kdna-browse">
                  <Icon name="book" size={15} />
                  {t("kdnaSpace.pillarLibrary")}
                </button>
              </div>
            </div>
          </section>
        )}

        {view === "create-input" && (
          <section className="kdna-studio-entry-input" data-testid="kdna-creation-input">
            <p className="kdna-studio-entry-input-intro">{t(`kdnaStudio.starts.${entry}.description`)}</p>
            <div className="kdna-studio-home-composer" data-testid="kdna-intent-composer">
              {active && (
                <Composer
                  minimal
                  mode="discuss"
                  modeReady
                  configurationDisabled
                  model=""
                  connected
                  running={false}
                  retainedDraft={intentDraft}
                  draftIdentity="kdna-creation-intent"
                  dictationOwner="kdna-creation-intent"
                  placeholder={t("kdnaStudio.placeholder", {
                    example: t(`kdnaStudio.starts.${entry}.prompt`),
                  })}
                  prefill={prefill}
                  onPrefillConsumed={() => setPrefill(undefined)}
                  onSend={begin}
                  onInterrupt={() => {}}
                  onModeChange={() => {}}
                  onModelChange={() => {}}
                />
              )}
            </div>
            <p className="kdna-studio-entry-boundary">
              {t(entry === "materials" ? "kdnaStudio.materialInputBoundary" : "kdnaStudio.inputBoundary")}
            </p>
          </section>
        )}

        {sessions.map((session) => (
          <div
            key={session.id}
            className="kdna-studio-retained"
            hidden={view !== "studio" || currentId !== session.id}
          >
            <KdnaStudio
              active={active && view === "studio" && currentId === session.id}
              session={session}
              versions={[
                ...examples.filter((doc) => doc.stage === "saved"),
                ...sessions.filter((item) => item.id !== session.id).map((item) => item.document),
              ].filter((doc) => !doc.realSave && doc.id === session.document.id)}
              onRetryMaterial={(title) => void extractMaterial(session.id, title, session.intent)}
              onChange={updateSession}
              onExample={openExample}
              onSave={(doc) => saveRealDocument(session.id, doc)}
              onRevise={(doc, note) => reviseRealDocument(session.id, doc, note)}
              onSavePersonal={(doc) => openPersonalSave(doc, session.id)}
              onReadReal={(assetEntry) => openLibraryEntryInReader(assetEntry)}
            />
          </div>
        ))}

        {/* Pillar 3: Fragmented Notes (Wave 2 ready) */}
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
                          onClick={() => distillNoteToStudio(note.text)}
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
              defaultLabel=""
              onClose={closePersonalSave}
              onSaved={personalSaved}
              onOpenReader={openPersonalReader}
              onStateChanged={() => setPersonalStateKey((key) => key + 1)}
            />
          </section>
        )}

        {/* Pillar 4: Single Authoritative Embedded Reader (KdnaReaderTabs -> KdnaReaderHost) */}
        {(view === "real-detail" || readerTabs.length > 0) && (
          <section data-testid="kdna-real-detail" hidden={view !== "real-detail"}>
            <KdnaReaderTabs
              tabs={readerTabs}
              activeTabId={activeReaderTabId}
              recentShelf={recentShelf}
              onSelectTab={setActiveReaderTabId}
              onCloseTab={closeReaderTab}
              onUpdateTab={updateReaderTab}
              onOpenExternalFiles={(files) => openDescriptorsInReader(files)}
              onOpenShelfItem={openShelfItemInReader}
              onRemoveShelfItem={(key) => setRecentShelf(removeRecentShelf(key))}
              onStartTaskWithJudgment={onStartTask}
              onReviseAsset={reviseFromReader}
              onSavePublicToVault={savePublicToVaultFromReader}
              onImportedToVault={(assetEntry) => {
                setLibraryRefreshKey((key) => key + 1);
                setPersonalStateKey((key) => key + 1);
                openLibraryEntryInReader(assetEntry);
              }}
              onRerunTask={onRerunTask}
            />
          </section>
        )}
      </div>
    </div>
  );
}
