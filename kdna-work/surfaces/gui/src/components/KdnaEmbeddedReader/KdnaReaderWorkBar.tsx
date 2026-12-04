import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type { LibraryAssetEntry } from "../../api";
import {
  listTasksUsingAsset,
  type AssetTaskAttributionResult,
  type AssetTaskRerunPayload,
} from "../../api/kdnaFeedback";
import type { AssetView, JudgmentView, WholeView } from "../../kdna-reader-core";
import { Icon } from "../Icon";
import type {
  ReaderRevisionContext,
  ReaderSourceDescriptor,
  StartTaskJudgmentOptions,
} from "./kdnaReaderTypes";

/**
 * Focused Work action bar inside the Embedded Reader:
 *   - Primary CTA: start a task with this judgment (or asset)
 *   - Compact `⋯` overflow menu: revise new version, tasks using this version
 *   - Optional leadingSlot (e.g. inline View Style quick switcher on 3D view)
 */
export function KdnaReaderWorkBar({
  asset,
  whole,
  currentJudgment,
  currentSectionTitle,
  descriptor,
  compact = false,
  inJudgmentMode,
  leadingSlot,
  onStartTaskWithJudgment,
  onReviseAsset,
  onRerunTask,
}: {
  asset: AssetView;
  whole: WholeView | null;
  currentJudgment: JudgmentView | null;
  currentSectionTitle?: string;
  descriptor: ReaderSourceDescriptor;
  compact?: boolean;
  inJudgmentMode?: boolean;
  leadingSlot?: ReactNode;
  onStartTaskWithJudgment?: (
    assetRef: { path: string; name: string },
    options?: StartTaskJudgmentOptions,
  ) => void;
  onReviseAsset?: (context: ReaderRevisionContext) => void;
  onSavePublicToVault?: (context: ReaderRevisionContext) => void;
  onImportedToVault?: (entry: LibraryAssetEntry) => void;
  onRerunTask?: (payload: AssetTaskRerunPayload) => void;
}) {
  const { t } = useTranslation();
  const libraryEntry =
    descriptor.kind === "library-public" || descriptor.kind === "library-protected"
      ? descriptor.entry
      : undefined;
  const isVaultAsset = descriptor.kind === "library-protected";
  const isJudgmentScope = inJudgmentMode ?? Boolean(currentJudgment);

  const [moreOpen, setMoreOpen] = useState(false);
  const [tasksOpen, setTasksOpen] = useState(false);
  const [tasksState, setTasksState] = useState<"idle" | "loading" | "ready" | "error">("idle");
  const [attribution, setAttribution] = useState<AssetTaskAttributionResult | null>(null);
  const moreWrapRef = useRef<HTMLDivElement | null>(null);
  const aliveRef = useRef(true);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (!moreOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (moreWrapRef.current && !moreWrapRef.current.contains(event.target as Node)) {
        setMoreOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMoreOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [moreOpen]);

  const assetId = libraryEntry?.asset_id || asset.id;
  const assetVersion = libraryEntry?.version || asset.version;

  const fetchTasks = useCallback(async () => {
    if (!assetId || !assetVersion) return;
    setTasksState("loading");
    try {
      const result = await listTasksUsingAsset(assetId, assetVersion);
      if (!aliveRef.current) return;
      if (result.ok) {
        setAttribution(result);
        setTasksState("ready");
      } else {
        setTasksState("error");
      }
    } catch {
      if (aliveRef.current) setTasksState("error");
    }
  }, [assetId, assetVersion]);

  const handleToggleTasks = () => {
    setMoreOpen(false);
    const next = !tasksOpen;
    setTasksOpen(next);
    if (next && (tasksState === "idle" || tasksState === "error")) {
      void fetchTasks();
    }
  };

  const handleStartTask = () => {
    if (!onStartTaskWithJudgment) return;
    onStartTaskWithJudgment(
      {
        path: libraryEntry?.file || asset.id,
        name: asset.title || asset.id,
      },
      {
        judgmentIds: currentJudgment ? [currentJudgment.id] : undefined,
        sectionId: currentSectionTitle,
        focusTitle: currentJudgment?.question || asset.title,
        assetId,
        assetVersion,
        assetEntry: libraryEntry,
      },
    );
  };

  const handleRevise = () => {
    setMoreOpen(false);
    onReviseAsset?.({
      asset,
      whole,
      currentJudgment,
      libraryEntry,
    });
  };

  const taskCount = attribution?.tasks?.length ?? 0;

  return (
    <section
      className={`kdna-reader-workbar${compact ? " is-compact" : ""}`}
      aria-label={t("kdnaReader.workBarAria")}
      data-testid="kdna-reader-workbar"
    >
      <div className="kdna-reader-workbar-row">
        {!compact && (
          <div className="kdna-reader-workbar-meta">
            <h2 className="kdna-reader-asset-title">{asset.title || asset.id}</h2>
            {assetVersion && <span className="kdna-reader-pill">v{assetVersion}</span>}
            {(asset.protected || isVaultAsset) && (
              <span className="kdna-reader-pill is-accent" data-testid="kdna-reader-protected-badge">
                <Icon name="shield" size={12} />
                {t("kdnaReader.protectedBadge")}
              </span>
            )}
          </div>
        )}

        <div className="kdna-reader-workbar-actions">
          {compact && (asset.protected || isVaultAsset) && (
            <span className="kdna-reader-pill is-accent" data-testid="kdna-reader-protected-badge">
              <Icon name="shield" size={12} />
              {t("kdnaReader.protectedBadge")}
            </span>
          )}
          {leadingSlot}
          {onStartTaskWithJudgment && (
            <button
              type="button"
              className="kdna-reader-btn is-primary"
              data-testid="kdna-reader-action-start-task"
              onClick={handleStartTask}
            >
              <Icon name="play" size={13} />
              {isJudgmentScope
                ? t("kdnaReader.actionStartTask")
                : t("kdnaReader.actionStartTaskAsset")}
            </button>
          )}

          <div className="kdna-reader-more-wrap" ref={moreWrapRef}>
            <button
              type="button"
              className={`kdna-reader-btn kdna-reader-more-trigger${moreOpen || tasksOpen ? " is-active" : ""}`}
              aria-expanded={moreOpen}
              aria-label={t("kdnaReader.actionMore")}
              title={t("kdnaReader.actionMore")}
              data-testid="kdna-reader-action-more"
              onClick={() => setMoreOpen((prev) => !prev)}
            >
              <Icon name="moreHorizontal" size={15} />
            </button>
            {moreOpen && (
              <div
                className="kdna-reader-overflow-menu"
                role="menu"
                aria-label={t("kdnaReader.actionMore")}
                data-testid="kdna-reader-more-menu"
              >
                {onReviseAsset && (
                  <button
                    type="button"
                    role="menuitem"
                    className="kdna-reader-overflow-item"
                    data-testid="kdna-reader-action-revise"
                    onClick={handleRevise}
                  >
                    <Icon name="pencil" size={13} />
                    <span>{t("kdnaReader.actionRevise")}</span>
                  </button>
                )}
                <button
                  type="button"
                  role="menuitem"
                  className="kdna-reader-overflow-item"
                  data-testid="kdna-reader-action-asset-tasks"
                  onClick={handleToggleTasks}
                >
                  <Icon name="clock" size={13} />
                  <span>{t("kdnaReader.actionAssetTasks")}</span>
                  {tasksState === "ready" && (
                    <span className="kdna-reader-pill">{taskCount}</span>
                  )}
                </button>
              </div>
            )}
          </div>
        </div>
      </div>

      {tasksOpen && (
        <div className="kdna-reader-drawer" data-testid="kdna-reader-tasks-drawer">
          <div className="kdna-reader-drawer-head">
            <h4>{t("kdnaReader.actionAssetTasks")}</h4>
            <button
              type="button"
              className="kdna-reader-btn"
              onClick={() => setTasksOpen(false)}
            >
              {t("kdnaReader.close")}
            </button>
          </div>
          {tasksState === "loading" && <p className="reading-note">{t("kdnaReader.tasksLoading")}</p>}
          {tasksState === "error" && (
            <p className="kdna-reader-status-banner is-error" role="alert">
              {t("kdnaReader.tasksError")}
            </p>
          )}
          {tasksState === "ready" && attribution && (
            attribution.tasks.length === 0 ? (
              <p className="reading-note" data-testid="kdna-reader-tasks-empty">
                {t("kdnaReader.tasksEmpty")}
              </p>
            ) : (
              <ul className="kdna-reader-task-list">
                {attribution.tasks.map((task) => {
                  const citedCurrent = Boolean(
                    currentJudgment && task.judgment_ids.includes(currentJudgment.id),
                  );
                  return (
                    <li
                      key={task.task_id}
                      className={`kdna-reader-task-row${citedCurrent ? " is-cited" : ""}`}
                      data-testid="kdna-reader-task-row"
                      data-cited-current={String(citedCurrent)}
                    >
                      <div>
                        <strong>{task.text || task.task_id}</strong>{" "}
                        <span className="kdna-reader-pill">
                          {task.effective
                            ? t("kdnaReader.tasksEffectiveBadge")
                            : t("kdnaReader.tasksAuthorizedBadge")}
                        </span>
                        {citedCurrent && (
                          <>
                            {" "}
                            <span className="kdna-reader-pill is-accent">
                              {t("kdnaReader.tasksCitedBadge")}
                            </span>
                          </>
                        )}
                      </div>
                      {onRerunTask && (
                        <button
                          type="button"
                          className="kdna-reader-btn"
                          data-testid="kdna-reader-task-rerun"
                          onClick={() => onRerunTask(task.rerun_payload)}
                        >
                          {t("kdnaReader.tasksRerun")}
                        </button>
                      )}
                    </li>
                  );
                })}
              </ul>
            )
          )}
        </div>
      )}
    </section>
  );
}
