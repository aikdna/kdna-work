import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import {
  libraryProtectedImport,
  type LibraryAssetEntry,
  type ProtectedCreateResult,
} from "../../api";
import {
  listTasksUsingAsset,
  type AssetTaskAttributionResult,
  type AssetTaskRerunPayload,
} from "../../api/kdnaFeedback";
import { pickAssetFile } from "../../tauri";
import type { AssetView, JudgmentView, WholeView } from "../../kdna-reader-core";
import { personalErrorKey } from "../KdnaPersonalCopy";
import { Icon } from "../Icon";
import type {
  ReaderRevisionContext,
  ReaderSourceDescriptor,
  StartTaskJudgmentOptions,
} from "./kdnaReaderTypes";

/**
 * Work's four exclusive superset actions above the reading stage:
 *   1. Start task with this judgment -> upgraded `startTaskWithJudgment`
 *   2. Revise new version -> opens Work's authoring/revision flow
 *   3. Add to personal encrypted vault -> re-wraps external password `.kdna`
 *      via `POST /v1/library/protected-import` (zero plaintext on disk) or
 *      opens `KdnaPersonalSavePanel` for public assets
 *   4. Tasks using this version -> queries `GET /v1/kdna/attribution/asset-tasks`
 *      and supports `onRerunTask`
 */
export function KdnaReaderWorkBar({
  asset,
  whole,
  currentJudgment,
  currentSectionTitle,
  descriptor,
  compact = false,
  leadingSlot,
  onStartTaskWithJudgment,
  onReviseAsset,
  onSavePublicToVault,
  onImportedToVault,
  onRerunTask,
}: {
  asset: AssetView;
  whole: WholeView | null;
  currentJudgment: JudgmentView | null;
  currentSectionTitle?: string;
  descriptor: ReaderSourceDescriptor;
  compact?: boolean;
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
  const isExternalProtected =
    (descriptor.kind === "selection" || descriptor.kind === "bytes") && asset.protected === true;

  const [tasksOpen, setTasksOpen] = useState(false);
  const [tasksState, setTasksState] = useState<"idle" | "loading" | "ready" | "error">("idle");
  const [attribution, setAttribution] = useState<AssetTaskAttributionResult | null>(null);

  const [vaultDrawerOpen, setVaultDrawerOpen] = useState(false);
  const [rewrapPath, setRewrapPath] = useState<string>(
    descriptor.kind === "selection" || descriptor.kind === "bytes" ? descriptor.sourcePath || "" : "",
  );
  const [rewrapPassword, setRewrapPassword] = useState("");
  const [rewrapLabel, setRewrapLabel] = useState("");
  const [rewrapBusy, setRewrapBusy] = useState(false);
  const [rewrapError, setRewrapError] = useState("");
  const [rewrapResult, setRewrapResult] = useState<ProtectedCreateResult | null>(null);
  const [copiedRecovery, setCopiedRecovery] = useState(false);
  const aliveRef = useRef(true);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
      setRewrapPassword("");
    };
  }, []);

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
    onReviseAsset?.({
      asset,
      whole,
      currentJudgment,
      libraryEntry,
    });
  };

  const handleAddToVaultClick = () => {
    if (isExternalProtected) {
      setVaultDrawerOpen((prev) => {
        if (prev) setRewrapPassword("");
        return !prev;
      });
      setRewrapError("");
      setRewrapResult(null);
      return;
    }
    if (onSavePublicToVault) {
      onSavePublicToVault({
        asset,
        whole,
        currentJudgment,
        libraryEntry,
      });
      return;
    }
    setVaultDrawerOpen((prev) => {
      if (prev) setRewrapPassword("");
      return !prev;
    });
  };

  const handlePickRewrapFile = async () => {
    const chosen = await pickAssetFile();
    if (aliveRef.current && chosen) {
      setRewrapPath(chosen);
      setRewrapError("");
    }
  };

  const handleSubmitRewrap = async (event: FormEvent) => {
    event.preventDefault();
    if (rewrapBusy || !rewrapPath.trim() || !rewrapPassword) return;
    setRewrapBusy(true);
    setRewrapError("");
    const pwd = rewrapPassword;
    try {
      const out = await libraryProtectedImport({
        path: rewrapPath.trim(),
        password: pwd,
        label: rewrapLabel.trim() || undefined,
        rewrap_to_vault: true,
      });
      if (!aliveRef.current) return;
      if (!out?.ok) {
        setRewrapPassword("");
        setRewrapError(t(personalErrorKey(out?.code)));
        return;
      }
      setRewrapPassword("");
      setRewrapResult(out);
      if (out.entry) onImportedToVault?.(out.entry);
    } catch {
      if (aliveRef.current) {
        setRewrapPassword("");
        setRewrapError(t("kdnaPersonal.errors.KDNA_PROTECTION_UNKNOWN"));
      }
    } finally {
      if (aliveRef.current) {
        setRewrapPassword("");
        setRewrapBusy(false);
      }
    }
  };

  const copyRecovery = async (code: string) => {
    try {
      await navigator.clipboard.writeText(code);
      if (aliveRef.current) setCopiedRecovery(true);
    } catch {
      if (aliveRef.current) setCopiedRecovery(false);
    }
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
              {t("kdnaReader.actionStartTask")}
            </button>
          )}

          {onReviseAsset && (
            <button
              type="button"
              className="kdna-reader-btn"
              data-testid="kdna-reader-action-revise"
              onClick={handleRevise}
            >
              <Icon name="pencil" size={13} />
              {t("kdnaReader.actionRevise")}
            </button>
          )}

          {!isVaultAsset && (
            <button
              type="button"
              className="kdna-reader-btn"
              data-testid="kdna-reader-action-add-vault"
              onClick={handleAddToVaultClick}
            >
              <Icon name="shield" size={13} />
              {t("kdnaReader.actionAddVault")}
            </button>
          )}

          <button
            type="button"
            className="kdna-reader-btn"
            aria-expanded={tasksOpen}
            data-testid="kdna-reader-action-asset-tasks"
            onClick={handleToggleTasks}
          >
            <Icon name="clock" size={13} />
            {t("kdnaReader.actionAssetTasks")}
            {tasksState === "ready" && (
              <span className="kdna-reader-pill">{taskCount}</span>
            )}
          </button>
        </div>
      </div>

      {vaultDrawerOpen && (
        <div className="kdna-reader-drawer" data-testid="kdna-reader-vault-drawer">
          <div className="kdna-reader-drawer-head">
            <h4>{t("kdnaReader.vaultRewrapTitle")}</h4>
            <button
              type="button"
              className="kdna-reader-btn"
              onClick={() => {
                setRewrapPassword("");
                setVaultDrawerOpen(false);
              }}
            >
              {t("kdnaReader.close")}
            </button>
          </div>
          <p className="reading-note">{t("kdnaReader.vaultRewrapHint")}</p>

          {rewrapResult?.ok ? (
            <div data-testid="kdna-reader-vault-success">
              <p>{t("kdnaReader.vaultRewrapSuccess")}</p>
              {typeof rewrapResult.recovery_code === "string" && rewrapResult.recovery_code && (
                <div>
                  <p className="reading-note">{t("kdnaReader.vaultRewrapRecoveryOnce")}</p>
                  <code data-testid="kdna-reader-vault-recovery">{rewrapResult.recovery_code}</code>{" "}
                  <button
                    type="button"
                    className="kdna-reader-btn"
                    onClick={() => void copyRecovery(rewrapResult.recovery_code as string)}
                  >
                    {copiedRecovery ? t("kdnaReader.vaultRewrapCopied") : t("kdnaReader.vaultRewrapCopy")}
                  </button>
                </div>
              )}
            </div>
          ) : (
            <form onSubmit={(event) => void handleSubmitRewrap(event)}>
              <div className="kdna-reader-workbar-actions">
                <button
                  type="button"
                  className="kdna-reader-btn"
                  disabled={rewrapBusy}
                  onClick={() => void handlePickRewrapFile()}
                  data-testid="kdna-reader-vault-pick"
                >
                  {t("kdnaReader.vaultRewrapPick")}
                </button>
                {rewrapPath && (
                  <span className="reading-note">
                    {rewrapPath.split(/[\\/]/).pop()}
                  </span>
                )}
              </div>
              <label className="kdna-unlock-field">
                <span>{t("kdnaReader.vaultRewrapPassword")}</span>
                <input
                  type="password"
                  value={rewrapPassword}
                  autoComplete="off"
                  spellCheck={false}
                  disabled={rewrapBusy}
                  onChange={(event) => setRewrapPassword(event.target.value)}
                  data-testid="kdna-reader-vault-password"
                />
              </label>
              <label className="kdna-unlock-field">
                <span>{t("kdnaReader.vaultRewrapLabel")}</span>
                <input
                  type="text"
                  maxLength={200}
                  value={rewrapLabel}
                  disabled={rewrapBusy}
                  onChange={(event) => setRewrapLabel(event.target.value)}
                  data-testid="kdna-reader-vault-label"
                />
              </label>
              {rewrapError && (
                <p className="kdna-reader-status-banner is-error" role="alert" data-testid="kdna-reader-vault-error">
                  {rewrapError}
                </p>
              )}
              <div className="kdna-unlock-actions">
                <button
                  type="submit"
                  className="kdna-reader-btn is-primary"
                  disabled={rewrapBusy || !rewrapPath.trim() || !rewrapPassword}
                  data-testid="kdna-reader-vault-submit"
                >
                  {rewrapBusy ? t("kdnaReader.vaultRewrapBusy") : t("kdnaReader.vaultRewrapSubmit")}
                </button>
              </div>
            </form>
          )}
        </div>
      )}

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
