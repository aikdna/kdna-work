import { useCallback, useEffect, useRef, useState, type ChangeEvent } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";
import { PageShell } from "./PageShell";
import {
  KdnaWorkspace,
  type CreationStudioSeed,
  type KdnaReaderJumpRequest,
  type KdnaWorkspaceRequest,
} from "./KdnaWorkspace";
import { SoulKdnaScreen } from "./SoulKdnaScreen";
import { KdnaJudgmentInsights } from "./KdnaJudgmentInsights";
import { KdnaNotesView, type NotesStudioSeedPayload } from "./KdnaNotesView";
import { claimKdnaDialog, isTauri } from "../tauri";
import { readDroppedKdnaFiles } from "../openFile";
import type { SoulStatus } from "../api/soulMemoryNotes";
import type { AssetTaskRerunPayload } from "../api/kdnaFeedback";
import type { JourneyPreviewController } from "./KdnaJourneyPreview";
import {
  sanitizeReaderFileName,
  type ExternalReaderOpenInput,
  type StartTaskJudgmentOptions,
} from "./KdnaEmbeddedReader/kdnaReaderTypes";

export type { CreationStudioSeed };

/**
 * Unified KDNA Mode shell.
 * Hosts the Judgment Asset Library, Soul KDNA Cognitive Mirror,
 * Fragmented Notes (with AI Organize + 8s Undo), Creation Studio, and Embedded Reader Tabs.
 */
export function KdnaPanel({
  active = true,
  assetRequest,
  onAssetRequestHandled,
  externalOpenRequest,
  onExternalOpenHandled,
  readerJumpRequest,
  onReaderJumpHandled,
  onAssetOpened,
  onViewChange,
  onReaderTabCountChange,
  journey,
  openCreateKey = 0,
  openLibraryKey = 0,
  openSampleKey = 0,
  openSoulKey = 0,
  soulFocusTopic = null,
  initialSeed = null,
  onSeedConsumed,
  onSampleHandled,
  onSoulHandled,
  onSoulStatusChanged,
  onStartTask,
  onRerunTask,
  ownerId = "",
}: {
  onViewChange?: (view: string) => void;
  onReaderTabCountChange?: (count: number) => void;
  journey?: JourneyPreviewController;
  active?: boolean;
  /** Stable signed-in identity for non-secret personal-encryption bookkeeping. */
  ownerId?: string;
  initialSeed?: CreationStudioSeed | null;
  onSeedConsumed?: () => void;
  onSampleHandled?: () => void;
  onSoulHandled?: () => void;
  onSoulStatusChanged?: (status: SoulStatus) => void;
  assetRequest?: KdnaWorkspaceRequest;
  onAssetRequestHandled?: (key: number) => void;
  externalOpenRequest?: { key: number; files: ExternalReaderOpenInput[] };
  onExternalOpenHandled?: (key: number) => void;
  readerJumpRequest?: KdnaReaderJumpRequest;
  onReaderJumpHandled?: (key: number) => void;
  onAssetOpened?: (asset: { path: string; name: string }) => void;
  openCreateKey?: number;
  openLibraryKey?: number;
  openBrowseKey?: number;
  openSampleKey?: number;
  openSoulKey?: number;
  soulFocusTopic?: { key: number; topicId: string | null } | null;
  onCreateConversation?: () => void;
  onStartTask?: (asset: { path: string; name: string }, options?: StartTaskJudgmentOptions) => void;
  onRerunTask?: (payload: AssetTaskRerunPayload) => void;
}) {
  const { t } = useTranslation();
  const [workspaceView, setWorkspaceView] = useState("manage");
  const [panelOverlay, setPanelOverlay] = useState<"none" | "soul" | "notes" | "insights">("none");
  const [notesEmpty, setNotesEmpty] = useState(true);
  const [studioSeed, setStudioSeed] = useState<CreationStudioSeed | null>(null);
  const [forwardedRequest, setForwardedRequest] = useState<KdnaWorkspaceRequest | undefined>(undefined);
  const [workspaceExternalOpen, setWorkspaceExternalOpen] = useState<
    { key: number; files: ExternalReaderOpenInput[] } | undefined
  >(undefined);

  const workspaceReqSeqRef = useRef(0);
  const extOpenSeqRef = useRef(0);
  const readerReturnTargetRef = useRef<"library" | "soul">("library");
  const localFileInputRef = useRef<HTMLInputElement | null>(null);

  const effectiveReportedView =
    panelOverlay === "notes" || panelOverlay === "insights"
      ? panelOverlay
      : panelOverlay === "soul"
        ? "manage"
        : workspaceView;

  useEffect(() => {
    onViewChange?.(effectiveReportedView);
  }, [effectiveReportedView, onViewChange]);

  // Route sidebar/App assetRequest into Notes overlay vs KdnaWorkspace pillars (consumed once per key).
  const handledAssetReqKey = useRef(0);
  useEffect(() => {
    if (!assetRequest?.key || assetRequest.key === handledAssetReqKey.current) return;
    handledAssetReqKey.current = assetRequest.key;
    onAssetRequestHandled?.(assetRequest.key);
    readerReturnTargetRef.current = "library";
    if ((assetRequest.view === "notes" || assetRequest.view === "insights") && !assetRequest.path) {
      setPanelOverlay(assetRequest.view);
    } else {
      setPanelOverlay("none");
      setForwardedRequest({ ...assetRequest, key: ++workspaceReqSeqRef.current });
    }
  }, [assetRequest, onAssetRequestHandled]);

  // Direct jump to Soul KDNA Cognitive Mirror from App (e.g. candidate pill or active-context chip).
  const handledSoulKey = useRef(0);
  useEffect(() => {
    if (openSoulKey > 0 && openSoulKey !== handledSoulKey.current) {
      handledSoulKey.current = openSoulKey;
      setPanelOverlay("soul");
      onSoulHandled?.();
    }
  }, [openSoulKey, onSoulHandled]);

  // Clear overlays and route explicitly when caller increments create / library / reader-jump / external-open keys.
  const prevCreateKey = useRef(0);
  useEffect(() => {
    if (openCreateKey > 0 && openCreateKey !== prevCreateKey.current) {
      prevCreateKey.current = openCreateKey;
      readerReturnTargetRef.current = "library";
      setPanelOverlay("none");
      setForwardedRequest({ key: ++workspaceReqSeqRef.current, view: "create" });
    }
  }, [openCreateKey]);

  const prevLibraryKey = useRef(0);
  useEffect(() => {
    if (openLibraryKey > 0 && openLibraryKey !== prevLibraryKey.current) {
      prevLibraryKey.current = openLibraryKey;
      readerReturnTargetRef.current = "library";
      setPanelOverlay("none");
      setForwardedRequest({ key: ++workspaceReqSeqRef.current, view: "manage" });
    }
  }, [openLibraryKey]);

  const prevReaderJumpKey = useRef(0);
  useEffect(() => {
    if (readerJumpRequest?.key && readerJumpRequest.key !== prevReaderJumpKey.current) {
      prevReaderJumpKey.current = readerJumpRequest.key;
      readerReturnTargetRef.current = "library";
      setPanelOverlay("none");
    }
  }, [readerJumpRequest?.key]);

  const handledAppExternalKey = useRef(0);
  useEffect(() => {
    if (
      !externalOpenRequest?.key ||
      !externalOpenRequest.files.length ||
      externalOpenRequest.key === handledAppExternalKey.current
    ) {
      return;
    }
    handledAppExternalKey.current = externalOpenRequest.key;
    readerReturnTargetRef.current = "library";
    setPanelOverlay("none");
    setWorkspaceExternalOpen({
      key: ++extOpenSeqRef.current,
      files: externalOpenRequest.files,
    });
    onExternalOpenHandled?.(externalOpenRequest.key);
  }, [externalOpenRequest, onExternalOpenHandled]);

  // Listen for Soul KDNA card clicks from KdnaRealLibrarySection even before/after prop handoff.
  useEffect(() => {
    const onOpenSoulEvent = (event: Event) => {
      if (!active) return;
      event.preventDefault();
      setPanelOverlay("soul");
    };
    window.addEventListener("coworker:open-soul-kdna", onOpenSoulEvent);
    return () => window.removeEventListener("coworker:open-soul-kdna", onOpenSoulEvent);
  }, [active]);

  // Clear Soul/Notes overlay whenever Creation Studio is launched via FeedbackToJudgmentSheet
  // or external seed handoff (even while KdnaPanel is hidden behind Work/Chat).
  useEffect(() => {
    const onOpenStudioEvent = () => {
      readerReturnTargetRef.current = "library";
      setPanelOverlay("none");
    };
    window.addEventListener("coworker:open-creation-studio", onOpenStudioEvent);
    return () => window.removeEventListener("coworker:open-creation-studio", onOpenStudioEvent);
  }, []);

  useEffect(() => {
    if (initialSeed) {
      readerReturnTargetRef.current = "library";
      setPanelOverlay("none");
    }
  }, [initialSeed]);

  const handledSample = useRef(0);
  useEffect(() => {
    if (active && openSampleKey > 0 && openSampleKey !== handledSample.current) {
      handledSample.current = openSampleKey;
      onSampleHandled?.();
    }
  }, [active, openSampleKey, onSampleHandled]);

  const returnToLibrary = useCallback(() => {
    readerReturnTargetRef.current = "library";
    setPanelOverlay("none");
    setForwardedRequest({ key: ++workspaceReqSeqRef.current, view: "manage" });
  }, []);

  const handleOpenSoul = useCallback(() => {
    setPanelOverlay("soul");
  }, []);

  const handleOpenSoulInReader = useCallback((file: ExternalReaderOpenInput) => {
    readerReturnTargetRef.current = "soul";
    setPanelOverlay("none");
    setWorkspaceExternalOpen({
      key: ++extOpenSeqRef.current,
      files: [file],
    });
  }, []);

  const handlePickLocalKdna = useCallback(async () => {
    if (isTauri()) {
      const claimed = await claimKdnaDialog();
      if (claimed.length > 0) {
        readerReturnTargetRef.current = "library";
        setPanelOverlay("none");
        setWorkspaceExternalOpen({
          key: ++extOpenSeqRef.current,
          files: claimed.map((file) => ({
            kind: "selection" as const,
            selectionId: file.selectionId,
            fileName: sanitizeReaderFileName(file.fileName),
            sizeBytes: file.sizeBytes,
            sha256: file.sha256,
          })),
        });
      }
      return;
    }
    localFileInputRef.current?.click();
  }, []);

  const handleLocalFileInputChange = useCallback(async (event: ChangeEvent<HTMLInputElement>) => {
    const files = event.target.files;
    if (!files?.length) return;
    const loaded = await readDroppedKdnaFiles(files);
    event.target.value = "";
    if (loaded.length > 0) {
      readerReturnTargetRef.current = "library";
      setPanelOverlay("none");
      setWorkspaceExternalOpen({
        key: ++extOpenSeqRef.current,
        files: loaded.map((item) => ({
          kind: "bytes" as const,
          fileName: sanitizeReaderFileName(item.name),
          bytes: item.bytes,
        })),
      });
    }
  }, []);

  const handleBackFromReader = useCallback(() => {
    if (readerReturnTargetRef.current === "soul") {
      readerReturnTargetRef.current = "library";
      setPanelOverlay("soul");
    } else {
      setPanelOverlay("none");
    }
  }, []);

  const handleAllReaderTabsClosed = useCallback(() => {
    readerReturnTargetRef.current = "library";
    setPanelOverlay("none");
  }, []);

  const handleStartCreationFromNotes = useCallback((seed: NotesStudioSeedPayload) => {
    setStudioSeed({
      startingPath: seed.startingPath,
      domainName: seed.domainName,
      noteItems: seed.noteItems,
      sourceAssetId: seed.sourceAssetId,
    });
    readerReturnTargetRef.current = "library";
    setPanelOverlay("none");
    setForwardedRequest({ key: ++workspaceReqSeqRef.current, view: "create" });
  }, []);

  const handleWorkspaceExternalHandled = useCallback((handledKey: number) => {
    setWorkspaceExternalOpen((prev) => (prev?.key === handledKey ? undefined : prev));
  }, []);

  const isReaderView = panelOverlay === "none" && workspaceView === "reader";
  const isSoulView = panelOverlay === "soul";
  const isJourneyView = panelOverlay === "none" && workspaceView === "journey";
  const isPreviewView = panelOverlay === "none" && workspaceView === "journey-preview";
  const isStudioView = panelOverlay === "none" && workspaceView === "studio";
  const isCenteredView =
    (panelOverlay === "none" && (workspaceView === "create" || workspaceView === "create-input")) ||
    (panelOverlay === "notes" && notesEmpty);
  const showLibraryTrail =
    panelOverlay === "notes" ||
    (panelOverlay === "none" && workspaceView !== "manage" && !isReaderView && !isJourneyView && !isPreviewView);

  return (
    <PageShell
      preserveBodyTop
      centered={isCenteredView}
      testId="kdna-panel"
      width="max-w-6xl"
      className={`kdna-mode-shell${
        isStudioView
          ? " kdna-studio-shell"
          : isReaderView || isSoulView
            ? " kdna-reader-shell"
            : isJourneyView
              ? " kdna-journey-shell"
            : ""
      }`}
      trail={
        showLibraryTrail && (
          <button
            type="button"
            className="kdna-space-manage"
            data-testid="kdna-manage"
            onClick={returnToLibrary}
          >
            <Icon name="file" size={15} />
            {t("kdnaSpace.pillarLibrary")}
          </button>
        )
      }
    >
      <input
        ref={localFileInputRef}
        type="file"
        accept=".kdna"
        multiple
        hidden
        data-testid="kdna-panel-local-file-input"
        onChange={(event) => void handleLocalFileInputChange(event)}
      />

      {panelOverlay === "soul" && (
        <SoulKdnaScreen
          active={active && panelOverlay === "soul"}
          initialTopicId={soulFocusTopic?.topicId ?? null}
          initialTopicKey={soulFocusTopic?.key ?? 0}
          onBack={returnToLibrary}
          onOpenInReader={handleOpenSoulInReader}
          onOpenLocalKdna={() => void handlePickLocalKdna()}
          onStatusChanged={onSoulStatusChanged}
        />
      )}

      {panelOverlay === "notes" && (
        <KdnaNotesView
          active={active && panelOverlay === "notes"}
          onStartCreationFromNotes={handleStartCreationFromNotes}
          onEmptyChange={setNotesEmpty}
        />
      )}

      {panelOverlay === "insights" && <KdnaJudgmentInsights active={active} onSoulStatusChanged={onSoulStatusChanged}
        onOpenInStudio={seed=>{setStudioSeed(seed);setPanelOverlay("none");}}/>}

      <div hidden={panelOverlay !== "none"}>
        <KdnaWorkspace
          onViewChange={setWorkspaceView}
          onReaderTabCountChange={onReaderTabCountChange}
          active={active && panelOverlay === "none"}
          assetRequest={forwardedRequest}
          externalOpenRequest={workspaceExternalOpen}
          onExternalOpenHandled={handleWorkspaceExternalHandled}
          readerJumpRequest={readerJumpRequest}
          onReaderJumpHandled={onReaderJumpHandled}
          onAssetOpened={onAssetOpened}
          ownerId={ownerId}
          journey={journey}
          onStartTask={onStartTask}
          onRerunTask={onRerunTask}
          initialSeed={studioSeed ?? initialSeed ?? null}
          onSeedConsumed={() => {
            if (studioSeed) setStudioSeed(null);
            else onSeedConsumed?.();
          }}
          onOpenSoul={handleOpenSoul}
          onBackFromReader={handleBackFromReader}
          onAllReaderTabsClosed={handleAllReaderTabsClosed}
        />
      </div>
    </PageShell>
  );
}
