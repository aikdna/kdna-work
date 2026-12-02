// Per-turn / per-session workspace changes diff & dual-mode restore API client (Pillar E3).
// Kept in a standalone new module so existing src/api/turnCheckpoints.ts remains untouched.

import type { DeliverableDiff, DiffHunk } from "./projectDeliverables";
import type { TurnCheckpointRewindResult } from "./turnCheckpoints";

declare const __COWORKER_DEV_TOKEN__: string;

const httpBase = (): string =>
  ((globalThis as Record<string, unknown>).__COWORKER_HTTP__ as string) ||
  (import.meta as unknown as { env?: Record<string, string> }).env?.VITE_COWORKER_HTTP ||
  "http://127.0.0.1:8765";

const apiToken = (): string =>
  ((globalThis as Record<string, unknown>).__COWORKER_API_TOKEN__ as string) ||
  (import.meta as unknown as { env?: Record<string, string> }).env?.VITE_COWORKER_API_TOKEN ||
  (typeof __COWORKER_DEV_TOKEN__ === "string" ? __COWORKER_DEV_TOKEN__ : "");

function authedFetch(input: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = apiToken();
  if (token) headers.set("X-Kdna-Work-Token", token);
  return globalThis.fetch(input, { ...init, headers });
}

async function parseJsonSafe<T>(res: Response): Promise<T> {
  if (typeof res.text === "function") {
    const text = await res.text();
    if (!text) return {} as T;
    try {
      return JSON.parse(text) as T;
    } catch {
      return {} as T;
    }
  }
  if (typeof res.json === "function") {
    try {
      const data = await res.json();
      return (data ?? {}) as T;
    } catch {
      return {} as T;
    }
  }
  return {} as T;
}

export type ChangeScope = "last_turn" | "session";
export type FileChangeKind = "added" | "modified" | "deleted";
export type RestoreMode = "files_only" | "files_and_conversation";

export interface TurnChangedFile {
  path: string;
  change_kind: FileChangeKind;
  source?: string;
  is_binary?: boolean;
  truncated?: boolean;
  baseline_unavailable?: boolean;
  bytes_before?: number | null;
  bytes_after?: number | null;
  added_lines?: number;
  removed_lines?: number;
  unified_diff?: string;
  hunks?: DiffHunk[];
  diff?: DeliverableDiff | null;
}

export interface TurnChangesResponse {
  ok: boolean;
  scope: ChangeScope;
  session_id?: string;
  turn_checkpoint_id?: string | null;
  turn_index?: number | null;
  created_at?: number | string | null;
  can_restore?: boolean;
  can_restore_conversation?: boolean;
  pre_turn_message_count?: number | null;
  truncated?: boolean;
  truncated_reason?: string;
  scope_notice?: string;
  files: TurnChangedFile[];
  code?: string;
  error?: string;
}

export interface TurnCheckpointRewindWithModeResult extends TurnCheckpointRewindResult {
  restore_mode?: RestoreMode;
  conversation_truncated?: boolean;
  trashed_created_files?: string[];
  code?: string;
  error?: string;
}

function normalizeChangeKind(raw: unknown): FileChangeKind {
  const s = String(raw ?? "").trim().toLowerCase();
  if (s === "added" || s === "add" || s === "created" || s === "new" || s === "a" || s === "+") {
    return "added";
  }
  if (s === "deleted" || s === "delete" || s === "removed" || s === "d" || s === "-") {
    return "deleted";
  }
  return "modified";
}

function numOrZero(value: unknown): number {
  const n = Number(value);
  return Number.isFinite(n) && n >= 0 ? n : 0;
}

function numOrNull(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

export function normalizeTurnChangedFile(raw: Record<string, unknown>): TurnChangedFile {
  const diffObj =
    raw.diff && typeof raw.diff === "object"
      ? (raw.diff as DeliverableDiff)
      : null;
  const unified =
    typeof raw.unified_diff === "string"
      ? raw.unified_diff
      : typeof diffObj?.unified_diff === "string"
        ? diffObj.unified_diff
        : "";
  const hunks = Array.isArray(raw.hunks)
    ? (raw.hunks as DiffHunk[])
    : Array.isArray(diffObj?.hunks)
      ? diffObj.hunks
      : [];

  return {
    path: String(raw.rel_path || raw.path || raw.file || ""),
    change_kind: normalizeChangeKind(raw.change_kind ?? raw.kind ?? raw.status ?? raw.action),
    source: typeof raw.source === "string" ? raw.source : undefined,
    is_binary: Boolean(raw.is_binary ?? raw.binary ?? false),
    truncated: Boolean(raw.truncated ?? raw.too_large ?? false),
    baseline_unavailable:
      typeof raw.baseline_unavailable === "boolean"
        ? raw.baseline_unavailable
        : raw.baseline_available === false,
    bytes_before: numOrNull(raw.bytes_before ?? raw.before_bytes ?? raw.snapshot_bytes),
    bytes_after: numOrNull(raw.bytes_after ?? raw.after_bytes ?? raw.current_bytes ?? raw.bytes),
    added_lines: numOrZero(raw.added_lines ?? diffObj?.added_lines),
    removed_lines: numOrZero(raw.removed_lines ?? diffObj?.removed_lines),
    unified_diff: unified || undefined,
    hunks: hunks.length ? hunks : undefined,
    diff: diffObj,
  };
}

function extractFiles(data: Record<string, unknown>): TurnChangedFile[] {
  const direct = Array.isArray(data.files)
    ? data.files
    : Array.isArray(data.changes)
      ? data.changes
      : null;
  if (direct) {
    return direct
      .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
      .map(normalizeTurnChangedFile)
      .filter((f) => f.path.length > 0);
  }
  const merged: TurnChangedFile[] = [];
  for (const [bucket, kind] of [
    ["added", "added"],
    ["modified", "modified"],
    ["deleted", "deleted"],
  ] as const) {
    const arr = data[bucket];
    if (!Array.isArray(arr)) continue;
    for (const item of arr) {
      if (typeof item === "string" && item.trim()) {
        merged.push({ path: item.trim(), change_kind: kind });
      } else if (item && typeof item === "object") {
        merged.push(
          normalizeTurnChangedFile({
            ...(item as Record<string, unknown>),
            change_kind: (item as Record<string, unknown>).change_kind ?? kind,
          }),
        );
      }
    }
  }
  return merged.filter((f) => f.path.length > 0);
}

function normalizeTurnChangesResponse(
  raw: Record<string, unknown>,
  scope: ChangeScope,
  httpOk: boolean,
  status: number,
  fallbackSessionId?: string,
  fallbackCheckpointId?: string,
): TurnChangesResponse {
  const files = extractFiles(raw);
  const ok = httpOk && raw.ok !== false;
  const resolvedScope: ChangeScope = raw.scope === "session" ? "session" : scope;
  const checkpointId =
    typeof raw.turn_checkpoint_id === "string"
      ? raw.turn_checkpoint_id
      : typeof raw.checkpoint_id === "string"
        ? raw.checkpoint_id
        : fallbackCheckpointId ?? null;
  return {
    ok,
    scope: resolvedScope,
    session_id: typeof raw.session_id === "string" ? raw.session_id : fallbackSessionId,
    turn_checkpoint_id: checkpointId,
    turn_index: typeof raw.turn_index === "number" ? raw.turn_index : null,
    created_at:
      typeof raw.created_at === "number" || typeof raw.created_at === "string"
        ? raw.created_at
        : null,
    can_restore:
      typeof raw.can_restore === "boolean"
        ? raw.can_restore
        : typeof raw.restorable === "boolean"
          ? raw.restorable
          : Boolean(resolvedScope !== "session" && checkpointId && files.length > 0),
    can_restore_conversation:
      typeof raw.can_restore_conversation === "boolean"
        ? raw.can_restore_conversation
        : typeof raw.pre_turn_message_count === "number",
    pre_turn_message_count:
      typeof raw.pre_turn_message_count === "number" ? raw.pre_turn_message_count : null,
    truncated: Boolean(raw.truncated ?? false),
    truncated_reason:
      typeof raw.truncated_reason === "string" && raw.truncated_reason
        ? raw.truncated_reason
        : typeof raw.truncation_reason === "string" && raw.truncation_reason
          ? raw.truncation_reason
          : undefined,
    scope_notice: typeof raw.scope_notice === "string" ? raw.scope_notice : undefined,
    files,
    code: typeof raw.code === "string" ? raw.code : undefined,
    error: typeof raw.error === "string" ? raw.error : !ok ? `HTTP ${status}` : undefined,
  };
}

/** Convert a TurnChangedFile into the DeliverableDiff shape consumed by TextDiffView.tsx. */
export function toDeliverableDiff(file: TurnChangedFile): DeliverableDiff {
  if (file.diff) {
    return {
      ...file.diff,
      from_label_zh: file.diff.from_label_zh || "改动前",
      to_label_zh: file.diff.to_label_zh || "改动后",
      from_label_en: file.diff.from_label_en || "Before",
      to_label_en: file.diff.to_label_en || "After",
    };
  }
  const hasContent = Boolean(
    (file.hunks && file.hunks.length > 0) || (file.unified_diff && file.unified_diff.trim().length > 0),
  );
  const available = !file.is_binary && !file.baseline_unavailable && hasContent;
  const reason = file.is_binary
    ? "binary"
    : file.baseline_unavailable
      ? "baseline_unavailable"
      : file.truncated
        ? "truncated"
        : available
          ? "ok"
          : "unavailable";
  return {
    available,
    reason,
    from_revision_id: "",
    to_revision_id: "",
    from_draft_number: 0,
    to_draft_number: 0,
    from_label_zh: "改动前",
    to_label_zh: "改动后",
    from_label_en: "Before",
    to_label_en: "After",
    from_sha256: "",
    to_sha256: "",
    added_lines: file.added_lines ?? 0,
    removed_lines: file.removed_lines ?? 0,
    unchanged_lines: 0,
    unified_diff: file.unified_diff ?? "",
    hunks: file.hunks ?? [],
    summary_zh: file.is_binary
      ? "二进制文件不展示逐行文本差异。"
      : file.baseline_unavailable
        ? "该文件未记录改前文本基线，暂无法展示行级差异。"
        : file.truncated
          ? "文件内容超出安全展示上限，已截断。"
          : "",
    summary_en: file.is_binary
      ? "Line-level text diff is not shown for binary files."
      : file.baseline_unavailable
        ? "Pre-change baseline is unavailable for this file."
        : file.truncated
          ? "File diff was truncated at the safety limit."
          : "",
  };
}

export async function getSessionChanges(
  sessionId: string,
  scope: ChangeScope = "last_turn",
): Promise<TurnChangesResponse> {
  const params = new URLSearchParams({ scope });
  const res = await authedFetch(
    `${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/changes?${params.toString()}`,
  );
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  return normalizeTurnChangesResponse(data, scope, res.ok, res.status, sessionId);
}

export async function getTurnCheckpointDiff(
  checkpointId: string,
): Promise<TurnChangesResponse> {
  const res = await authedFetch(
    `${httpBase()}/v1/recovery/turn-checkpoints/${encodeURIComponent(checkpointId)}/diff`,
  );
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  return normalizeTurnChangesResponse(data, "last_turn", res.ok, res.status, undefined, checkpointId);
}

export async function rewindTurnCheckpointWithMode(
  checkpointId: string,
  opts?: { restoreMode?: RestoreMode; dryRun?: boolean },
): Promise<TurnCheckpointRewindWithModeResult> {
  const restoreMode: RestoreMode = opts?.restoreMode ?? "files_only";
  const res = await authedFetch(
    `${httpBase()}/v1/recovery/turn-checkpoints/${encodeURIComponent(checkpointId)}/rewind`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        dry_run: Boolean(opts?.dryRun),
        restore_mode: restoreMode,
      }),
    },
  );
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ...(data as unknown as TurnCheckpointRewindWithModeResult),
    ok,
    turn_checkpoint_id:
      typeof data.turn_checkpoint_id === "string" ? data.turn_checkpoint_id : checkpointId,
    restore_mode:
      data.restore_mode === "files_and_conversation" ? "files_and_conversation" : restoreMode,
    scope_notice: typeof data.scope_notice === "string" ? data.scope_notice : "",
    code:
      typeof data.code === "string"
        ? data.code
        : res.status === 409
          ? "session_running"
          : undefined,
    error:
      typeof data.error === "string"
        ? data.error
        : typeof data.text === "string" && !ok
          ? data.text
          : !ok
            ? `HTTP ${res.status}`
            : undefined,
  };
}
