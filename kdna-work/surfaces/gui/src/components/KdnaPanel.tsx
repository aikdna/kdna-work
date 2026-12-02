import { useEffect, useState } from "react";
import { KdnaBrowseView } from "./KdnaBrowseView";
import { KdnaCreateForm } from "./KdnaCreateForm";
import { KdnaMcpPanel } from "./KdnaMcpPanel";
import { KdnaLineageView } from "./KdnaLineageView";
import { PacksContent } from "./PacksView";
import { PackDetail } from "./PackDetail";
import { Icon } from "./Icon";
import { PageShell, PageBack } from "./PageShell";
import { useTranslation } from "react-i18next";
import { KdnaWorkspace, type KdnaWorkspaceRequest } from "./KdnaWorkspace";
import type { AssetTaskRerunPayload } from "../api/kdnaFeedback";
import type { JourneyPreviewController } from "./KdnaJourneyPreview";
import type { ExternalReaderOpenInput, StartTaskJudgmentOptions } from "./KdnaEmbeddedReader/kdnaReaderTypes";

// Default KDNA workspace: creation, co-authoring, library and reading preview.
// Existing explicit sample/manual/MCP/lineage routes remain isolated here; the
// new workspace does not activate assets or invoke those integration actions.
type PanelView = "workspace" | "browse" | "create" | "mcp" | "lineage" | "library" | "pack";

export function KdnaPanel({
  journey,
  active = true,
  assetRequest,
  externalOpenRequest,
  onExternalOpenHandled,
  onAssetOpened,
  onViewChange,
  onSampleHandled,
  openCreateKey = 0,
  openLibraryKey = 0,
  openBrowseKey = 0,
  openSampleKey = 0,
  onCreateConversation,
  onStartTask,
  onRerunTask,
  ownerId = "",
}: {
  onViewChange?: (view: string) => void;
  journey?: JourneyPreviewController;
  active?: boolean;
  /** Stable signed-in identity for non-secret personal-encryption bookkeeping. */
  ownerId?: string;
  onSampleHandled?: () => void;
  assetRequest?: KdnaWorkspaceRequest;
  externalOpenRequest?: { key: number; files: ExternalReaderOpenInput[] };
  onExternalOpenHandled?: (key: number) => void;
  onAssetOpened?: (asset: {path: string; name: string}) => void;
  openCreateKey?: number;
  openLibraryKey?: number;
  // Explicit management of an existing activation. Reads the retained browser;
  // loading and activation still require their own user actions.
  openBrowseKey?: number;
  // Onboarding「判断生效」时刻: bump → auto-run the same loadSample chain the
  // welcome's "Load sample" button drives (install → inspect/validate → the
  // explicit activation gate). The user still confirms activation; nothing is
  // silent. Runs once per bump (guarded in KdnaBrowseView).
  openSampleKey?: number;
  // Creation doorway hands off to a conversation task (baseline §3.1); the
  // manual form stays reachable from the modal's secondary link.
  onCreateConversation?: () => void;
  // 「用一份判断去开始任务」: the app jumps to the conversation and prefills the composer (D2 rev).
  onStartTask?: (asset: { path: string; name: string }, options?: StartTaskJudgmentOptions) => void;
  // K14 bidirectional attribution: re-run a prior task with a selected asset version.
  onRerunTask?: (payload: AssetTaskRerunPayload) => void;
}) {
  const { t } = useTranslation();
  const [view, setView] = useState<PanelView>("workspace");
  const [workspaceView, setWorkspaceView] = useState("home");
  const [manageKey, setManageKey] = useState(0);
  const [packName, setPackName] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);

  useEffect(() => { onViewChange?.(view === "workspace" ? workspaceView : view === "create" ? "create" : "manage"); }, [view, workspaceView, onViewChange]);

  // Deep link from the rail's empty state ("create a new judgment").
  useEffect(() => {
    if (openCreateKey > 0) setView("create");
  }, [openCreateKey]);
  // Deep link from the empty rail's library door: the library lives
  // UNDER the KDNA home (owner calibration 2026-08-07), not as a parallel surface.
  useEffect(() => {
    if (openLibraryKey > 0) setView("workspace");
  }, [openLibraryKey]);

  useEffect(() => { if (assetRequest?.key) setView("workspace"); }, [assetRequest]);
  useEffect(() => { if (externalOpenRequest?.key) setView("workspace"); }, [externalOpenRequest]);
  useEffect(() => { if (openSampleKey > 0) setView("browse"); }, [openSampleKey]);
  useEffect(() => { if (openBrowseKey > 0) setView("browse"); }, [openBrowseKey]);

  return (
    // `kdna-panel` is the panel's addressable root (step 10 / D20): the rail's mode switch has to
    // prove it landed on THIS existing surface, and every panel view renders inside it, so one id
    // covers browse / create / library / mcp / lineage / pack.
    <PageShell preserveBodyTop testId="kdna-panel" width="max-w-6xl" className={`kdna-mode-shell${view === "workspace" && workspaceView === "journey" ? " kdna-journey-shell" : view === "workspace" && workspaceView === "studio" ? " kdna-studio-shell" : view === "workspace" && workspaceView === "home" ? " kdna-welcome-shell" : ""}`} trail={
      (view !== "workspace" || (workspaceView !== "manage" && workspaceView !== "home" && workspaceView !== "journey" && workspaceView !== "domains" && workspaceView !== "insights")) && <button type="button" className="kdna-space-manage" data-testid="kdna-manage"
        onClick={() => { setView("workspace"); setManageKey(key => key + 1); }}>
        <Icon name="book" size={15} />{t("kdnaStudio.library")}
      </button>
    }>
      {(view === "library" || (view === "browse" && !selected)) && <PageBack label={t("kdnaSpace.home")} testId="kdna-back-assets" onClick={() => setView("workspace")} />}
      <div hidden={view !== "workspace"}>
        <KdnaWorkspace
          journey={journey}
          onViewChange={setWorkspaceView}
          active={active && view === "workspace"}
          assetRequest={assetRequest}
          externalOpenRequest={externalOpenRequest}
          onExternalOpenHandled={onExternalOpenHandled}
          openLibraryKey={openLibraryKey + manageKey}
          onAssetOpened={onAssetOpened}
          ownerId={ownerId}
          onStartTask={onStartTask}
          onRerunTask={onRerunTask}
          onOpenLegacyBrowse={() => setView("browse")}
        />
      </div>
      <div hidden={view !== "browse"}>
        <KdnaBrowseView active={active && view === "browse"}
          onAssetOpened={onAssetOpened} onSampleHandled={onSampleHandled} openSampleKey={openSampleKey}
          onCreateConversation={onCreateConversation} onStartTask={onStartTask}
          onOpenCreate={() => setView("create")} onOpenLibrary={() => setView("library")}
          onOpenMcp={() => setView("mcp")} onOpenLineage={() => setView("lineage")} onSelect={setSelected} />
      </div>
      {view === "library" ? (
        <PacksContent compact
          onOpenPack={(n) => {
            setPackName(n);
            setView("pack");
          }}
        />
      ) : view === "pack" && packName ? (
        <PackDetail embedded name={packName} onBack={() => setView("library")} />
      ) : view === "create" ? (
        <KdnaCreateForm
          onClose={() => setView("browse")}
          // Returning to the retained browse view refreshes its data.
          onCreated={() => {}}
        />
      ) : view === "mcp" ? (
        <KdnaMcpPanel onBack={() => setView("browse")} />
      ) : view === "lineage" && selected ? (
        <KdnaLineageView asset={selected} onBack={() => setView("browse")} />
      ) : null}
    </PageShell>
  );
}
