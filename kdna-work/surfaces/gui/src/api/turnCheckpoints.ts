// Turn-level file checkpoints & one-click rewind API client.
// Kept modular in src/api/turnCheckpoints.ts so Wave 2 can wire routes cleanly
// without touching src/api.ts.

declare const __COWORKER_DEV_TOKEN__: string;

const httpBase = (): string =>
  (globalThis as Record<string, unknown>).__COWORKER_HTTP__ as string ||
  ((import.meta as unknown as { env?: Record<string, string> }).env?.VITE_COWORKER_HTTP) ||
  "http://127.0.0.1:8765";

const apiToken = (): string =>
  (globalThis as Record<string, unknown>).__COWORKER_API_TOKEN__ as string ||
  ((import.meta as unknown as { env?: Record<string, string> }).env?.VITE_COWORKER_API_TOKEN) ||
  (typeof __COWORKER_DEV_TOKEN__ === "string" ? __COWORKER_DEV_TOKEN__ : "");

function authedFetch(input: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = apiToken();
  if (token) headers.set("X-Kdna-Work-Token", token);
  return globalThis.fetch(input, { ...init, headers });
}

export interface TurnCheckpointModifiedFile {
  snapshot_id: string;
  path: string;
  bytes: number;
  sha256: string;
  current_exists: boolean;
  current_bytes: number;
  current_sha256: string;
  will_change: boolean;
  is_dir: boolean;
  source: string;
  at: number;
  payload_available: boolean;
}

export interface TurnCheckpoint {
  turn_checkpoint_id: string;
  run: string;
  session_id: string;
  turn_index: number;
  created_at: number;
  reverted_at: number | null;
  backup_checkpoint_id: string | null;
  file_count: number;
  restorable: boolean;
  modified_files: TurnCheckpointModifiedFile[];
}

export interface TurnCheckpointCoverage {
  covered: string[];
  not_covered: string[];
}

export interface TurnCheckpointListResponse {
  ok: boolean;
  session_id: string;
  checkpoints: TurnCheckpoint[];
  total: number;
  truncated: number;
  scope_notice: string;
  coverage?: TurnCheckpointCoverage;
}

export interface TurnCheckpointPreviewFile {
  snapshot_id: string;
  path: string;
  source: string;
  reason: string;
  at: number;
  is_dir: boolean;
  bytes: number;
  snapshot_bytes: number;
  snapshot_sha256: string;
  current_exists: boolean;
  current_bytes: number;
  current_sha256: string;
  bytes_delta: number;
  payload_available: boolean;
  will_change: boolean;
  action: "restore" | "unchanged" | "blocked";
  issue: string;
}

export interface TurnCheckpointRewindPreview {
  ok: boolean;
  dry_run?: true;
  turn_checkpoint_id: string;
  run?: string;
  session_id?: string;
  turn_index?: number;
  created_at?: number;
  reverted_at?: number | null;
  can_rewind?: boolean;
  files?: TurnCheckpointPreviewFile[];
  unrestorable_files?: Array<{ path: string; snapshot_id: string; issue: string }>;
  summary?: {
    total_files: number;
    will_restore: number;
    already_matching: number;
    blocked: number;
    total_snapshot_bytes: number;
    total_current_bytes: number;
  };
  reason?: string;
  text?: string;
  scope_notice: string;
  coverage?: TurnCheckpointCoverage;
}

export interface TurnCheckpointRestoredFile {
  snapshot_id: string;
  path: string;
  bytes: number;
  sha256: string;
  verified_sha256: boolean;
  is_dir: boolean;
}

export interface TurnCheckpointBackupSnapshot {
  id: string;
  path: string;
  bytes: number;
  sha256: string;
  at: number;
  reason: string;
}

export interface TurnCheckpointRewindResult {
  ok: boolean;
  dry_run?: false;
  turn_checkpoint_id: string;
  run?: string;
  session_id?: string;
  turn_index?: number;
  reverted_at?: number;
  restored_files?: TurnCheckpointRestoredFile[];
  backup_checkpoint_id?: string | null;
  backup_snapshots?: TurnCheckpointBackupSnapshot[];
  summary?: {
    restored_count: number;
    backup_count: number;
    total_restored_bytes: number;
  };
  reason?: string;
  text?: string;
  scope_notice: string;
  coverage?: TurnCheckpointCoverage;
}

export async function listTurnCheckpoints(opts?: {
  sessionId?: string;
  limit?: number;
}): Promise<TurnCheckpointListResponse> {
  const params = new URLSearchParams();
  if (opts?.limit && opts.limit > 0) params.set("limit", String(opts.limit));
  const query = params.toString() ? `?${params.toString()}` : "";
  const url = opts?.sessionId
    ? `${httpBase()}/v1/sessions/${encodeURIComponent(opts.sessionId)}/turn-checkpoints${query}`
    : `${httpBase()}/v1/recovery/turn-checkpoints${query}`;
  const res = await authedFetch(url);
  if (!res.ok) throw new Error(`turn_checkpoints: HTTP ${res.status}`);
  return res.json();
}

export async function previewTurnCheckpointRewind(
  checkpointId: string,
): Promise<TurnCheckpointRewindPreview> {
  const res = await authedFetch(
    `${httpBase()}/v1/recovery/turn-checkpoints/${encodeURIComponent(checkpointId)}/preview`,
    { method: "POST" },
  );
  return res.json();
}

export async function rewindTurnCheckpoint(
  checkpointId: string,
): Promise<TurnCheckpointRewindResult> {
  const res = await authedFetch(
    `${httpBase()}/v1/recovery/turn-checkpoints/${encodeURIComponent(checkpointId)}/rewind`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dry_run: false }),
    },
  );
  return res.json();
}
