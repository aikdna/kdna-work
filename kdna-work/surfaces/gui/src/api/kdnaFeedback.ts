import type { KdnaDomain, KdnaDomainSource } from "../components/KdnaNavigationModel";

declare const __COWORKER_DEV_TOKEN__: string;

const httpBase = (): string =>
  (globalThis as unknown as { __COWORKER_HTTP__?: string }).__COWORKER_HTTP__ ||
  (import.meta as unknown as { env?: { VITE_COWORKER_HTTP?: string } }).env?.VITE_COWORKER_HTTP ||
  "http://127.0.0.1:8765";

const apiToken = (): string =>
  (globalThis as unknown as { __COWORKER_API_TOKEN__?: string }).__COWORKER_API_TOKEN__ ||
  (import.meta as unknown as { env?: { VITE_COWORKER_API_TOKEN?: string } }).env?.VITE_COWORKER_API_TOKEN ||
  (typeof __COWORKER_DEV_TOKEN__ === "string" ? __COWORKER_DEV_TOKEN__ : "");

const authFetch = (input: string, init: RequestInit = {}): Promise<Response> => {
  const headers = new Headers(init.headers);
  const token = apiToken();
  if (token) headers.set("X-Kdna-Work-Token", token);
  return globalThis.fetch(input, { ...init, headers });
};

export interface FeedbackProvenance {
  task_id: string;
  turn_id: string;
  recorded_at: string;
  feedback_text: string;
}

export interface FeedbackDiffField {
  field: string;
  label: string;
  before: string | null;
  after: string | null;
  changed: boolean;
}

export interface FeedbackConflictAlert {
  kind: "potential_conflict" | "exception_detected" | "protected_asset" | string;
  severity: "warning" | "info" | string;
  message: string;
}

export interface FeedbackProposalDraft {
  title: string;
  summary: string;
  version: string;
  judgment_id: string;
  question: string;
  judgment: string;
  why: string;
  conditions: string;
  form: "conclusion" | "rule";
  answer_kind: string;
  exception_hint?: string | null;
}

export interface FeedbackProposalTarget {
  asset_id: string;
  base_version: string | null;
  target_version: string;
  judgment_id: string;
  asset_title: string;
  protected: boolean;
}

export interface FeedbackProposal {
  proposal_id: string;
  status: "draft_proposal" | "confirmed" | "discarded";
  mode: "revise_existing" | "create_new";
  k14_requires_user_confirmation: boolean;
  persisted_to_kdna: boolean;
  language: string;
  created_at: string;
  provenance: FeedbackProvenance;
  target: FeedbackProposalTarget;
  before: Record<string, string | null> | null;
  draft: FeedbackProposalDraft;
  diff: FeedbackDiffField[];
  conflicts: FeedbackConflictAlert[];
}

export interface ProposeFeedbackRequest {
  task_id: string;
  turn_id: string;
  feedback_text: string;
  asset_id?: string;
  asset_version?: string;
  judgment_id?: string;
  language?: string;
  title?: string;
  question?: string;
  why?: string;
  conditions?: string;
  form?: "conclusion" | "rule";
  answer_kind?: string;
}

export interface ProposeFeedbackResult {
  ok: boolean;
  proposal?: FeedbackProposal;
  code?: string;
  error?: string;
}

export interface ConfirmProposalRequest {
  confirmed_by_user: true;
  edited_fields?: Partial<FeedbackProposalDraft> & { asset_id?: string; note?: string };
  language?: string;
  note?: string;
}

export interface ConfirmProposalResult {
  ok: boolean;
  status?: "confirmed";
  proposal_id?: string;
  mode?: "revise_existing" | "create_new";
  asset_id?: string;
  base_version?: string | null;
  version?: string;
  entry?: Record<string, unknown>;
  provenance?: FeedbackProvenance;
  proposal?: FeedbackProposal;
  code?: string;
  error?: string;
}

export interface AssetTaskRerunPayload {
  text: string;
  selection: {
    asset_id: string;
    asset_version: string;
    judgment_ids: string[];
  };
  baseline_task_id: string;
  baseline_version: string;
}

export interface AssetTaskAttribution {
  task_id: string;
  text: string;
  state: string;
  source: string;
  asset_id: string;
  asset_version: string;
  asset_title: string;
  asset_sha256: string;
  judgment_ids: string[];
  body_judgment_ids: string[];
  attribution_kind: "exact_read_effective" | "authorized_only";
  effective: boolean;
  attempt_count: number;
  effective_attempt_count: number;
  created_at: string;
  started_at: string;
  finished_at: string;
  last_used_at: string;
  snapshot_id: string;
  receipt_id: string;
  content_sha256: string;
  prepared_block_sha256: string;
  block_format: string;
  block_bytes: number;
  result_preview: string;
  rerun_payload: AssetTaskRerunPayload;
}

export interface AssetTaskAttributionResult {
  ok: boolean;
  asset_id: string;
  asset_version: string | null;
  summary: {
    total_tasks: number;
    effective_count: number;
    authorized_only_count: number;
    versions: string[];
  };
  effective_tasks: AssetTaskAttribution[];
  authorized_only_tasks: AssetTaskAttribution[];
  tasks: AssetTaskAttribution[];
  code?: string;
  error?: string;
}

export type PersistedKdnaDomain = KdnaDomain & {
  assetIds?: string[];
  created_at?: string;
  updated_at?: string;
};

export interface PersistedDomainPayload {
  id?: string;
  name: string;
  focus: string;
  sources: KdnaDomainSource[];
  documentIds: string[];
  assetIds?: string[];
  example?: boolean;
}

export interface PersistedDomainsResult {
  ok: boolean;
  domains?: PersistedKdnaDomain[];
  domain?: PersistedKdnaDomain;
  deleted_id?: string;
  code?: string;
  error?: string;
}

export async function proposeJudgmentFromFeedback(
  request: ProposeFeedbackRequest,
): Promise<ProposeFeedbackResult> {
  const response = await authFetch(`${httpBase()}/v1/kdna/feedback/propose`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
  });
  return response.json();
}

export async function listFeedbackProposals(filter?: {
  status?: string;
  task_id?: string;
}): Promise<{ ok: boolean; proposals?: FeedbackProposal[]; error?: string }> {
  const params = new URLSearchParams();
  if (filter?.status) params.set("status", filter.status);
  if (filter?.task_id) params.set("task_id", filter.task_id);
  const query = params.toString();
  const response = await authFetch(
    `${httpBase()}/v1/kdna/feedback/proposals${query ? `?${query}` : ""}`,
  );
  return response.json();
}

export async function confirmJudgmentProposal(
  proposalId: string,
  request: ConfirmProposalRequest,
): Promise<ConfirmProposalResult> {
  const response = await authFetch(
    `${httpBase()}/v1/kdna/feedback/proposals/${encodeURIComponent(proposalId)}/confirm`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    },
  );
  return response.json();
}

export async function discardJudgmentProposal(
  proposalId: string,
): Promise<{ ok: boolean; proposal?: FeedbackProposal; code?: string; error?: string }> {
  const response = await authFetch(
    `${httpBase()}/v1/kdna/feedback/proposals/${encodeURIComponent(proposalId)}/discard`,
    { method: "POST" },
  );
  return response.json();
}

export async function listTasksUsingAsset(
  assetId: string,
  assetVersion?: string,
): Promise<AssetTaskAttributionResult> {
  const params = new URLSearchParams({ asset_id: assetId });
  if (assetVersion) params.set("asset_version", assetVersion);
  const response = await authFetch(
    `${httpBase()}/v1/kdna/attribution/asset-tasks?${params.toString()}`,
  );
  return response.json();
}

export async function listPersistedDomains(): Promise<PersistedDomainsResult> {
  const response = await authFetch(`${httpBase()}/v1/kdna/domains`);
  return response.json();
}

export async function createPersistedDomain(
  domain: PersistedDomainPayload,
): Promise<PersistedDomainsResult> {
  const response = await authFetch(`${httpBase()}/v1/kdna/domains`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(domain),
  });
  return response.json();
}

export async function updatePersistedDomain(
  domainId: string,
  domain: Partial<PersistedDomainPayload>,
): Promise<PersistedDomainsResult> {
  const response = await authFetch(
    `${httpBase()}/v1/kdna/domains/${encodeURIComponent(domainId)}`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(domain),
    },
  );
  return response.json();
}

export async function deletePersistedDomain(
  domainId: string,
): Promise<PersistedDomainsResult> {
  const response = await authFetch(
    `${httpBase()}/v1/kdna/domains/${encodeURIComponent(domainId)}`,
    { method: "DELETE" },
  );
  return response.json();
}

export async function bindDomainAssets(
  domainId: string,
  assetIds: string[],
  replace = false,
): Promise<PersistedDomainsResult> {
  const response = await authFetch(
    `${httpBase()}/v1/kdna/domains/${encodeURIComponent(domainId)}/assets`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ asset_ids: assetIds, replace }),
    },
  );
  return response.json();
}
