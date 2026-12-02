// Project task Git worktree isolation API client (Pillar E3).
// Preserves TaskRecord.isolation 6 required keys and WORKTREE_STATES enum contract.

import type { DeliverableDiff, DiffHunk } from "./projectDeliverables";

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

export type WorktreeState = "ready" | "rolled_back" | "removed" | "failed";

export interface TaskWorktreeRecord {
  task_id: string;
  main_workspace: string;
  path: string;
  branch: string;
  base_commit: string;
  state: WorktreeState;
  head_commit?: string;
  changed_paths?: string[];
  dirty?: boolean;
  created_at?: number | string;
  updated_at?: number | string;
  forked_at_commit?: string;
  notes?: string;
}

export interface ProjectWorktreeListResponse {
  ok: boolean;
  project_id?: string;
  worktrees: TaskWorktreeRecord[];
  code?: string;
  error?: string;
}

export interface WorktreeDiffFile {
  path: string;
  change_kind: "added" | "modified" | "deleted";
  is_binary?: boolean;
  truncated?: boolean;
  added_lines?: number;
  removed_lines?: number;
  unified_diff?: string;
  hunks?: DiffHunk[];
  diff?: DeliverableDiff | null;
}

export interface WorktreeDiffResponse {
  ok: boolean;
  task_id?: string;
  branch?: string;
  base_commit?: string;
  head_commit?: string;
  files: WorktreeDiffFile[];
  unified_diff?: string;
  hunks?: DiffHunk[];
  diff?: DeliverableDiff | null;
  truncated?: boolean;
  code?: string;
  error?: string;
}

export interface WorktreeMergePreviewResponse {
  ok: boolean;
  can_merge: boolean;
  has_conflicts: boolean;
  conflicts: string[];
  changed_files?: string[];
  base_commit?: string;
  target_branch?: string;
  summary?: string;
  code?: string;
  error?: string;
}

export interface WorktreeActionResponse {
  ok: boolean;
  worktree?: TaskWorktreeRecord | null;
  commit?: string;
  dirty?: boolean;
  code?: string;
  error?: string;
}

const VALID_STATES = new Set<WorktreeState>(["ready", "rolled_back", "removed", "failed"]);

function normalizeState(raw: unknown): WorktreeState {
  const s = String(raw ?? "").trim();
  if (VALID_STATES.has(s as WorktreeState)) return s as WorktreeState;
  return "failed";
}

function normalizeChangeKind(raw: unknown): "added" | "modified" | "deleted" {
  const s = String(raw ?? "").trim().toLowerCase();
  if (s === "added" || s === "a" || s === "created" || s === "+") return "added";
  if (s === "deleted" || s === "d" || s === "removed" || s === "-") return "deleted";
  return "modified";
}

export function normalizeWorktreeRecord(
  raw: Record<string, unknown>,
): TaskWorktreeRecord | null {
  const taskId = String(raw.task_id ?? "").trim();
  const branch = String(raw.branch ?? "").trim();
  const path = String(raw.path ?? "").trim();
  if (!taskId && !branch && !path) return null;
  const changed = Array.isArray(raw.changed_paths)
    ? raw.changed_paths.map((p) => String(p ?? "")).filter(Boolean)
    : undefined;
  return {
    task_id: taskId,
    main_workspace: String(raw.main_workspace ?? ""),
    path,
    branch,
    base_commit: String(raw.base_commit ?? ""),
    state: normalizeState(raw.state),
    head_commit: typeof raw.head_commit === "string" ? raw.head_commit : undefined,
    changed_paths: changed,
    dirty:
      typeof raw.dirty === "boolean"
        ? raw.dirty
        : changed
          ? changed.length > 0
          : undefined,
    created_at:
      typeof raw.created_at === "number" || typeof raw.created_at === "string"
        ? raw.created_at
        : undefined,
    updated_at:
      typeof raw.updated_at === "number" || typeof raw.updated_at === "string"
        ? raw.updated_at
        : undefined,
    forked_at_commit:
      typeof raw.forked_at_commit === "string" ? raw.forked_at_commit : undefined,
    notes: typeof raw.notes === "string" ? raw.notes : undefined,
  };
}

function extractWorktree(data: Record<string, unknown>): TaskWorktreeRecord | null {
  const candidate =
    (data.worktree && typeof data.worktree === "object" ? data.worktree : null) ||
    (data.isolation && typeof data.isolation === "object" ? data.isolation : null) ||
    (data.task_id || data.branch ? data : null);
  return candidate ? normalizeWorktreeRecord(candidate as Record<string, unknown>) : null;
}

export function worktreeDiffToDeliverableDiff(
  fileOrResp: WorktreeDiffFile | WorktreeDiffResponse,
  baseCommit?: string,
  branch?: string,
): DeliverableDiff {
  if (fileOrResp.diff) {
    return fileOrResp.diff;
  }
  const unified = fileOrResp.unified_diff ?? "";
  const hunks = fileOrResp.hunks ?? [];
  const isBinary = "is_binary" in fileOrResp ? Boolean(fileOrResp.is_binary) : false;
  const available = !isBinary && (hunks.length > 0 || unified.trim().length > 0);
  const added =
    "added_lines" in fileOrResp && typeof fileOrResp.added_lines === "number"
      ? fileOrResp.added_lines
      : 0;
  const removed =
    "removed_lines" in fileOrResp && typeof fileOrResp.removed_lines === "number"
      ? fileOrResp.removed_lines
      : 0;
  const shortBase = baseCommit ? baseCommit.slice(0, 8) : "base";
  const branchLabel = branch || "worktree";
  return {
    available,
    reason: isBinary ? "binary" : available ? "ok" : "empty",
    from_revision_id: shortBase,
    to_revision_id: branchLabel,
    from_draft_number: 0,
    to_draft_number: 0,
    from_label_zh: `基线 ${shortBase}`,
    to_label_zh: `分支 ${branchLabel}`,
    from_label_en: `Base ${shortBase}`,
    to_label_en: `Branch ${branchLabel}`,
    from_sha256: "",
    to_sha256: "",
    added_lines: added,
    removed_lines: removed,
    unchanged_lines: 0,
    unified_diff: unified,
    hunks,
    summary_zh: isBinary
      ? "二进制文件不展示行级文本差异。"
      : available
        ? ""
        : "相对基线提交暂无文本差异。",
    summary_en: isBinary
      ? "Binary file diff is not shown line by line."
      : available
        ? ""
        : "No text differences relative to the base commit.",
  };
}

export async function listProjectWorktrees(
  projectId: string,
): Promise<ProjectWorktreeListResponse> {
  const res = await authedFetch(
    `${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/worktrees`,
  );
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const rawList = Array.isArray(data.worktrees)
    ? data.worktrees
    : Array.isArray(data.tasks)
      ? data.tasks
      : [];
  const worktrees = rawList
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map(normalizeWorktreeRecord)
    .filter((item): item is TaskWorktreeRecord => item !== null);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    project_id: typeof data.project_id === "string" ? data.project_id : projectId,
    worktrees,
    code: typeof data.code === "string" ? data.code : undefined,
    error: typeof data.error === "string" ? data.error : !ok ? `HTTP ${res.status}` : undefined,
  };
}

export async function createTaskWorktree(
  projectId: string,
  taskId: string,
  opts?: { branch?: string },
): Promise<WorktreeActionResponse> {
  const payload = opts?.branch ? { branch: opts.branch } : {};
  const res = await authedFetch(
    `${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(taskId)}/worktree`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
  );
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    worktree: extractWorktree(data),
    code: typeof data.code === "string" ? data.code : undefined,
    error: typeof data.error === "string" ? data.error : !ok ? `HTTP ${res.status}` : undefined,
  };
}

export async function getTaskWorktreeDiff(
  projectId: string,
  taskId: string,
): Promise<WorktreeDiffResponse> {
  const res = await authedFetch(
    `${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(taskId)}/worktree/diff`,
  );
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  const rawFiles = Array.isArray(data.files) ? data.files : [];
  const files: WorktreeDiffFile[] = rawFiles
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map((f) => ({
      path: String(f.rel_path || f.path || f.file || ""),
      change_kind: normalizeChangeKind(f.change_kind ?? f.kind ?? f.status),
      is_binary: Boolean(f.is_binary ?? f.binary ?? false),
      truncated: Boolean(f.truncated ?? f.too_large ?? false),
      added_lines: typeof f.added_lines === "number" ? f.added_lines : undefined,
      removed_lines: typeof f.removed_lines === "number" ? f.removed_lines : undefined,
      unified_diff: typeof f.unified_diff === "string" ? f.unified_diff : undefined,
      hunks: Array.isArray(f.hunks) ? (f.hunks as DiffHunk[]) : undefined,
      diff: f.diff && typeof f.diff === "object" ? (f.diff as DeliverableDiff) : null,
    }))
    .filter((f) => f.path.length > 0);
  return {
    ok,
    task_id: typeof data.task_id === "string" ? data.task_id : taskId,
    branch: typeof data.branch === "string" ? data.branch : undefined,
    base_commit: typeof data.base_commit === "string" ? data.base_commit : undefined,
    head_commit: typeof data.head_commit === "string" ? data.head_commit : undefined,
    files,
    unified_diff: typeof data.unified_diff === "string" ? data.unified_diff : undefined,
    hunks: Array.isArray(data.hunks) ? (data.hunks as DiffHunk[]) : undefined,
    diff: data.diff && typeof data.diff === "object" ? (data.diff as DeliverableDiff) : null,
    truncated: Boolean(data.truncated ?? false),
    code: typeof data.code === "string" ? data.code : undefined,
    error: typeof data.error === "string" ? data.error : !ok ? `HTTP ${res.status}` : undefined,
  };
}

export async function previewTaskWorktreeMerge(
  projectId: string,
  taskId: string,
): Promise<WorktreeMergePreviewResponse> {
  const res = await authedFetch(
    `${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(taskId)}/worktree/merge-preview`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    },
  );
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  const conflicts = Array.isArray(data.conflicts)
    ? data.conflicts.map((c) => String(c ?? "")).filter(Boolean)
    : [];
  const hasConflicts =
    typeof data.has_conflicts === "boolean" ? data.has_conflicts : conflicts.length > 0;
  const canMerge =
    typeof data.can_merge === "boolean"
      ? data.can_merge
      : typeof data.clean === "boolean"
        ? data.clean
        : ok && !hasConflicts;
  const changedFiles = Array.isArray(data.changed_files)
    ? data.changed_files.map((c) => String(c ?? "")).filter(Boolean)
    : undefined;
  return {
    ok,
    can_merge: canMerge,
    has_conflicts: hasConflicts,
    conflicts,
    changed_files: changedFiles,
    base_commit: typeof data.base_commit === "string" ? data.base_commit : undefined,
    target_branch: typeof data.target_branch === "string" ? data.target_branch : undefined,
    summary:
      typeof data.summary === "string"
        ? data.summary
        : typeof data.message === "string"
          ? data.message
          : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: typeof data.error === "string" ? data.error : !ok ? `HTTP ${res.status}` : undefined,
  };
}

export async function forkTaskWorktree(
  projectId: string,
  taskId: string,
  opts?: { commitMessage?: string; targetBranch?: string },
): Promise<WorktreeActionResponse> {
  const payload: Record<string, string> = {};
  if (opts?.commitMessage) {
    payload.message = opts.commitMessage;
    payload.commit_message = opts.commitMessage;
  }
  if (opts?.targetBranch) payload.target_branch = opts.targetBranch;
  const res = await authedFetch(
    `${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(taskId)}/worktree/fork`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
  );
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    worktree: extractWorktree(data),
    commit:
      typeof data.commit === "string"
        ? data.commit
        : typeof data.forked_at_commit === "string"
          ? data.forked_at_commit
          : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: typeof data.error === "string" ? data.error : !ok ? `HTTP ${res.status}` : undefined,
  };
}

export async function rollbackTaskWorktree(
  projectId: string,
  taskId: string,
): Promise<WorktreeActionResponse> {
  const res = await authedFetch(
    `${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(taskId)}/worktree/rollback`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    },
  );
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    worktree: extractWorktree(data),
    code: typeof data.code === "string" ? data.code : undefined,
    error: typeof data.error === "string" ? data.error : !ok ? `HTTP ${res.status}` : undefined,
  };
}

export async function deleteTaskWorktree(
  projectId: string,
  taskId: string,
  opts?: { force?: boolean },
): Promise<WorktreeActionResponse> {
  const query = opts?.force ? "?force=1" : "";
  const res = await authedFetch(
    `${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(taskId)}/worktree${query}`,
    {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force: Boolean(opts?.force) }),
    },
  );
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    worktree: extractWorktree(data),
    dirty:
      typeof data.dirty === "boolean"
        ? data.dirty
        : data.code === "worktree_dirty" || data.code === "dirty_worktree",
    code: typeof data.code === "string" ? data.code : undefined,
    error: typeof data.error === "string" ? data.error : !ok ? `HTTP ${res.status}` : undefined,
  };
}
