import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  listTurnCheckpoints,
  previewTurnCheckpointRewind,
  rewindTurnCheckpoint,
  type TurnCheckpoint,
  type TurnCheckpointRewindPreview,
  type TurnCheckpointRewindResult,
} from "../api/turnCheckpoints";
import { baseName } from "../paths";
import type { Item } from "../types";

// Step 12 (D22, 2026-09-17) + Turn Checkpoint Rewind:
// Derives the turn index from the transcript's own items, and overlays turn-level
// file checkpoints from `/v1/sessions/{id}/turn-checkpoints` so the user can see
// how many files each turn modified and safely preview + rewind a turn's file edits.

export type TurnEntry = {
  /** Index of this turn's user item inside the transcript's `items` array — the jump anchor. */
  itemIndex: number;
  /** What the user asked for, verbatim (clamped for display, never rewritten). */
  text: string;
  /** The opening words of the answer, when this turn already has one. */
  answer: string;
  /** Unix seconds, when the item carries one. Pre-stamped history has none — then no time. */
  ts?: number;
};

const ASK_CLAMP = 90;
const ANSWER_CLAMP = 70;

const clamp = (text: string, max: number) => {
  const flat = text.replace(/\s+/g, " ").trim();
  return flat.length > max ? flat.slice(0, max).trimEnd() + "…" : flat;
};

/**
 * Build the turn index from the transcript's own items.
 */
export function buildTurnIndex(items: Item[]): TurnEntry[] {
  const turns: TurnEntry[] = [];
  items.forEach((item, index) => {
    if (item.kind === "user") {
      turns.push({ itemIndex: index, text: clamp(item.text, ASK_CLAMP), answer: "", ts: item.ts });
      return;
    }
    if (item.kind === "assistant" && item.text) {
      const current = turns[turns.length - 1];
      if (current) current.answer = clamp(item.text, ANSWER_CLAMP);
    }
  });
  return turns;
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 1024) return `${Math.max(0, Math.round(bytes || 0))} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/**
 * The history popover. A light overlay rather than a modal: clicking a turn jumps
 * the transcript to it, and turns with snapshotted file edits also offer a two-step
 * dry-run preview & safe rewind.
 */
export function TurnHistoryMenu({
  turns,
  onJump,
  onClose,
  sessionId,
  checkpoints: providedCheckpoints,
  onRewindComplete,
}: {
  turns: TurnEntry[];
  /** Jump to a turn by the transcript item index it anchors on. */
  onJump: (itemIndex: number) => void;
  onClose: () => void;
  /** Optional session id: when passed without `checkpoints`, loads turn checkpoints automatically. */
  sessionId?: string;
  /** Optional pre-loaded turn checkpoints for this session. */
  checkpoints?: TurnCheckpoint[];
  /** Invoked after a turn rewind succeeds so the host can refresh files/recovery state. */
  onRewindComplete?: (result: TurnCheckpointRewindResult) => void;
}) {
  const { t, i18n } = useTranslation();
  const isEn = (i18n?.language || "zh").toLowerCase().startsWith("en");
  const L = (zhText: string, enText: string) => (isEn ? enText : zhText);

  const [loadedCheckpoints, setLoadedCheckpoints] = useState<TurnCheckpoint[]>([]);
  const [scopeNotice, setScopeNotice] = useState("");
  const [preview, setPreview] = useState<TurnCheckpointRewindPreview | null>(null);
  const [loadingPreviewId, setLoadingPreviewId] = useState("");
  const [rewindingId, setRewindingId] = useState("");
  const [feedback, setFeedback] = useState("");

  useEffect(() => {
    if (providedCheckpoints) {
      setLoadedCheckpoints(providedCheckpoints);
      return;
    }
    if (!sessionId) return;
    let alive = true;
    listTurnCheckpoints({ sessionId })
      .then((res) => {
        if (!alive) return;
        setLoadedCheckpoints(Array.isArray(res.checkpoints) ? res.checkpoints : []);
        if (res.scope_notice) setScopeNotice(res.scope_notice);
      })
      .catch(() => {
        // Never block turn jumping if checkpoint endpoint is unreachable.
      });
    return () => {
      alive = false;
    };
  }, [sessionId, providedCheckpoints]);

  const checkpointByTurn = useMemo(() => {
    const map = new Map<number, TurnCheckpoint>();
    for (const cp of loadedCheckpoints) {
      if (cp.turn_index > 0 && !map.has(cp.turn_index)) {
        map.set(cp.turn_index, cp);
      }
    }
    return map;
  }, [loadedCheckpoints]);

  // Esc closes preview first, then popover.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      if (preview) {
        setPreview(null);
      } else {
        onClose();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, preview]);

  const openPreview = async (cp: TurnCheckpoint) => {
    setLoadingPreviewId(cp.turn_checkpoint_id);
    setFeedback("");
    try {
      const res = await previewTurnCheckpointRewind(cp.turn_checkpoint_id);
      if (res.scope_notice) setScopeNotice(res.scope_notice);
      if (!res.ok) {
        setFeedback(res.text || L("无法读取该轮次的回退预览。", "Could not preview this checkpoint."));
        setPreview(null);
      } else {
        setPreview(res);
      }
    } catch {
      setFeedback(L("无法连接回退预览服务。", "Could not reach the rewind preview service."));
    } finally {
      setLoadingPreviewId("");
    }
  };

  const confirmRewind = async () => {
    if (!preview) return;
    const cpId = preview.turn_checkpoint_id;
    setRewindingId(cpId);
    setFeedback("");
    try {
      const res = await rewindTurnCheckpoint(cpId);
      if (res.scope_notice) setScopeNotice(res.scope_notice);
      if (!res.ok) {
        setFeedback(res.text || L("回退未执行，文件保持不变。", "Rewind refused; files were left unchanged."));
        return;
      }
      const restoredCount = res.summary?.restored_count ?? res.restored_files?.length ?? 0;
      const backupCount = res.summary?.backup_count ?? res.backup_snapshots?.length ?? 0;
      setLoadedCheckpoints((prev) =>
        prev.map((cp) =>
          cp.turn_checkpoint_id === cpId
            ? {
                ...cp,
                reverted_at: res.reverted_at ?? Date.now() / 1000,
                backup_checkpoint_id: res.backup_checkpoint_id ?? cp.backup_checkpoint_id,
              }
            : cp,
        ),
      );
      setPreview(null);
      setFeedback(
        L(
          `已回退 ${restoredCount} 个文件，并为当前版本保存了 ${backupCount} 份反向保护快照（可在「设置 ▸ 通用 ▸ 恢复」中再撤销）。`,
          `Rewound ${restoredCount} file(s) and saved ${backupCount} reverse backup snapshot(s) in Settings ▸ Recovery.`,
        ),
      );
      onRewindComplete?.(res);
    } catch {
      setFeedback(L("回退请求失败，请重试。", "Rewind request failed; please retry."));
    } finally {
      setRewindingId("");
    }
  };

  return (
    <>
      <div className="turn-history-scrim" data-testid="turn-history-scrim" onClick={onClose} />
      <div className="turn-history" data-testid="turn-history">
        <div className="turn-history-head">
          <span className="turn-history-title">{t("shell.historyTitle")}</span>
          <span className="turn-history-count">{turns.length}</span>
        </div>

        {preview && (
          <div
            className="mb-2 rounded-lg border border-line bg-paper p-2.5"
            data-testid="turn-rewind-preview"
          >
            <div className="flex items-center justify-between gap-2 mb-1.5">
              <span className="text-caption font-semibold text-ink">
                {L(
                  `第 ${preview.turn_index ?? ""} 轮文件回退预览`,
                  `Turn ${preview.turn_index ?? ""} file rewind preview`,
                )}
              </span>
              <span className="text-micro text-muted">
                {L(
                  `将恢复 ${preview.summary?.will_restore ?? 0} / ${preview.summary?.total_files ?? 0} 个文件`,
                  `Will restore ${preview.summary?.will_restore ?? 0} / ${preview.summary?.total_files ?? 0}`,
                )}
              </span>
            </div>

            <ul className="space-y-1 max-h-36 overflow-y-auto mb-2">
              {(preview.files || []).map((file) => (
                <li
                  key={file.snapshot_id}
                  className="flex items-center justify-between gap-2 text-micro text-muted"
                >
                  <span className="truncate text-ink" title={file.path}>
                    {baseName(file.path)}
                  </span>
                  <span className="shrink-0">
                    {file.action === "unchanged"
                      ? L("内容一致", "Unchanged")
                      : file.action === "blocked"
                        ? L("不可恢复", "Blocked")
                        : `${formatBytes(file.current_bytes)} → ${formatBytes(file.snapshot_bytes)}`}
                  </span>
                </li>
              ))}
            </ul>

            <p className="text-micro text-faint leading-snug mb-2" data-testid="turn-rewind-scope-notice">
              {preview.scope_notice ||
                scopeNotice ||
                L(
                  "仅覆盖本轮经 KDNA Work 文件工具改动的快照，不覆盖外部终端或非工具 shell 的修改；执行前会自动保存反向保护快照。",
                  "Covers only files modified through KDNA Work tools; external terminal/shell edits are not tracked. A protective backup is saved first.",
                )}
            </p>

            <div className="flex items-center justify-end gap-2">
              <button
                type="button"
                className="rounded-md border border-line bg-panel px-2.5 py-1 text-micro text-muted hover:text-ink"
                onClick={() => setPreview(null)}
                data-testid="turn-rewind-cancel"
              >
                {t("common.cancel")}
              </button>
              <button
                type="button"
                className="rounded-md bg-ink px-2.5 py-1 text-micro text-panel disabled:opacity-40"
                disabled={preview.can_rewind === false || rewindingId === preview.turn_checkpoint_id}
                onClick={() => void confirmRewind()}
                data-testid="turn-rewind-confirm"
              >
                {rewindingId === preview.turn_checkpoint_id
                  ? L("回退中…", "Rewinding…")
                  : L("确认回退本轮文件", "Confirm rewind")}
              </button>
            </div>
          </div>
        )}

        {feedback ? (
          <p className="mb-2 rounded-lg border border-line bg-paper px-2.5 py-1.5 text-micro text-muted" data-testid="turn-rewind-feedback">
            {feedback}
          </p>
        ) : null}

        <div className="turn-history-list">
          {turns.map((turn, i) => {
            const cp = checkpointByTurn.get(i + 1);
            const hasFiles = Boolean(cp && cp.file_count > 0);
            return (
              <div key={turn.itemIndex} className="rounded-lg">
                <button
                  type="button"
                  className="turn-history-row"
                  data-testid={`turn-history-row-${turn.itemIndex}`}
                  title={turn.text}
                  onClick={() => {
                    onJump(turn.itemIndex);
                    onClose();
                  }}
                >
                  <span className="turn-history-n" aria-hidden>
                    {i + 1}
                  </span>
                  <span className="turn-history-texts">
                    <span className="turn-history-turn">
                      {t("shell.historyTurn", { n: i + 1 })}
                      {hasFiles && cp ? (
                        <span
                          className="ml-1.5 inline-block rounded-full border border-line bg-paper px-1.5 text-micro text-muted"
                          data-testid={`turn-checkpoint-badge-${cp.turn_checkpoint_id}`}
                        >
                          {cp.reverted_at
                            ? L(`${cp.file_count} 个文件 · 已回退`, `${cp.file_count} file(s) · Rewound`)
                            : L(`${cp.file_count} 个文件改动`, `${cp.file_count} file(s) changed`)}
                        </span>
                      ) : null}
                    </span>
                    <span className="turn-history-ask">{turn.text}</span>
                    <span className="turn-history-answer">
                      {turn.answer || t("shell.historyAnswerFallback")}
                    </span>
                  </span>
                  {typeof turn.ts === "number" && Number.isFinite(turn.ts) && (
                    <span className="turn-history-ts">
                      {new Date(turn.ts * 1000).toLocaleTimeString(undefined, {
                        hour: "2-digit",
                        minute: "2-digit",
                      })}
                    </span>
                  )}
                </button>
                {hasFiles && cp ? (
                  <div className="px-7 pb-1.5 flex items-center justify-between gap-2">
                    <button
                      type="button"
                      className="text-micro text-accent hover:underline disabled:opacity-50"
                      disabled={loadingPreviewId === cp.turn_checkpoint_id}
                      onClick={() => void openPreview(cp)}
                      data-testid={`turn-history-rewind-${cp.turn_checkpoint_id}`}
                    >
                      {loadingPreviewId === cp.turn_checkpoint_id
                        ? L("读取预览中…", "Loading preview…")
                        : L("预览并回退本轮文件", "Preview & rewind turn files")}
                    </button>
                  </div>
                ) : null}
              </div>
            );
          })}
        </div>
      </div>
    </>
  );
}
