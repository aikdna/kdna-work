import { useCallback, useEffect, useRef, useState } from "react";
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
import { KdnaNotesView, type NotesStudioSeedPayload } from "./KdnaNotesView";
import type { SoulStatus } from "../api/soulMemoryNotes";
import type { AssetTaskRerunPayload } from "../api/kdnaFeedback";
import type { JourneyPreviewController } from "./KdnaJourneyPreview";
import type { ExternalReaderOpenInput, StartTaskJudgmentOptions } from "./KdnaEmbeddedReader/kdnaReaderTypes";

export type { CreationStudioSeed };

/**
 * Unified KDNA Mode shell.
 * Hosts the Judgment Asset Library, Soul KDNA Cognitive Mirror (Book #1),
 * Fragmented Notes (with AI Organize + 8s Undo), Creation Studio, and Embedded Reader Tabs.
 */
export function KdnaPanel({
  active = true,
  assetRequest,
  externalOpenRequest,
  onExternalOpenHandled,
  readerJumpRequest,
  onReaderJumpHandled,
  onAssetOpened,
  onViewChange,
  onReaderTabCountChange,
  openCreateKey = 0,
  openLibraryKey = 0,
  openSampleKey = 0,
  openSoulKey = 0,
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
  onCreateConversation?: () => void;
  onStartTask?: (asset: { path: string; name: string }, options?: StartTaskJudgmentOptions) => void;
  onRerunTask?: (payload: AssetTaskRerunPayload) => void;
}) {
  const { t } = useTranslation();
  const [workspaceView, setWorkspaceView] = useState("manage");
  const [manageKey, setManageKey] = useState(0);
  const [panelOverlay, setPanelOverlay] = useState<"none" | "soul" | "notes">("none");
  const [studioSeed, setStudioSeed] = useState<CreationStudioSeed | null>(null);
  const [seedCreateKey, setSeedCreateKey] = useState(0);
  const [soulReaderOpen, setSoulReaderOpen] = useState<{
    key: number;
    files: ExternalReaderOpenInput[];
  } | null>(null);

  const effectiveReportedView =
    panelOverlay === "notes"
      ? "notes"
      : panelOverlay === "soul"
        ? "manage"
        : workspaceView;

  useEffect(() => {
    onViewChange?.(effectiveReportedView);
  }, [effectiveReportedView, onViewChange]);

  // Route sidebar/App assetRequest into Notes overlay vs KdnaWorkspace pillars.
  const handledAssetReqKey = useRef(0);
  useEffect(() => {
    if (!assetRequest?.key || assetRequest.key === handledAssetReqKey.current) return;
    handledAssetReqKey.current = assetRequest.key;
    if (assetRequest.view === "notes" && !assetRequest.path) {
      setPanelOverlay("notes");
    } else {
      setPanelOverlay("none");
    }
  }, [assetRequest]);

  // Direct jump to Soul KDNA Cognitive Mirror from App (e.g. candidate pill or active-context chip).
  const handledSoulKey = useRef(0);
  useEffect(() => {
    if (openSoulKey > 0 && openSoulKey !== handledSoulKey.current) {
      handledSoulKey.current = openSoulKey;
      setPanelOverlay("soul");
      onSoulHandled?.();
    }
  }, [openSoulKey, onSoulHandled]);

  // Clear overlays when caller explicitly navigates to library, create, reader jump, or external file.
  const prevCreateKey = useRef(openCreateKey);
  useEffect(() => {
    if (openCreateKey !== prevCreateKey.current) {
      prevCreateKey.current = openCreateKey;
      if (openCreateKey > 0) setPanelOverlay("none");
    }
  }, [openCreateKey]);

  const prevLibraryKey = useRef(openLibraryKey);
  useEffect(() => {
    if (openLibraryKey !== prevLibraryKey.current) {
      prevLibraryKey.current = openLibraryKey;
      if (openLibraryKey > 0) setPanelOverlay("none");
    }
  }, [openLibraryKey]);

  useEffect(() => {
    if (readerJumpRequest?.key) setPanelOverlay("none");
  }, [readerJumpRequest?.key]);

  useEffect(() => {
    if (externalOpenRequest?.key && externalOpenRequest.files.length > 0) {
      setPanelOverlay("none");
    }
  }, [externalOpenRequest]);

  // Listen for Book #1 Soul KDNA clicks from KdnaRealLibrarySection even before/after prop handoff.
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
      setPanelOverlay("none");
    };
    window.addEventListener("coworker:open-creation-studio", onOpenStudioEvent);
    return () => window.removeEventListener("coworker:open-creation-studio", onOpenStudioEvent);
  }, []);

  useEffect(() => {
    if (initialSeed) setPanelOverlay("none");
  }, [initialSeed]);

  const handledSample = useRef(0);
  useEffect(() => {
    if (active && openSampleKey > 0 && openSampleKey !== handledSample.current) {
      handledSample.current = openSampleKey;
      onSampleHandled?.();
    }
  }, [active, openSampleKey, onSampleHandled]);

  const returnToLibrary = useCallback(() => {
    setPanelOverlay("none");
    setManageKey((key) => key + 1);
  }, []);

  const handleOpenSoul = useCallback(() => {
    setPanelOverlay("soul");
  }, []);

  const handleOpenSoulInReader = useCallback((file: ExternalReaderOpenInput) => {
    setPanelOverlay("none");
    setSoulReaderOpen((prev) => ({
      key: (prev?.key ?? 0) + 1,
      files: [file],
    }));
  }, []);

  const handleStartCreationFromNotes = useCallback((seed: NotesStudioSeedPayload) => {
    setStudioSeed({
      startingPath: seed.startingPath,
      domainName: seed.domainName,
      noteItems: seed.noteItems,
      sourceAssetId: seed.sourceAssetId,
    });
    setPanelOverlay("none");
    setSeedCreateKey((key) => key + 1);
  }, []);

  const workspaceRequest: KdnaWorkspaceRequest | undefined =
    seedCreateKey > 0 &&
    seedCreateKey + 200000 > (assetRequest?.key ?? 0) &&
    seedCreateKey + 200000 > openCreateKey + 100000
      ? { key: seedCreateKey + 200000, view: "create" }
      : openCreateKey > 0 && (!assetRequest?.key || openCreateKey > assetRequest.key)
        ? { key: openCreateKey + 100000, view: "create" }
        : assetRequest?.view === "notes"
          ? undefined
          : assetRequest;

  const mergedExternalOpen =
    soulReaderOpen && soulReaderOpen.files.length > 0 ? soulReaderOpen : externalOpenRequest;

  const handleExternalOpenHandled = useCallback(
    (handledKey: number) => {
      if (soulReaderOpen && soulReaderOpen.key === handledKey) {
        setSoulReaderOpen(null);
      } else {
        onExternalOpenHandled?.(handledKey);
      }
    },
    [soulReaderOpen, onExternalOpenHandled],
  );

  const isReaderView = panelOverlay === "none" && workspaceView === "reader";
  const isStudioView = panelOverlay === "none" && workspaceView === "studio";
  const showLibraryTrail = panelOverlay !== "none" || (workspaceView !== "manage" && !isReaderView);

  return (
    <PageShell
      preserveBodyTop
      testId="kdna-panel"
      width="max-w-6xl"
      className={`kdna-mode-shell${isStudioView ? " kdna-studio-shell" : isReaderView ? " kdna-reader-shell" : ""}`}
      trail={
        showLibraryTrail && (
          <button
            type="button"
            className="kdna-space-manage"
            data-testid="kdna-manage"
            onClick={returnToLibrary}
          >
            <Icon name="book" size={15} />
            {t("kdnaSpace.pillarLibrary")}
          </button>
        )
      }
    >
      {panelOverlay === "soul" && (
        <SoulKdnaScreen
          active={active && panelOverlay === "soul"}
          onBack={returnToLibrary}
          onOpenInReader={handleOpenSoulInReader}
          onStatusChanged={onSoulStatusChanged}
        />
      )}

      {panelOverlay === "notes" && (
        <KdnaNotesView
          active={active && panelOverlay === "notes"}
          onStartCreationFromNotes={handleStartCreationFromNotes}
        />
      )}

      <div hidden={panelOverlay !== "none"}>
        <KdnaWorkspace
          onViewChange={setWorkspaceView}
          onReaderTabCountChange={onReaderTabCountChange}
          active={active && panelOverlay === "none"}
          assetRequest={workspaceRequest}
          externalOpenRequest={mergedExternalOpen}
          onExternalOpenHandled={handleExternalOpenHandled}
          readerJumpRequest={readerJumpRequest}
          onReaderJumpHandled={onReaderJumpHandled}
          openLibraryKey={openLibraryKey + manageKey}
          onAssetOpened={onAssetOpened}
          ownerId={ownerId}
          onStartTask={onStartTask}
          onRerunTask={onRerunTask}
          initialSeed={studioSeed ?? initialSeed ?? null}
          onSeedConsumed={() => {
            if (studioSeed) setStudioSeed(null);
            else onSeedConsumed?.();
          }}
          onOpenSoul={handleOpenSoul}
        />
      </div>
    </PageShell>
  );
}
