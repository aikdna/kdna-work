import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";
import { PageShell } from "./PageShell";
import { KdnaWorkspace, type KdnaReaderJumpRequest, type KdnaWorkspaceRequest } from "./KdnaWorkspace";
import type { AssetTaskRerunPayload } from "../api/kdnaFeedback";
import type { JourneyPreviewController } from "./KdnaJourneyPreview";
import type { ExternalReaderOpenInput, StartTaskJudgmentOptions } from "./KdnaEmbeddedReader/kdnaReaderTypes";

/**
 * Unified KDNA Mode shell.
 * Hosts the single KDNA Workspace (Judgment Asset Library, Creation Studio,
 * Fragmented Notes, and Embedded Reader Tabs) without legacy browse/preview clutter.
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
  onSampleHandled?: () => void;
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
  onCreateConversation?: () => void;
  onStartTask?: (asset: { path: string; name: string }, options?: StartTaskJudgmentOptions) => void;
  onRerunTask?: (payload: AssetTaskRerunPayload) => void;
}) {
  const { t } = useTranslation();
  const [workspaceView, setWorkspaceView] = useState("manage");
  const [manageKey, setManageKey] = useState(0);

  useEffect(() => {
    onViewChange?.(workspaceView);
  }, [workspaceView, onViewChange]);

  const effectiveRequest: KdnaWorkspaceRequest | undefined =
    openCreateKey > 0 && (!assetRequest?.key || openCreateKey > assetRequest.key)
      ? { key: openCreateKey + 100000, view: "create" }
      : assetRequest;

  const handledSample = useRef(0);
  useEffect(() => {
    if (active && openSampleKey > 0 && openSampleKey !== handledSample.current) {
      handledSample.current = openSampleKey;
      onSampleHandled?.();
    }
  }, [active, openSampleKey, onSampleHandled]);

  return (
    <PageShell
      preserveBodyTop
      testId="kdna-panel"
      width="max-w-6xl"
      className={`kdna-mode-shell${workspaceView === "studio" ? " kdna-studio-shell" : ""}`}
      trail={
        workspaceView !== "manage" && (
          <button
            type="button"
            className="kdna-space-manage"
            data-testid="kdna-manage"
            onClick={() => setManageKey((key) => key + 1)}
          >
            <Icon name="book" size={15} />
            {t("kdnaSpace.pillarLibrary")}
          </button>
        )
      }
    >
      <KdnaWorkspace
        onViewChange={setWorkspaceView}
        onReaderTabCountChange={onReaderTabCountChange}
        active={active}
        assetRequest={effectiveRequest}
        externalOpenRequest={externalOpenRequest}
        onExternalOpenHandled={onExternalOpenHandled}
        readerJumpRequest={readerJumpRequest}
        onReaderJumpHandled={onReaderJumpHandled}
        openLibraryKey={openLibraryKey + manageKey}
        onAssetOpened={onAssetOpened}
        ownerId={ownerId}
        onStartTask={onStartTask}
        onRerunTask={onRerunTask}
      />
    </PageShell>
  );
}
