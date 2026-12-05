// Wave 2 typed API client for KDNA Work's 3-layer personal cognitive system:
// 1. Soul KDNA Cognitive Mirror (/v1/soul/*) + Tauri OS authentication bridge
// 2. Unified Bi-Temporal Memory (/v1/memory/*) + Conversation Distill-to-Note
// 3. Fragmented Notes & Bounded AI Organize (/v1/notes/*)

import { decodeBase64ToBytes } from "../tauri";

declare const __COWORKER_DEV_TOKEN__: string;

const httpBase = (): string =>
  ((globalThis as Record<string, unknown>).__COWORKER_HTTP__ as string) ||
  (import.meta as unknown as { env?: Record<string, string> }).env?.VITE_COWORKER_HTTP ||
  "http://127.0.0.1:8765";

const apiToken = (): string =>
  ((globalThis as Record<string, unknown>).__COWORKER_API_TOKEN__ as string) ||
  (import.meta as unknown as { env?: Record<string, string> }).env?.VITE_COWORKER_API_TOKEN ||
  (typeof __COWORKER_DEV_TOKEN__ === "string" ? __COWORKER_DEV_TOKEN__ : "");

function authedFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = apiToken();
  if (token) headers.set("X-Kdna-Work-Token", token);
  const url = path.startsWith("http://") || path.startsWith("https://") ? path : `${httpBase()}${path}`;
  return globalThis.fetch(url, { ...init, headers });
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

function errFrom(res: Response, data: Record<string, unknown>, ok: boolean): string | undefined {
  if (typeof data.error === "string" && data.error.trim()) return data.error;
  if (!ok) return `HTTP ${res.status}`;
  return undefined;
}

// ============================================================================
// 1. Soul KDNA Cognitive Mirror (/v1/soul/*) & Tauri OS Auth
// ============================================================================

export type SoulSignalKind =
  | "direct_expression"
  | "correction"
  | "explicit_endorsement"
  | "authored_corpus";

export interface SoulTargetTopicHint {
  mode: "new" | "existing";
  topic_id?: string;
  topic_title: string;
}

export interface SoulMergedFrom {
  source_asset_id: string;
  source_terminal: string;
}

export interface SoulCorpusJob {
  job_id: string;
  title: string;
  source_type: string;
  total_chunks: number;
  completed_chunks: number;
  extracted_count: number;
  has_more: boolean;
  created_at: string;
}

export interface SoulJudgment {
  id: string;
  statement: string;
  applies_when?: string | null;
  boundary?: string | null;
  rationale?: string | null;
  source_quote?: string | null;
  confirmed_at?: string | null;
}

export interface SoulTopic {
  id: string;
  question: string;
  created_at?: string | null;
  updated_at?: string | null;
  origin_terminal?: string | null;
  merged_from?: SoulMergedFrom | null;
  judgments: SoulJudgment[];
}

export interface SoulCandidate {
  id: string;
  target_topic_id?: string | null;
  proposed_question: string;
  proposed_statement: string;
  proposed_applies_when?: string | null;
  proposed_boundary?: string | null;
  proposed_rationale?: string | null;
  source_quote?: string | null;
  source_label?: string | null;
  source_kind?: string | null;
  created_at?: string | null;
  signal_kind?: SoulSignalKind | string;
  suggested_boundaries?: string[];
  prior_context_excerpt?: string | null;
  target_topic_hint?: SoulTargetTopicHint | null;
  status?: "pending" | "snoozed" | string;
  source_terminal?: string | null;
  source_asset_id?: string | null;
}

export interface SoulExportReceipt {
  id: string;
  exported_at: string;
  filename?: string | null;
  sha256?: string | null;
  verified?: boolean;
  version?: string | null;
  asset_id?: string | null;
}

export interface SoulStatus {
  ok: boolean;
  initialized: boolean;
  locked: boolean;
  asset_id: string;
  version: string;
  topic_count: number;
  judgment_count: number;
  pending_candidate_count: number;
  auto_extract: boolean;
  encrypted: boolean;
  key_fingerprint?: string | null;
  has_soul_file?: boolean;
  terminal_label?: string;
  vault_id?: string;
  candidate_cap?: number;
  snoozed_count?: number;
  muted?: boolean;
  corpus_jobs?: SoulCorpusJob[];
  topics: SoulTopic[];
  candidates: SoulCandidate[];
  export_receipts: SoulExportReceipt[];
  code?: string;
  error?: string;
}

export interface SoulConfirmCandidateRequest {
  edited_conclusion?: string;
  edited_boundaries?: string[];
  selected_suggested_boundaries?: string[];
  target_topic_id?: string;
}

export interface SoulSettingsPatch {
  enabled?: boolean;
  auto_extract?: boolean;
  muted?: boolean;
  terminal_label?: string;
}

export interface SoulActionResponse {
  ok: boolean;
  bootstrapped?: boolean;
  status?: SoulStatus;
  topic?: SoulTopic;
  judgment?: SoulJudgment;
  candidate_id?: string;
  candidate?: SoulCandidate;
  ignored_id?: string;
  auto_extract?: boolean;
  muted?: boolean;
  terminal_label?: string;
  code?: string;
  error?: string;
}

export interface SoulCorpusGrowRequest {
  title?: string;
  source_type: "file" | "paste" | "url";
  filename?: string;
  content_b64?: string;
  text?: string;
  url?: string;
  extract_first?: boolean;
}

export interface SoulCorpusGrowResponse {
  ok: boolean;
  job?: SoulCorpusJob;
  candidates_added: number;
  status?: SoulStatus;
  code?: string;
  error?: string;
}

export interface SoulMineResponse {
  ok: boolean;
  scanned: number;
  candidates_added: number;
  status?: SoulStatus;
  code?: string;
  error?: string;
}

export type SoulImportDiffBucket = "added" | "identical" | "boundary_enrichment" | "conflict";

export interface SoulImportDiffItem {
  item_id: string;
  bucket: SoulImportDiffBucket;
  topic_title: string;
  incoming_conclusion: string;
  incoming_boundaries: string[];
  incoming_reasons: string[];
  local_topic_id?: string | null;
  local_topic_title?: string | null;
  local_conclusion?: string | null;
  local_boundaries?: string[];
}

export interface SoulImportPreviewRequest {
  filename?: string;
  content_b64: string;
  passphrase?: string;
}

export interface SoulImportPreviewResponse {
  ok: boolean;
  preview_id: string;
  source_asset_id: string;
  source_terminal: string;
  source_version: string;
  counts: {
    added: number;
    identical: number;
    boundary_enrichment: number;
    conflict: number;
  };
  items: SoulImportDiffItem[];
  code?: string;
  error?: string;
}

export type SoulImportDecisionAction = "accept" | "keep_local" | "keep_both_scoped";

export interface SoulImportDecision {
  item_id: string;
  action: SoulImportDecisionAction;
  local_scope?: string;
  incoming_scope?: string;
}

export interface SoulImportApplyRequest {
  preview_id: string;
  mode: "calibration_deck" | "direct_restore";
  decisions: SoulImportDecision[];
  initialize_if_missing?: true;
}

export interface SoulImportApplyResponse {
  ok: boolean;
  applied: number;
  queued: number;
  skipped: number;
  status?: SoulStatus;
  code?: string;
  error?: string;
}

export interface SoulForkExportRequest {
  export_passphrase: string;
  os_auth_receipt?: string;
  local_passphrase?: string;
  confirmed_risk: true;
}

export interface SoulForkExportResponse {
  ok: boolean;
  bytes_b64?: string;
  filename?: string;
  sha256?: string;
  verified?: boolean;
  readback_verified?: boolean;
  receipt?: SoulExportReceipt;
  code?: string;
  error?: string;
}

export interface SoulRawReadResponse {
  ok: boolean;
  bytes?: Uint8Array;
  bytes_b64?: string;
  filename: string;
  sha256?: string;
  asset_id?: string;
  version?: string;
  code?: string;
  error?: string;
}

export interface OsAuthResult {
  authenticated: boolean;
  receipt?: string;
  method: "biometric" | "device_passcode" | "windows_hello" | "polkit" | "none" | string;
  fallback_required: boolean;
  error?: string;
}

function normalizeSoulJudgment(raw: Record<string, unknown>): SoulJudgment {
  return {
    id: String(raw.id ?? ""),
    statement: String(raw.statement ?? ""),
    applies_when: typeof raw.applies_when === "string" ? raw.applies_when : null,
    boundary: typeof raw.boundary === "string" ? raw.boundary : null,
    rationale: typeof raw.rationale === "string" ? raw.rationale : null,
    source_quote: typeof raw.source_quote === "string" ? raw.source_quote : null,
    confirmed_at: typeof raw.confirmed_at === "string" ? raw.confirmed_at : null,
  };
}

function normalizeSoulCorpusJob(raw: Record<string, unknown>): SoulCorpusJob {
  const total = typeof raw.total_chunks === "number" && Number.isFinite(raw.total_chunks) ? raw.total_chunks : 0;
  const completed =
    typeof raw.completed_chunks === "number" && Number.isFinite(raw.completed_chunks) ? raw.completed_chunks : 0;
  return {
    job_id: String(raw.job_id ?? raw.id ?? ""),
    title: String(raw.title ?? ""),
    source_type: String(raw.source_type ?? "paste"),
    total_chunks: total,
    completed_chunks: completed,
    extracted_count:
      typeof raw.extracted_count === "number" && Number.isFinite(raw.extracted_count) ? raw.extracted_count : 0,
    has_more: typeof raw.has_more === "boolean" ? raw.has_more : completed < total,
    created_at: typeof raw.created_at === "string" ? raw.created_at : "",
  };
}

function normalizeSoulTopic(raw: Record<string, unknown>): SoulTopic {
  const rawJudgments = Array.isArray(raw.judgments) ? raw.judgments : [];
  const rawMerged = raw.merged_from && typeof raw.merged_from === "object" && !Array.isArray(raw.merged_from)
    ? (raw.merged_from as Record<string, unknown>)
    : null;
  const mergedFrom: SoulMergedFrom | null = rawMerged
    ? {
        source_asset_id: String(rawMerged.source_asset_id ?? ""),
        source_terminal: String(rawMerged.source_terminal ?? ""),
      }
    : null;
  return {
    id: String(raw.id ?? ""),
    question: String(raw.question ?? ""),
    created_at: typeof raw.created_at === "string" ? raw.created_at : null,
    updated_at: typeof raw.updated_at === "string" ? raw.updated_at : null,
    origin_terminal: typeof raw.origin_terminal === "string" ? raw.origin_terminal : null,
    merged_from: mergedFrom,
    judgments: rawJudgments
      .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
      .map(normalizeSoulJudgment),
  };
}

function normalizeSoulCandidate(raw: Record<string, unknown>): SoulCandidate {
  const rawBoundaries = Array.isArray(raw.suggested_boundaries)
    ? raw.suggested_boundaries.filter((b): b is string => typeof b === "string" && b.trim().length > 0)
    : undefined;
  const rawHint =
    raw.target_topic_hint && typeof raw.target_topic_hint === "object" && !Array.isArray(raw.target_topic_hint)
      ? (raw.target_topic_hint as Record<string, unknown>)
      : null;
  const targetHint: SoulTargetTopicHint | null = rawHint
    ? {
        mode: rawHint.mode === "existing" ? "existing" : "new",
        ...(typeof rawHint.topic_id === "string" && rawHint.topic_id ? { topic_id: rawHint.topic_id } : {}),
        topic_title: String(rawHint.topic_title ?? raw.proposed_question ?? ""),
      }
    : null;
  return {
    id: String(raw.id ?? ""),
    target_topic_id: typeof raw.target_topic_id === "string" ? raw.target_topic_id : null,
    proposed_question: String(raw.proposed_question ?? ""),
    proposed_statement: String(raw.proposed_statement ?? ""),
    proposed_applies_when: typeof raw.proposed_applies_when === "string" ? raw.proposed_applies_when : null,
    proposed_boundary: typeof raw.proposed_boundary === "string" ? raw.proposed_boundary : null,
    proposed_rationale: typeof raw.proposed_rationale === "string" ? raw.proposed_rationale : null,
    source_quote: typeof raw.source_quote === "string" ? raw.source_quote : null,
    source_label: typeof raw.source_label === "string" ? raw.source_label : null,
    source_kind: typeof raw.source_kind === "string" ? raw.source_kind : null,
    created_at: typeof raw.created_at === "string" ? raw.created_at : null,
    signal_kind: typeof raw.signal_kind === "string" ? raw.signal_kind : undefined,
    suggested_boundaries: rawBoundaries,
    prior_context_excerpt: typeof raw.prior_context_excerpt === "string" ? raw.prior_context_excerpt : null,
    target_topic_hint: targetHint,
    status: typeof raw.status === "string" ? raw.status : "pending",
    source_terminal: typeof raw.source_terminal === "string" ? raw.source_terminal : null,
    source_asset_id: typeof raw.source_asset_id === "string" ? raw.source_asset_id : null,
  };
}

function normalizeSoulReceipt(raw: Record<string, unknown>): SoulExportReceipt {
  return {
    id: String(raw.id ?? ""),
    exported_at: String(raw.exported_at ?? ""),
    filename: typeof raw.filename === "string" ? raw.filename : null,
    sha256: typeof raw.sha256 === "string" ? raw.sha256 : null,
    verified: Boolean(raw.verified),
    version: typeof raw.version === "string" ? raw.version : null,
    asset_id: typeof raw.asset_id === "string" ? raw.asset_id : null,
  };
}

export function normalizeSoulStatus(data: Record<string, unknown>, ok: boolean, error?: string): SoulStatus {
  const topics = (Array.isArray(data.topics) ? data.topics : [])
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map(normalizeSoulTopic);
  const candidates = (Array.isArray(data.candidates) ? data.candidates : [])
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map(normalizeSoulCandidate);
  const exportReceipts = (Array.isArray(data.export_receipts) ? data.export_receipts : [])
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map(normalizeSoulReceipt);
  const corpusJobs = (Array.isArray(data.corpus_jobs) ? data.corpus_jobs : [])
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map(normalizeSoulCorpusJob);
  const totalJudgments = topics.reduce((sum, topic) => sum + topic.judgments.length, 0);
  const pendingFallback = candidates.filter((c) => c.status !== "snoozed").length;
  const snoozedFallback = candidates.filter((c) => c.status === "snoozed").length;
  return {
    ok,
    initialized: Boolean(data.initialized),
    locked: data.locked === true,
    asset_id: typeof data.asset_id === "string" ? data.asset_id : "",
    version: typeof data.version === "string" ? data.version : "1.0.0",
    topic_count: typeof data.topic_count === "number" ? data.topic_count : topics.length,
    judgment_count: typeof data.judgment_count === "number" ? data.judgment_count : totalJudgments,
    pending_candidate_count:
      typeof data.pending_candidate_count === "number"
        ? data.pending_candidate_count
        : pendingFallback,
    auto_extract: data.auto_extract !== false,
    encrypted: data.encrypted !== false,
    key_fingerprint: typeof data.key_fingerprint === "string" ? data.key_fingerprint : null,
    has_soul_file: typeof data.has_soul_file === "boolean" ? data.has_soul_file : Boolean(data.initialized),
    terminal_label: typeof data.terminal_label === "string" ? data.terminal_label : undefined,
    vault_id: typeof data.vault_id === "string" ? data.vault_id : undefined,
    candidate_cap: typeof data.candidate_cap === "number" ? data.candidate_cap : undefined,
    snoozed_count: typeof data.snoozed_count === "number" ? data.snoozed_count : snoozedFallback,
    muted: typeof data.muted === "boolean" ? data.muted : false,
    corpus_jobs: corpusJobs,
    topics,
    candidates,
    export_receipts: exportReceipts,
    code: typeof data.code === "string" ? data.code : undefined,
    error,
  };
}

export async function getSoulStatus(): Promise<SoulStatus> {
  const res = await authedFetch("/v1/soul/status", { cache: "no-store" });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  return normalizeSoulStatus(data, res.ok && data.ok === true && typeof data.initialized === "boolean");
}

type SoulAccessAction = "bootstrap" | "unlock" | "legacy";
let pendingSoulAccess: { action: SoulAccessAction; response: Promise<SoulActionResponse> } | undefined;

async function sendSoulAccess(action: SoulAccessAction): Promise<SoulActionResponse> {
  const init: RequestInit = { method: "POST", cache: "no-store" };
  if (action !== "unlock") {
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(action === "legacy" ? { legacy_key: true } : {});
  }
  const res = await authedFetch(action === "bootstrap" ? "/v1/soul/bootstrap" : "/v1/soul/unlock", init);
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const status = data.status && typeof data.status === "object" ? data.status as Record<string, unknown> : data;
  return {
    ok: res.ok && data.ok === true,
    bootstrapped: Boolean(data.bootstrapped),
    status: typeof status.initialized === "boolean" && status.ok !== false
      ? normalizeSoulStatus(status, true)
      : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
  };
}

function requestSoulAccess(action: SoulAccessAction): Promise<SoulActionResponse> {
  if (pendingSoulAccess) {
    return pendingSoulAccess.action === action
      ? pendingSoulAccess.response
      : Promise.resolve({ ok: false, code: "SOUL_KEY_BUSY" });
  }
  const response = sendSoulAccess(action).finally(() => { pendingSoulAccess = undefined; });
  pendingSoulAccess = { action, response };
  return response;
}

export function bootstrapSoul(): Promise<SoulActionResponse> {
  return requestSoulAccess("bootstrap");
}

export function unlockSoul(legacyKey = false): Promise<SoulActionResponse> {
  return requestSoulAccess(legacyKey ? "legacy" : "unlock");
}

export function soulAccessErrorKey(code?: string): string | undefined {
  switch (code) {
    case "SOUL_KEY_BUSY": return "soulScreen.accessBusy";
    case "SOUL_KEY_TIMEOUT": return "soulScreen.accessTimeout";
    case "SOUL_KEY_UNAVAILABLE": return "soulScreen.keyUnavailable";
    case "SOUL_LOCKED": return "soulScreen.accessLocked";
    case "SOUL_LEGACY_KEY_AVAILABLE": return "soulScreen.legacyKeyAvailable";
    default: return undefined;
  }
}

export async function confirmSoulCandidate(
  candidateId: string,
  payload?: SoulConfirmCandidateRequest,
): Promise<SoulActionResponse> {
  const res = await authedFetch(`/v1/soul/candidates/${encodeURIComponent(candidateId)}/confirm`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload ?? {}),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    topic:
      data.topic && typeof data.topic === "object"
        ? normalizeSoulTopic(data.topic as Record<string, unknown>)
        : undefined,
    judgment:
      data.judgment && typeof data.judgment === "object"
        ? normalizeSoulJudgment(data.judgment as Record<string, unknown>)
        : undefined,
    status:
      data.status && typeof data.status === "object"
        ? normalizeSoulStatus(data.status as Record<string, unknown>, ok)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function ignoreSoulCandidate(candidateId: string): Promise<SoulActionResponse> {
  const res = await authedFetch(`/v1/soul/candidates/${encodeURIComponent(candidateId)}/ignore`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    ignored_id: typeof data.ignored_id === "string" ? data.ignored_id : candidateId,
    status:
      data.status && typeof data.status === "object"
        ? normalizeSoulStatus(data.status as Record<string, unknown>, ok)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function snoozeSoulCandidate(candidateId: string): Promise<SoulActionResponse> {
  const res = await authedFetch(`/v1/soul/candidates/${encodeURIComponent(candidateId)}/snooze`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    candidate_id: typeof data.candidate_id === "string" ? data.candidate_id : candidateId,
    status:
      data.status && typeof data.status === "object"
        ? normalizeSoulStatus(data.status as Record<string, unknown>, ok)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function undoSoulCandidate(candidateId: string): Promise<SoulActionResponse> {
  const res = await authedFetch(`/v1/soul/candidates/${encodeURIComponent(candidateId)}/undo`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    candidate:
      data.candidate && typeof data.candidate === "object"
        ? normalizeSoulCandidate(data.candidate as Record<string, unknown>)
        : undefined,
    status:
      data.status && typeof data.status === "object"
        ? normalizeSoulStatus(data.status as Record<string, unknown>, ok)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function deleteSoulTopic(topicId: string): Promise<SoulActionResponse> {
  const res = await authedFetch(`/v1/soul/topics/${encodeURIComponent(topicId)}`, {
    method: "DELETE",
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    status:
      data.status && typeof data.status === "object"
        ? normalizeSoulStatus(data.status as Record<string, unknown>, ok)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function deleteSoulJudgment(judgmentId: string): Promise<SoulActionResponse> {
  const res = await authedFetch(`/v1/soul/judgments/${encodeURIComponent(judgmentId)}`, {
    method: "DELETE",
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    status:
      data.status && typeof data.status === "object"
        ? normalizeSoulStatus(data.status as Record<string, unknown>, ok)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function updateSoulSettings(patch: SoulSettingsPatch): Promise<SoulActionResponse> {
  const res = await authedFetch("/v1/soul/settings", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    auto_extract: typeof data.auto_extract === "boolean" ? data.auto_extract : patch.auto_extract,
    muted: typeof data.muted === "boolean" ? data.muted : patch.muted,
    terminal_label: typeof data.terminal_label === "string" ? data.terminal_label : patch.terminal_label,
    status:
      data.status && typeof data.status === "object"
        ? normalizeSoulStatus(data.status as Record<string, unknown>, ok)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function growSoulCorpus(req: SoulCorpusGrowRequest): Promise<SoulCorpusGrowResponse> {
  const res = await authedFetch("/v1/soul/grow/corpus", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    job:
      data.job && typeof data.job === "object"
        ? normalizeSoulCorpusJob(data.job as Record<string, unknown>)
        : undefined,
    candidates_added:
      typeof data.candidates_added === "number" && Number.isFinite(data.candidates_added)
        ? data.candidates_added
        : 0,
    status:
      data.status && typeof data.status === "object"
        ? normalizeSoulStatus(data.status as Record<string, unknown>, ok)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function growSoulCorpusNextChunk(jobId: string): Promise<SoulCorpusGrowResponse> {
  const res = await authedFetch(`/v1/soul/grow/corpus/${encodeURIComponent(jobId)}/next-chunk`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    job:
      data.job && typeof data.job === "object"
        ? normalizeSoulCorpusJob(data.job as Record<string, unknown>)
        : undefined,
    candidates_added:
      typeof data.candidates_added === "number" && Number.isFinite(data.candidates_added)
        ? data.candidates_added
        : 0,
    status:
      data.status && typeof data.status === "object"
        ? normalizeSoulStatus(data.status as Record<string, unknown>, ok)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function deleteSoulCorpusJob(jobId: string): Promise<SoulActionResponse> {
  const res = await authedFetch(`/v1/soul/grow/corpus/${encodeURIComponent(jobId)}`, {
    method: "DELETE",
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    status:
      data.status && typeof data.status === "object"
        ? normalizeSoulStatus(data.status as Record<string, unknown>, ok)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function mineSoulNotes(): Promise<SoulMineResponse> {
  const res = await authedFetch("/v1/soul/grow/mine-notes", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    scanned: typeof data.scanned === "number" && Number.isFinite(data.scanned) ? data.scanned : 0,
    candidates_added:
      typeof data.candidates_added === "number" && Number.isFinite(data.candidates_added)
        ? data.candidates_added
        : 0,
    status:
      data.status && typeof data.status === "object"
        ? normalizeSoulStatus(data.status as Record<string, unknown>, ok)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function mineSoulConversations(): Promise<SoulMineResponse> {
  const res = await authedFetch("/v1/soul/grow/mine-conversations", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    scanned: typeof data.scanned === "number" && Number.isFinite(data.scanned) ? data.scanned : 0,
    candidates_added:
      typeof data.candidates_added === "number" && Number.isFinite(data.candidates_added)
        ? data.candidates_added
        : 0,
    status:
      data.status && typeof data.status === "object"
        ? normalizeSoulStatus(data.status as Record<string, unknown>, ok)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

function normalizeSoulImportDiffItem(raw: Record<string, unknown>): SoulImportDiffItem {
  const bucketRaw = String(raw.bucket ?? "added");
  const bucket: SoulImportDiffBucket =
    bucketRaw === "identical" || bucketRaw === "boundary_enrichment" || bucketRaw === "conflict"
      ? bucketRaw
      : "added";
  return {
    item_id: String(raw.item_id ?? ""),
    bucket,
    topic_title: String(raw.topic_title ?? ""),
    incoming_conclusion: String(raw.incoming_conclusion ?? ""),
    incoming_boundaries: Array.isArray(raw.incoming_boundaries)
      ? raw.incoming_boundaries.filter((b): b is string => typeof b === "string" && b.trim().length > 0)
      : [],
    incoming_reasons: Array.isArray(raw.incoming_reasons)
      ? raw.incoming_reasons.filter((r): r is string => typeof r === "string" && r.trim().length > 0)
      : [],
    local_topic_id: typeof raw.local_topic_id === "string" ? raw.local_topic_id : null,
    local_topic_title: typeof raw.local_topic_title === "string" ? raw.local_topic_title : null,
    local_conclusion: typeof raw.local_conclusion === "string" ? raw.local_conclusion : null,
    local_boundaries: Array.isArray(raw.local_boundaries)
      ? raw.local_boundaries.filter((b): b is string => typeof b === "string" && b.trim().length > 0)
      : [],
  };
}

export async function previewSoulImport(req: SoulImportPreviewRequest): Promise<SoulImportPreviewResponse> {
  const res = await authedFetch("/v1/soul/import/preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  const items = (Array.isArray(data.items) ? data.items : [])
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map(normalizeSoulImportDiffItem);
  const rawCounts =
    data.counts && typeof data.counts === "object" && !Array.isArray(data.counts)
      ? (data.counts as Record<string, unknown>)
      : {};
  return {
    ok,
    preview_id: typeof data.preview_id === "string" ? data.preview_id : "",
    source_asset_id: typeof data.source_asset_id === "string" ? data.source_asset_id : "",
    source_terminal: typeof data.source_terminal === "string" ? data.source_terminal : "",
    source_version: typeof data.source_version === "string" ? data.source_version : "",
    counts: {
      added:
        typeof rawCounts.added === "number"
          ? rawCounts.added
          : items.filter((i) => i.bucket === "added").length,
      identical:
        typeof rawCounts.identical === "number"
          ? rawCounts.identical
          : items.filter((i) => i.bucket === "identical").length,
      boundary_enrichment:
        typeof rawCounts.boundary_enrichment === "number"
          ? rawCounts.boundary_enrichment
          : items.filter((i) => i.bucket === "boundary_enrichment").length,
      conflict:
        typeof rawCounts.conflict === "number"
          ? rawCounts.conflict
          : items.filter((i) => i.bucket === "conflict").length,
    },
    items,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function applySoulImport(req: SoulImportApplyRequest): Promise<SoulImportApplyResponse> {
  const res = await authedFetch("/v1/soul/import/apply", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    applied: typeof data.applied === "number" && Number.isFinite(data.applied) ? data.applied : 0,
    queued: typeof data.queued === "number" && Number.isFinite(data.queued) ? data.queued : 0,
    skipped: typeof data.skipped === "number" && Number.isFinite(data.skipped) ? data.skipped : 0,
    status:
      data.status && typeof data.status === "object"
        ? normalizeSoulStatus(data.status as Record<string, unknown>, ok)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function forkExportSoul(req: SoulForkExportRequest): Promise<SoulForkExportResponse> {
  const res = await authedFetch("/v1/soul/fork-export", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    bytes_b64: typeof data.bytes_b64 === "string" ? data.bytes_b64 : undefined,
    filename: typeof data.filename === "string" ? data.filename : "soul-fork.kdna",
    sha256: typeof data.sha256 === "string" ? data.sha256 : undefined,
    verified: Boolean(data.verified ?? data.readback_verified),
    readback_verified: Boolean(data.readback_verified ?? data.verified),
    receipt:
      data.receipt && typeof data.receipt === "object"
        ? normalizeSoulReceipt(data.receipt as Record<string, unknown>)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function readSoulRawBytes(): Promise<SoulRawReadResponse> {
  const res = await authedFetch("/v1/soul/raw-read");
  const contentType = res.headers?.get?.("content-type") || "";
  if (contentType.includes("application/octet-stream")) {
    if (!res.ok) {
      return { ok: false, filename: "soul.kdna", error: `HTTP ${res.status}` };
    }
    const buf = await res.arrayBuffer();
    return {
      ok: true,
      bytes: new Uint8Array(buf),
      filename: "soul.kdna",
    };
  }
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  const bytesB64 = typeof data.bytes_b64 === "string" ? data.bytes_b64 : undefined;
  let bytes: Uint8Array | undefined;
  if (ok && bytesB64) {
    try {
      bytes = decodeBase64ToBytes(bytesB64);
    } catch {
      bytes = undefined;
    }
  }
  return {
    ok: ok && Boolean(bytes),
    bytes,
    bytes_b64: bytesB64,
    filename: typeof data.filename === "string" && data.filename ? data.filename : "soul.kdna",
    sha256: typeof data.sha256 === "string" ? data.sha256 : undefined,
    asset_id: typeof data.asset_id === "string" ? data.asset_id : undefined,
    version: typeof data.version === "string" ? data.version : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok && Boolean(bytes)),
  };
}

/**
 * Invoke native OS user authentication (Touch ID / device passcode / Windows Hello / polkit)
 * via Tauri IPC. In browser or headless Linux builds without biometric auth, cleanly reports
 * `{ authenticated: false, method: "none", fallback_required: true }` so the UI can verify
 * using the explicit local passphrase fallback.
 */
export async function authenticateOsUser(reason: string): Promise<OsAuthResult> {
  const tauri = (globalThis as Record<string, unknown>).__TAURI__ as
    | { core?: { invoke?: (cmd: string, args?: Record<string, unknown>) => Promise<unknown> } }
    | undefined;
  if (!tauri?.core?.invoke) {
    return {
      authenticated: false,
      method: "none",
      fallback_required: true,
    };
  }
  try {
    const raw = (await tauri.core.invoke("authenticate_os_user", { reason })) as Record<string, unknown> | null;
    if (!raw || typeof raw !== "object") {
      return { authenticated: false, method: "none", fallback_required: true };
    }
    return {
      authenticated: Boolean(raw.authenticated),
      receipt: typeof raw.receipt === "string" ? raw.receipt : undefined,
      method: typeof raw.method === "string" ? raw.method : "none",
      fallback_required:
        typeof raw.fallback_required === "boolean" ? raw.fallback_required : !raw.authenticated,
      error: typeof raw.error === "string" ? raw.error : undefined,
    };
  } catch (err) {
    return {
      authenticated: false,
      method: "none",
      fallback_required: true,
      error: err instanceof Error ? err.message : String(err),
    };
  }
}

// ============================================================================
// 2. Unified Bi-Temporal Memory (/v1/memory/*) & Distill-to-Note
// ============================================================================

export type MemoryCategory = "identity" | "preference" | "project" | "fact";

export interface MemorySource {
  kind: "manual" | "chat" | "note" | string;
  conversation_id?: string | null;
  turn_id?: string | null;
  note_id?: string | null;
}

export interface UnifiedMemoryItem {
  id: string;
  category: MemoryCategory;
  content: string;
  created_at: string;
  valid_at?: string | null;
  invalid_at?: string | null;
  superseded_by?: string | null;
  last_used_at?: string | null;
  use_count?: number;
  pinned: boolean;
  user_verified: boolean;
  source?: MemorySource | null;
}

export interface MemoryListResponse {
  ok: boolean;
  auto_learning: boolean;
  items: UnifiedMemoryItem[];
  total: number;
  active_count: number;
  superseded_count: number;
  code?: string;
  error?: string;
}

export interface MemoryItemResponse {
  ok: boolean;
  item?: UnifiedMemoryItem;
  deleted_id?: string;
  auto_learning?: boolean;
  code?: string;
  error?: string;
}

export interface DistillToNoteResponse {
  ok: boolean;
  note?: NoteItem;
  soul_candidates_added?: number;
  code?: string;
  error?: string;
}

const VALID_MEMORY_CATEGORIES = new Set<MemoryCategory>(["identity", "preference", "project", "fact"]);

function normalizeMemoryCategory(raw: unknown): MemoryCategory {
  const s = String(raw ?? "").trim().toLowerCase();
  return VALID_MEMORY_CATEGORIES.has(s as MemoryCategory) ? (s as MemoryCategory) : "fact";
}

function normalizeMemoryItem(raw: Record<string, unknown>): UnifiedMemoryItem {
  const srcRaw = raw.source && typeof raw.source === "object" ? (raw.source as Record<string, unknown>) : null;
  return {
    id: String(raw.id ?? ""),
    category: normalizeMemoryCategory(raw.category),
    content: String(raw.content ?? ""),
    created_at: String(raw.created_at ?? ""),
    valid_at: typeof raw.valid_at === "string" ? raw.valid_at : null,
    invalid_at: typeof raw.invalid_at === "string" ? raw.invalid_at : null,
    superseded_by: typeof raw.superseded_by === "string" ? raw.superseded_by : null,
    last_used_at: typeof raw.last_used_at === "string" ? raw.last_used_at : null,
    use_count: typeof raw.use_count === "number" ? raw.use_count : 0,
    pinned: Boolean(raw.pinned),
    user_verified: Boolean(raw.user_verified),
    source: srcRaw
      ? {
          kind: String(srcRaw.kind ?? "manual"),
          conversation_id: typeof srcRaw.conversation_id === "string" ? srcRaw.conversation_id : null,
          turn_id: typeof srcRaw.turn_id === "string" ? srcRaw.turn_id : null,
          note_id: typeof srcRaw.note_id === "string" ? srcRaw.note_id : null,
        }
      : null,
  };
}

export async function listUnifiedMemories(opts?: {
  category?: MemoryCategory | "";
  q?: string;
  include_superseded?: boolean;
}): Promise<MemoryListResponse> {
  const params = new URLSearchParams();
  if (opts?.category) params.set("category", opts.category);
  if (opts?.q && opts.q.trim()) params.set("q", opts.q.trim());
  if (opts?.include_superseded) params.set("include_superseded", "true");
  const qs = params.toString();
  const res = await authedFetch(`/v1/memory/items${qs ? `?${qs}` : ""}`);
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  const items = (Array.isArray(data.items) ? data.items : [])
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map(normalizeMemoryItem)
    .filter((item) => item.id.length > 0);
  const activeCount = items.filter((item) => !item.invalid_at && !item.superseded_by).length;
  const supersededCount = items.length - activeCount;
  return {
    ok,
    auto_learning: data.auto_learning !== false,
    items,
    total: typeof data.total === "number" ? data.total : items.length,
    active_count: typeof data.active_count === "number" ? data.active_count : activeCount,
    superseded_count: typeof data.superseded_count === "number" ? data.superseded_count : supersededCount,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function createUnifiedMemory(req: {
  category: MemoryCategory;
  content: string;
  pinned?: boolean;
}): Promise<MemoryItemResponse> {
  const res = await authedFetch("/v1/memory/items", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    item:
      data.item && typeof data.item === "object"
        ? normalizeMemoryItem(data.item as Record<string, unknown>)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function updateUnifiedMemory(
  id: string,
  patch: { content?: string; category?: MemoryCategory; pinned?: boolean },
): Promise<MemoryItemResponse> {
  const res = await authedFetch(`/v1/memory/items/${encodeURIComponent(id)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    item:
      data.item && typeof data.item === "object"
        ? normalizeMemoryItem(data.item as Record<string, unknown>)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function deleteUnifiedMemory(id: string): Promise<MemoryItemResponse> {
  const res = await authedFetch(`/v1/memory/items/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    deleted_id: typeof data.deleted_id === "string" ? data.deleted_id : id,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function updateMemorySettings(patch: { auto_learning: boolean }): Promise<MemoryItemResponse> {
  const res = await authedFetch("/v1/memory/settings", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    auto_learning: typeof data.auto_learning === "boolean" ? data.auto_learning : patch.auto_learning,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function distillConversationToNote(
  conversationId: string,
  opts?: { domain_id?: string | null },
): Promise<DistillToNoteResponse> {
  const res = await authedFetch(`/v1/conversations/${encodeURIComponent(conversationId)}/distill-to-note`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(opts?.domain_id ? { domain_id: opts.domain_id } : {}),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    note:
      data.note && typeof data.note === "object"
        ? normalizeNoteItem(data.note as Record<string, unknown>)
        : undefined,
    soul_candidates_added:
      typeof data.soul_candidates_added === "number" ? data.soul_candidates_added : 0,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

// ============================================================================
// 3. Fragmented Notes & AI Organize (/v1/notes/*)
// ============================================================================

export interface NoteItem {
  id: string;
  text: string;
  original_text: string;
  domain_id: string | null;
  kind?: string | null;
  origin?: string | null;
  created_at: string;
  updated_at: string;
  withdrawn_at?: string | null;
}

export interface NoteDomain {
  id: string;
  name: string;
  aligned_asset_id?: string | null;
  created_at?: string | null;
  note_count?: number;
}

export interface NotesListResponse {
  ok: boolean;
  notes: NoteItem[];
  domains: NoteDomain[];
  code?: string;
  error?: string;
}

export interface NoteMutationResponse {
  ok: boolean;
  note?: NoteItem;
  deleted_id?: string;
  soul_candidates_added?: number;
  code?: string;
  error?: string;
}

export interface NoteDomainMutationResponse {
  ok: boolean;
  domain?: NoteDomain;
  domains?: NoteDomain[];
  deleted_id?: string;
  code?: string;
  error?: string;
}

export interface OrganizeExistingAssignment {
  domain_id: string;
  domain_name: string;
  aligned_asset_id?: string | null;
  note_ids: string[];
  rationale?: string | null;
}

export interface OrganizeNewDomainProposal {
  temp_id: string;
  name: string;
  rationale?: string | null;
  aligned_asset_id?: string | null;
  aligned_asset_title?: string | null;
  note_ids: string[];
}

export interface OrganizeKeepUnfiledItem {
  note_id: string;
  reason?: string | null;
}

export interface NotesOrganizePreviewResponse {
  ok: boolean;
  preview_id?: string;
  total_considered: number;
  existing_assignments: OrganizeExistingAssignment[];
  new_domains: OrganizeNewDomainProposal[];
  keep_unfiled: OrganizeKeepUnfiledItem[];
  used_llm?: boolean;
  fallback_reason?: string | null;
  code?: string;
  error?: string;
}

export interface NotesOrganizeApplyRequest {
  existing_assignments: Array<{ domain_id: string; note_ids: string[] }>;
  new_domains: Array<{
    temp_id?: string;
    name: string;
    aligned_asset_id?: string | null;
    note_ids: string[];
  }>;
}

export interface NotesOrganizeUndoReceipt {
  receipt_id: string;
  id: string;
  applied_at?: string;
  created_domain_ids?: string[];
  moved_note_count: number;
  created_domain_count: number;
}

export interface NotesOrganizeApplyResponse {
  ok: boolean;
  receipt?: NotesOrganizeUndoReceipt;
  notes?: NoteItem[];
  domains?: NoteDomain[];
  code?: string;
  error?: string;
}

export interface NotesOrganizeUndoResponse {
  ok: boolean;
  receipt_id?: string;
  restored_note_count?: number;
  removed_domain_ids?: string[];
  notes?: NoteItem[];
  domains?: NoteDomain[];
  code?: string;
  error?: string;
}

function normalizeNoteItem(raw: Record<string, unknown>): NoteItem {
  const text = String(raw.text ?? "");
  const originalText =
    typeof raw.original_text === "string"
      ? raw.original_text
      : typeof raw.originalText === "string"
        ? raw.originalText
        : text;
  const domainRaw = raw.domain_id ?? raw.domainId;
  return {
    id: String(raw.id ?? ""),
    text,
    original_text: originalText,
    domain_id: typeof domainRaw === "string" && domainRaw.trim() ? domainRaw : null,
    kind: typeof raw.kind === "string" ? raw.kind : null,
    origin: typeof raw.origin === "string" ? raw.origin : null,
    created_at: String(raw.created_at ?? raw.createdAt ?? ""),
    updated_at: String(raw.updated_at ?? raw.updatedAt ?? raw.created_at ?? ""),
    withdrawn_at: typeof raw.withdrawn_at === "string" ? raw.withdrawn_at : null,
  };
}

function normalizeNoteDomain(raw: Record<string, unknown>): NoteDomain {
  return {
    id: String(raw.id ?? ""),
    name: String(raw.name ?? ""),
    aligned_asset_id: typeof raw.aligned_asset_id === "string" ? raw.aligned_asset_id : null,
    created_at: typeof raw.created_at === "string" ? raw.created_at : null,
    note_count: typeof raw.note_count === "number" ? raw.note_count : undefined,
  };
}

function normalizeUndoReceipt(raw: Record<string, unknown>): NotesOrganizeUndoReceipt {
  const rid = String(raw.receipt_id ?? raw.id ?? "");
  return {
    receipt_id: rid,
    id: rid,
    applied_at: typeof raw.applied_at === "string" ? raw.applied_at : undefined,
    created_domain_ids: Array.isArray(raw.created_domain_ids)
      ? raw.created_domain_ids.map((x) => String(x))
      : [],
    moved_note_count: typeof raw.moved_note_count === "number" ? raw.moved_note_count : 0,
    created_domain_count: typeof raw.created_domain_count === "number" ? raw.created_domain_count : 0,
  };
}

export async function listNotes(opts?: {
  domain_id?: string;
  q?: string;
  unfiled_only?: boolean;
}): Promise<NotesListResponse> {
  const params = new URLSearchParams();
  if (opts?.domain_id) params.set("domain_id", opts.domain_id);
  if (opts?.q && opts.q.trim()) params.set("q", opts.q.trim());
  if (opts?.unfiled_only) params.set("unfiled_only", "true");
  const qs = params.toString();
  const res = await authedFetch(`/v1/notes${qs ? `?${qs}` : ""}`);
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  const notes = (Array.isArray(data.notes) ? data.notes : [])
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map(normalizeNoteItem)
    .filter((item) => item.id.length > 0 && !item.withdrawn_at);
  const domains = (Array.isArray(data.domains) ? data.domains : [])
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map(normalizeNoteDomain)
    .filter((item) => item.id.length > 0);
  return {
    ok,
    notes,
    domains,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function createNote(req: {
  text: string;
  domain_id?: string | null;
  kind?: string;
  origin?: string;
}): Promise<NoteMutationResponse> {
  const res = await authedFetch("/v1/notes", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    note:
      data.note && typeof data.note === "object"
        ? normalizeNoteItem(data.note as Record<string, unknown>)
        : undefined,
    soul_candidates_added:
      typeof data.soul_candidates_added === "number" ? data.soul_candidates_added : 0,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function updateNote(
  id: string,
  patch: { text?: string; domain_id?: string | null; kind?: string },
): Promise<NoteMutationResponse> {
  const res = await authedFetch(`/v1/notes/${encodeURIComponent(id)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    note:
      data.note && typeof data.note === "object"
        ? normalizeNoteItem(data.note as Record<string, unknown>)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function deleteNote(id: string): Promise<NoteMutationResponse> {
  const res = await authedFetch(`/v1/notes/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    deleted_id: typeof data.deleted_id === "string" ? data.deleted_id : id,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function listNoteDomains(): Promise<NoteDomainMutationResponse> {
  const res = await authedFetch("/v1/notes/domains");
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  const domains = (Array.isArray(data.domains) ? data.domains : [])
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map(normalizeNoteDomain);
  return {
    ok,
    domains,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function createNoteDomain(req: {
  name: string;
  aligned_asset_id?: string | null;
}): Promise<NoteDomainMutationResponse> {
  const res = await authedFetch("/v1/notes/domains", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    domain:
      data.domain && typeof data.domain === "object"
        ? normalizeNoteDomain(data.domain as Record<string, unknown>)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function updateNoteDomain(
  id: string,
  patch: { name?: string; aligned_asset_id?: string | null },
): Promise<NoteDomainMutationResponse> {
  const res = await authedFetch(`/v1/notes/domains/${encodeURIComponent(id)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    domain:
      data.domain && typeof data.domain === "object"
        ? normalizeNoteDomain(data.domain as Record<string, unknown>)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function deleteNoteDomain(id: string): Promise<NoteDomainMutationResponse> {
  const res = await authedFetch(`/v1/notes/domains/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    deleted_id: typeof data.deleted_id === "string" ? data.deleted_id : id,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function previewNotesOrganize(opts?: {
  note_ids?: string[];
}): Promise<NotesOrganizePreviewResponse> {
  const res = await authedFetch("/v1/notes/organize/preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(opts?.note_ids ? { note_ids: opts.note_ids } : {}),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  const existingAssignments: OrganizeExistingAssignment[] = (
    Array.isArray(data.existing_assignments) ? data.existing_assignments : []
  )
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map((item) => ({
      domain_id: String(item.domain_id ?? ""),
      domain_name: String(item.domain_name ?? ""),
      aligned_asset_id: typeof item.aligned_asset_id === "string" ? item.aligned_asset_id : null,
      note_ids: Array.isArray(item.note_ids) ? item.note_ids.map((id) => String(id)) : [],
      rationale: typeof item.rationale === "string" ? item.rationale : null,
    }))
    .filter((item) => item.domain_id.length > 0 && item.note_ids.length > 0);

  const newDomains: OrganizeNewDomainProposal[] = (
    Array.isArray(data.new_domains) ? data.new_domains : []
  )
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map((item, idx) => ({
      temp_id: String(item.temp_id ?? `new-domain-${idx + 1}`),
      name: String(item.name ?? ""),
      rationale: typeof item.rationale === "string" ? item.rationale : null,
      aligned_asset_id: typeof item.aligned_asset_id === "string" ? item.aligned_asset_id : null,
      aligned_asset_title:
        typeof item.aligned_asset_title === "string" ? item.aligned_asset_title : null,
      note_ids: Array.isArray(item.note_ids) ? item.note_ids.map((id) => String(id)) : [],
    }))
    .filter((item) => item.name.length > 0 && item.note_ids.length > 0);

  const keepUnfiled: OrganizeKeepUnfiledItem[] = (
    Array.isArray(data.keep_unfiled) ? data.keep_unfiled : []
  )
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map((item) => ({
      note_id: String(item.note_id ?? ""),
      reason: typeof item.reason === "string" ? item.reason : null,
    }))
    .filter((item) => item.note_id.length > 0);

  return {
    ok,
    preview_id: typeof data.preview_id === "string" ? data.preview_id : undefined,
    total_considered: typeof data.total_considered === "number" ? data.total_considered : 0,
    existing_assignments: existingAssignments,
    new_domains: newDomains,
    keep_unfiled: keepUnfiled,
    used_llm: typeof data.used_llm === "boolean" ? data.used_llm : undefined,
    fallback_reason: typeof data.fallback_reason === "string" ? data.fallback_reason : null,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function applyNotesOrganize(
  req: NotesOrganizeApplyRequest,
): Promise<NotesOrganizeApplyResponse> {
  const res = await authedFetch("/v1/notes/organize/apply", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    receipt:
      data.receipt && typeof data.receipt === "object"
        ? normalizeUndoReceipt(data.receipt as Record<string, unknown>)
        : undefined,
    notes: Array.isArray(data.notes)
      ? data.notes
          .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
          .map(normalizeNoteItem)
          .filter((item) => !item.withdrawn_at)
      : undefined,
    domains: Array.isArray(data.domains)
      ? data.domains
          .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
          .map(normalizeNoteDomain)
      : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}

export async function undoNotesOrganize(receiptId: string): Promise<NotesOrganizeUndoResponse> {
  const res = await authedFetch("/v1/notes/organize/undo", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ receipt_id: receiptId }),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    receipt_id: typeof data.receipt_id === "string" ? data.receipt_id : receiptId,
    restored_note_count:
      typeof data.restored_note_count === "number" ? data.restored_note_count : undefined,
    removed_domain_ids: Array.isArray(data.removed_domain_ids)
      ? data.removed_domain_ids.map((id) => String(id))
      : undefined,
    notes: Array.isArray(data.notes)
      ? data.notes
          .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
          .map(normalizeNoteItem)
          .filter((item) => !item.withdrawn_at)
      : undefined,
    domains: Array.isArray(data.domains)
      ? data.domains
          .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
          .map(normalizeNoteDomain)
      : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error: errFrom(res, data, ok),
  };
}
