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
import { KdnaJudgmentInsights } from "./KdnaJudgmentInsights";
import { KdnaNotesView, type NotesStudioSeedPayload } from "./KdnaNotesView";
import type { AssetTaskRerunPayload } from "../api/kdnaFeedback";
import type { JourneyPreviewController } from "./KdnaJourneyPreview";
import type {
  ExternalReaderOpenInput,
  StartTaskJudgmentOptions,
} from "./KdnaEmbeddedReader/kdnaReaderTypes";

export type { CreationStudioSeed };

/**
 * Unified KDNA Mode shell.
 * Hosts the Judgment Asset Library, Judgment Drafts/Insights,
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
  initialSeed = null,
  onSeedConsumed,
  onSampleHandled,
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
  onCreateConversation?: () => void;
  onStartTask?: (asset: { path: string; name: string }, options?: StartTaskJudgmentOptions) => void;
  onRerunTask?: (payload: AssetTaskRerunPayload) => void;
}) {
  const { t } = useTranslation();
  const [workspaceView, setWorkspaceView] = useState("manage");
  const [panelOverlay, setPanelOverlay] = useState<"none" | "notes" | "insights">("none");
  const [notesEmpty, setNotesEmpty] = useState(true);
  const [studioSeed, setStudioSeed] = useState<CreationStudioSeed | null>(null);
  const [forwardedRequest, setForwardedRequest] = useState<KdnaWorkspaceRequest | undefined>(undefined);
  const [workspaceExternalOpen, setWorkspaceExternalOpen] = useState<
    { key: number; files: ExternalReaderOpenInput[] } | undefined
  >(undefined);

  const workspaceReqSeqRef = useRef(0);
  const extOpenSeqRef = useRef(0);

  const effectiveReportedView =
    panelOverlay === "notes" || panelOverlay === "insights"
      ? panelOverlay
      : workspaceView;

  useEffect(() => {
    onViewChange?.(effectiveReportedView);
  }, [effectiveReportedView, onViewChange]);

  // Route sidebar/App assetRequest into Notes/Insights overlay vs KdnaWorkspace pillars (consumed once per key).
  const handledAssetReqKey = useRef(0);
  useEffect(() => {
    if (!assetRequest?.key || assetRequest.key === handledAssetReqKey.current) return;
    handledAssetReqKey.current = assetRequest.key;
    onAssetRequestHandled?.(assetRequest.key);
    if ((assetRequest.view === "notes" || assetRequest.view === "insights") && !assetRequest.path) {
      setPanelOverlay(assetRequest.view);
    } else {
      setPanelOverlay("none");
      setForwardedRequest({ ...assetRequest, key: ++workspaceReqSeqRef.current });
    }
  }, [assetRequest, onAssetRequestHandled]);

  // Clear overlays and route explicitly when caller increments create / library / reader-jump / external-open keys.
  const prevCreateKey = useRef(0);
  useEffect(() => {
    if (openCreateKey > 0 && openCreateKey !== prevCreateKey.current) {
      prevCreateKey.current = openCreateKey;
      setPanelOverlay("none");
      setForwardedRequest({ key: ++workspaceReqSeqRef.current, view: "create" });
    }
  }, [openCreateKey]);

  const prevLibraryKey = useRef(0);
  useEffect(() => {
    if (openLibraryKey > 0 && openLibraryKey !== prevLibraryKey.current) {
      prevLibraryKey.current = openLibraryKey;
      setPanelOverlay("none");
      setForwardedRequest({ key: ++workspaceReqSeqRef.current, view: "manage" });
    }
  }, [openLibraryKey]);

  const prevReaderJumpKey = useRef(0);
  useEffect(() => {
    if (readerJumpRequest?.key && readerJumpRequest.key !== prevReaderJumpKey.current) {
      prevReaderJumpKey.current = readerJumpRequest.key;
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
    setPanelOverlay("none");
    setWorkspaceExternalOpen({
      key: ++extOpenSeqRef.current,
      files: externalOpenRequest.files,
    });
    onExternalOpenHandled?.(externalOpenRequest.key);
  }, [externalOpenRequest, onExternalOpenHandled]);

  // Clear Notes/Insights overlay whenever Creation Studio is launched via FeedbackToJudgmentSheet
  // or external seed handoff (even while KdnaPanel is hidden behind Work/Chat).
  useEffect(() => {
    const onOpenStudioEvent = () => {
      setPanelOverlay("none");
    };
    window.addEventListener("coworker:open-creation-studio", onOpenStudioEvent);
    return () => window.removeEventListener("coworker:open-creation-studio", onOpenStudioEvent);
  }, []);

  useEffect(() => {
    if (initialSeed) {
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
    setPanelOverlay("none");
    setForwardedRequest({ key: ++workspaceReqSeqRef.current, view: "manage" });
  }, []);

  const handleBackFromReader = useCallback(() => {
    setPanelOverlay("none");
  }, []);

  const handleAllReaderTabsClosed = useCallback(() => {
    setPanelOverlay("none");
  }, []);

  const handleStartCreationFromNotes = useCallback((seed: NotesStudioSeedPayload) => {
    setStudioSeed({
      startingPath: seed.startingPath,
      domainName: seed.domainName,
      noteItems: seed.noteItems,
      sourceAssetId: seed.sourceAssetId,
    });
    setPanelOverlay("none");
    setForwardedRequest({ key: ++workspaceReqSeqRef.current, view: "create" });
  }, []);

  const handleWorkspaceExternalHandled = useCallback((handledKey: number) => {
    setWorkspaceExternalOpen((prev) => (prev?.key === handledKey ? undefined : prev));
  }, []);

  const isReaderView = panelOverlay === "none" && workspaceView === "reader";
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
          : isReaderView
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
      {panelOverlay === "notes" && (
        <KdnaNotesView
          active={active && panelOverlay === "notes"}
          onStartCreationFromNotes={handleStartCreationFromNotes}
          onEmptyChange={setNotesEmpty}
        />
      )}

      {panelOverlay === "insights" && <KdnaJudgmentInsights active={active}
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
          onBackFromReader={handleBackFromReader}
          onAllReaderTabsClosed={handleAllReaderTabsClosed}
        />
      </div>
    </PageShell>
  );
}
