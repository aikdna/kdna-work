// RecoverySection — Settings ▸ 通用: "刚才被移走 / 被改坏的东西，还能不能放回来"（Track G · G2 + 轮次 Checkpoint 回退）.
//
// Why it exists: the recoverability *product* half renders both per-file recovery
// entries (trash + snapshots) and turn-level checkpoints (preview dry-run + one-click
// rewind with reverse protective backups and honest boundary disclosure).
//
// Deliberate omissions: `POST /v1/recovery/empty` (destroying) is NOT on this surface —
// erasing is the one action that deserves its own decision; and nothing here promises
// an undo will succeed (a refusal renders the interface's own sentence, verbatim).

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  getRecoveryStatus,
  restoreRecoverySnapshot,
  restoreRecoveryTrash,
  type RecoveryEntry,
  type RecoveryStatus,
} from "../api";
import {
  listTurnCheckpoints,
  previewTurnCheckpointRewind,
  rewindTurnCheckpoint,
  type TurnCheckpoint,
  type TurnCheckpointRewindPreview,
} from "../api/turnCheckpoints";
import { baseName } from "../paths";
import { PanelHead } from "./IntegrationsView";
import { LegacyArchiveSection } from "./LegacyArchiveSection";

function whenText(at?: number): string {
  if (!at) return "";
  try {
    return new Date(at * 1000).toLocaleString();
  } catch {
    return "";
  }
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 1024) return `${Math.max(0, Math.round(bytes || 0))} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function RecoverySection() {
  return (
    <>
      <RecoveryEntries />
      <LegacyArchiveSection />
    </>
  );
}

function RecoveryEntries() {
  const { t, i18n } = useTranslation();
  const isEn = (i18n?.language || "zh").toLowerCase().startsWith("en");
  const L = (zhText: string, enText: string) => (isEn ? enText : zhText);

  const [data, setData] = useState<RecoveryStatus | null>(null);
  const [failed, setFailed] = useState(false);
  const [busyId, setBusyId] = useState("");
  const [note, setNote] = useState("");

  // Turn-level checkpoints state (loaded independently; failure never blocks core recovery rows).
  const [checkpoints, setCheckpoints] = useState<TurnCheckpoint[]>([]);
  const [scopeNotice, setScopeNotice] = useState("");
  const [preview, setPreview] = useState<TurnCheckpointRewindPreview | null>(null);
  const [previewLoadingId, setPreviewLoadingId] = useState("");
  const [rewindingId, setRewindingId] = useState("");
  const [checkpointNote, setCheckpointNote] = useState("");

  const refreshCheckpoints = async () => {
    try {
      const res = await listTurnCheckpoints({ limit: 20 });
      if (res && Array.isArray(res.checkpoints)) {
        setCheckpoints(res.checkpoints);
        if (res.scope_notice) setScopeNotice(res.scope_notice);
      }
    } catch {
      // Optional enhancement: older/unwired servers simply omit turn checkpoints.
    }
  };

  useEffect(() => {
    let alive = true;
    getRecoveryStatus()
      .then((snapshot) => {
        if (alive) setData(snapshot);
      })
      .catch(() => {
        if (alive) setFailed(true);
      });
    listTurnCheckpoints({ limit: 20 })
      .then((res) => {
        if (!alive || !res || !Array.isArray(res.checkpoints)) return;
        setCheckpoints(res.checkpoints);
        if (res.scope_notice) setScopeNotice(res.scope_notice);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, []);

  const retryRead = async () => {
    try {
      setData(await getRecoveryStatus());
      setFailed(false);
      void refreshCheckpoints();
    } catch {
      setFailed(true);
    }
  };

  if (failed) {
    return (
      <p className="text-caption text-muted">
        {t("settings.recoveryUnreadable")}{" "}
        <button
          type="button"
          className="text-caption"
          onClick={() => {
            void retryRead();
          }}
        >
          {t("common.retry")}
        </button>
      </p>
    );
  }
  if (!data) {
    return <p className="text-caption text-muted">{t("settings.recoveryLoading")}</p>;
  }

  const trash = data.entries?.trash ?? [];
  const snapshots = data.entries?.snapshots ?? [];
  const truncated = data.entries?.truncated ?? { trash: 0, snapshots: 0 };

  const putBack = async (entry: RecoveryEntry) => {
    setBusyId(entry.id);
    setNote("");
    try {
      const result =
        entry.kind === "snapshot"
          ? await restoreRecoverySnapshot(entry.id)
          : await restoreRecoveryTrash(entry.id);
      if (result && result.ok === false) {
        setNote(String(result.reason_text || result.reason || ""));
      }
      setData(await getRecoveryStatus());
      void refreshCheckpoints();
    } catch {
      setNote(t("settings.recoveryWriteFailed"));
    } finally {
      setBusyId("");
    }
  };

  const openCheckpointPreview = async (cp: TurnCheckpoint) => {
    setPreviewLoadingId(cp.turn_checkpoint_id);
    setCheckpointNote("");
    try {
      const res = await previewTurnCheckpointRewind(cp.turn_checkpoint_id);
      if (res.scope_notice) setScopeNotice(res.scope_notice);
      if (!res.ok) {
        setCheckpointNote(res.text || L("无法预览该轮次的回退内容。", "Unable to preview this checkpoint."));
        setPreview(null);
      } else {
        setPreview(res);
      }
    } catch {
      setCheckpointNote(L("无法获取轮次检查点预览，请重试。", "Could not load checkpoint preview."));
    } finally {
      setPreviewLoadingId("");
    }
  };

  const confirmCheckpointRewind = async () => {
    if (!preview) return;
    const cpId = preview.turn_checkpoint_id;
    setRewindingId(cpId);
    setCheckpointNote("");
    try {
      const res = await rewindTurnCheckpoint(cpId);
      if (res.scope_notice) setScopeNotice(res.scope_notice);
      if (!res.ok) {
        setCheckpointNote(res.text || L("轮次回退未执行，原文件未被改动。", "Turn rewind was not applied."));
        return;
      }
      const restoredCount = res.summary?.restored_count ?? res.restored_files?.length ?? 0;
      const backupCount = res.summary?.backup_count ?? res.backup_snapshots?.length ?? 0;
      setPreview(null);
      setCheckpointNote(
        L(
          `已按轮次恢复 ${restoredCount} 个文件，并自动保留了 ${backupCount} 份回退前反向保护快照。`,
          `Restored ${restoredCount} file(s) and saved ${backupCount} protective backup snapshot(s).`,
        ),
      );
      setData(await getRecoveryStatus());
      await refreshCheckpoints();
    } catch {
      setCheckpointNote(t("settings.recoveryWriteFailed"));
    } finally {
      setRewindingId("");
    }
  };

  const reasonLabel = (entry: RecoveryEntry) => {
    if (!entry.reason) return "";
    if (entry.kind === "snapshot" && entry.reason === "pre-restore") {
      return t("settings.recoverySavedBeforeRestore");
    }
    if (entry.kind === "snapshot" && entry.reason === "pre-rewind") {
      return L("回退前保存的版本", "Version saved before rewinding");
    }
    return entry.reason;
  };

  const rows = (label: string, list: RecoveryEntry[], hidden: number) => (
    <div className="mt-3">
      <p className="text-body">{label}</p>
      {list.length === 0 ? (
        <p className="text-caption text-muted">{t("settings.recoveryNone")}</p>
      ) : (
        <ul>
          {list.map((entry) => (
            <li key={entry.id} className="flex items-center justify-between gap-3">
              <span className="text-caption text-muted">
                {entry.path || "—"}
                {entry.bytes ? ` · ${entry.bytes} B` : ""}
                {whenText(entry.at) ? ` · ${whenText(entry.at)}` : ""}
                {reasonLabel(entry) ? <> · {reasonLabel(entry)}</> : null}
              </span>
              <button
                type="button"
                className="text-caption"
                disabled={busyId === entry.id}
                onClick={() => {
                  void putBack(entry);
                }}
              >
                {busyId === entry.id
                  ? t("settings.recoveryPutBackBusy")
                  : t("settings.recoveryPutBack")}
              </button>
            </li>
          ))}
        </ul>
      )}
      {hidden > 0 ? (
        <p className="text-caption text-muted">{t("settings.recoveryHidden", { count: hidden })}</p>
      ) : null}
    </div>
  );

  return (
    <section className="mt-6">
      <PanelHead level="section" title={t("settings.recoveryTitle")} sub={t("settings.recoverySub")} />

      {checkpoints.length > 0 && (
        <div
          className="mt-3 rounded-xl border border-line bg-paper/50 p-3.5"
          data-testid="recovery-turn-checkpoints"
        >
          <p className="text-body font-medium">
            {L("轮次检查点（按轮一键回退）", "Turn checkpoints (one-click turn rewind)")}
          </p>
          <p className="text-caption text-muted mt-0.5 mb-2.5" data-testid="recovery-turn-scope">
            {scopeNotice ||
              L(
                "仅覆盖经 KDNA Work 文件工具改动的轮次快照，不覆盖外部终端或非工具 shell 修改；执行前自动保存反向保护快照。",
                "Covers only files changed via KDNA Work file tools; external terminal/shell edits are outside scope. Saves a reverse backup first.",
              )}
          </p>

          <ul className="space-y-2">
            {checkpoints.map((cp) => (
              <li
                key={cp.turn_checkpoint_id}
                className="flex items-center justify-between gap-3 rounded-lg border border-line bg-panel px-3 py-2"
                data-testid={`recovery-checkpoint-${cp.turn_checkpoint_id}`}
              >
                <div className="min-w-0 flex-1">
                  <div className="text-caption font-medium text-ink">
                    {L(`第 ${cp.turn_index} 轮`, `Turn ${cp.turn_index}`)} ·{" "}
                    {L(`${cp.file_count} 个文件改动`, `${cp.file_count} file(s)`)}
                    {cp.reverted_at ? (
                      <span className="ml-2 text-micro text-ok">
                        {L("已回退", "Rewound")}
                      </span>
                    ) : null}
                  </div>
                  <div className="text-micro text-muted truncate">
                    {cp.modified_files.map((f) => baseName(f.path)).join("、")}
                    {whenText(cp.created_at) ? ` · ${whenText(cp.created_at)}` : ""}
                  </div>
                </div>
                <button
                  type="button"
                  className="shrink-0 rounded-full border border-line bg-paper px-3 py-1 text-caption text-ink hover:border-lineStrong disabled:opacity-50"
                  disabled={previewLoadingId === cp.turn_checkpoint_id || rewindingId === cp.turn_checkpoint_id}
                  onClick={() => void openCheckpointPreview(cp)}
                  data-testid={`recovery-checkpoint-preview-${cp.turn_checkpoint_id}`}
                >
                  {previewLoadingId === cp.turn_checkpoint_id
                    ? L("预览中…", "Loading…")
                    : L("预览并回退本轮文件", "Preview & rewind turn files")}
                </button>
              </li>
            ))}
          </ul>

          {preview && (
            <div
              className="mt-3 rounded-lg border border-lineStrong bg-panel p-3"
              data-testid="recovery-checkpoint-preview-panel"
            >
              <div className="flex items-center justify-between gap-2 mb-1.5">
                <span className="text-caption font-semibold text-ink">
                  {L(
                    `确认回退第 ${preview.turn_index ?? ""} 轮文件变更`,
                    `Confirm rewind for turn ${preview.turn_index ?? ""}`,
                  )}
                </span>
                <span className="text-micro text-muted">
                  {L(
                    `将恢复 ${preview.summary?.will_restore ?? 0} 个文件`,
                    `Will restore ${preview.summary?.will_restore ?? 0} file(s)`,
                  )}
                </span>
              </div>
              <ul className="space-y-1 mb-2">
                {(preview.files || []).map((file) => (
                  <li
                    key={file.snapshot_id}
                    className="flex items-center justify-between gap-2 text-caption text-muted"
                  >
                    <span className="truncate text-ink">{file.path}</span>
                    <span className="shrink-0 text-micro">
                      {file.action === "unchanged"
                        ? L("内容已一致", "Already matching")
                        : file.action === "blocked"
                          ? L("不可恢复", "Blocked")
                          : `${formatBytes(file.current_bytes)} → ${formatBytes(file.snapshot_bytes)}`}
                    </span>
                  </li>
                ))}
              </ul>
              <p className="text-micro text-faint mb-2.5">{preview.scope_notice}</p>
              <div className="flex items-center justify-end gap-2">
                <button
                  type="button"
                  className="rounded-full border border-line px-3 py-1 text-caption text-muted hover:text-ink"
                  onClick={() => setPreview(null)}
                  data-testid="recovery-checkpoint-cancel"
                >
                  {t("common.cancel")}
                </button>
                <button
                  type="button"
                  className="rounded-full bg-ink px-3.5 py-1 text-caption text-panel disabled:opacity-40"
                  disabled={preview.can_rewind === false || rewindingId === preview.turn_checkpoint_id}
                  onClick={() => void confirmCheckpointRewind()}
                  data-testid="recovery-checkpoint-confirm"
                >
                  {rewindingId === preview.turn_checkpoint_id
                    ? L("回退中…", "Rewinding…")
                    : L("确认回退本轮文件", "Confirm rewind")}
                </button>
              </div>
            </div>
          )}

          {checkpointNote ? (
            <p className="mt-2 text-caption text-muted" data-testid="recovery-checkpoint-note">
              {checkpointNote}
            </p>
          ) : null}
        </div>
      )}

      {rows(t("settings.recoveryTrash"), trash, truncated.trash)}
      {rows(t("settings.recoverySnapshots"), snapshots, truncated.snapshots)}
      {note ? <p className="text-caption text-muted">{note}</p> : null}
    </section>
  );
}
