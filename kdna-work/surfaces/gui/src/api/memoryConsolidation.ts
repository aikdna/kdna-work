// Sleep-Time memory consolidation proposal API client (Pillar E1).
// Strictly K14-compliant: every accept call explicitly sends `confirmed_by_user: true`.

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

export type ConsolidationProposalKind =
  | "new_habit"
  | "conflict"
  | "dedup_merge"
  | "exception_candidate";

export type ConsolidationProposalStatus = "pending" | "accepted" | "dismissed" | string;

export type ConsolidationTarget = "personal_asset" | "user_profile" | "agent_notes";

export interface MemoryConsolidationProposal {
  proposal_id: string;
  kind: ConsolidationProposalKind;
  status: ConsolidationProposalStatus;
  statement: string;
  existing_statement?: string | null;
  duplicate_statements?: string[];
  not_when_candidates?: string[];
  source_excerpt?: string | null;
  source_session_id?: string | null;
  target?: ConsolidationTarget;
  reason?: string;
  created_at?: string | number;
  fingerprint?: string;
}

export interface ConsolidationProposalListResponse {
  ok: boolean;
  proposals: MemoryConsolidationProposal[];
  pending_count?: number;
  scanned_sessions?: number;
  code?: string;
  error?: string;
}

export interface AcceptConsolidationProposalRequest {
  confirmed_by_user: true;
  statement?: string;
  not_when?: string | string[];
  target?: ConsolidationTarget;
}

export interface AcceptConsolidationProposalResponse {
  ok: boolean;
  proposal_id?: string;
  status?: string;
  target?: ConsolidationTarget;
  version?: string;
  proposal?: MemoryConsolidationProposal;
  code?: string;
  error?: string;
}

export interface DismissConsolidationProposalResponse {
  ok: boolean;
  proposal_id?: string;
  status?: string;
  proposal?: MemoryConsolidationProposal;
  code?: string;
  error?: string;
}

const VALID_KINDS = new Set<ConsolidationProposalKind>([
  "new_habit",
  "conflict",
  "dedup_merge",
  "exception_candidate",
]);

function normalizeKind(raw: unknown): ConsolidationProposalKind {
  const s = String(raw || "").trim().toLowerCase();
  if (VALID_KINDS.has(s as ConsolidationProposalKind)) {
    return s as ConsolidationProposalKind;
  }
  if (s.includes("conflict")) return "conflict";
  if (s.includes("dedup") || s.includes("merge")) return "dedup_merge";
  if (s.includes("exception")) return "exception_candidate";
  return "new_habit";
}

function normalizeStringList(raw: unknown): string[] {
  if (Array.isArray(raw)) {
    return raw.map((item) => String(item ?? "").trim()).filter((item) => item.length > 0);
  }
  if (typeof raw === "string" && raw.trim()) {
    return [raw.trim()];
  }
  return [];
}

export function normalizeConsolidationProposal(
  raw: Record<string, unknown>,
): MemoryConsolidationProposal {
  const proposalId = String(raw.proposal_id ?? raw.id ?? "").trim();
  const targetRaw = String(raw.target ?? "").trim();
  const target: ConsolidationTarget | undefined =
    targetRaw === "personal_asset" || targetRaw === "user_profile" || targetRaw === "agent_notes"
      ? targetRaw
      : undefined;
  const notWhen = normalizeStringList(
    raw.not_when_candidates ?? raw.does_not_apply_when ?? raw.not_when,
  );
  const duplicates = normalizeStringList(raw.duplicate_statements ?? raw.duplicates);
  const existing =
    typeof raw.existing_statement === "string"
      ? raw.existing_statement
      : typeof raw.current_statement === "string"
        ? raw.current_statement
        : typeof raw.previous_statement === "string"
          ? raw.previous_statement
          : null;
  const sourceExcerpt =
    typeof raw.source_excerpt === "string"
      ? raw.source_excerpt
      : typeof raw.excerpt === "string"
        ? raw.excerpt
        : null;

  return {
    proposal_id: proposalId,
    kind: normalizeKind(raw.kind ?? raw.proposal_kind),
    status: String(raw.status ?? "pending"),
    statement: String(raw.statement ?? raw.proposed_statement ?? raw.text ?? ""),
    existing_statement: existing,
    duplicate_statements: duplicates.length ? duplicates : undefined,
    not_when_candidates: notWhen.length ? notWhen : undefined,
    source_excerpt: sourceExcerpt,
    source_session_id:
      typeof raw.source_session_id === "string" ? raw.source_session_id : null,
    target,
    reason: typeof raw.reason === "string" ? raw.reason : undefined,
    created_at:
      typeof raw.created_at === "string" || typeof raw.created_at === "number"
        ? raw.created_at
        : undefined,
    fingerprint: typeof raw.fingerprint === "string" ? raw.fingerprint : undefined,
  };
}

export async function listConsolidationProposals(opts?: {
  refresh?: boolean;
  status?: string;
}): Promise<ConsolidationProposalListResponse> {
  const params = new URLSearchParams();
  if (opts?.refresh) params.set("refresh", "1");
  if (opts?.status) params.set("status", opts.status);
  const query = params.toString();
  const res = await authedFetch(
    `${httpBase()}/v1/memory/consolidation/proposals${query ? `?${query}` : ""}`,
  );
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const rawList = Array.isArray(data.proposals) ? data.proposals : [];
  const proposals = rawList
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map(normalizeConsolidationProposal)
    .filter((item) => item.proposal_id.length > 0);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    proposals,
    pending_count:
      typeof data.pending_count === "number"
        ? data.pending_count
        : proposals.filter((p) => p.status === "pending").length,
    scanned_sessions:
      typeof data.scanned_sessions === "number" ? data.scanned_sessions : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error:
      typeof data.error === "string"
        ? data.error
        : !ok
          ? `HTTP ${res.status}`
          : undefined,
  };
}

export async function acceptConsolidationProposal(
  proposalId: string,
  request: AcceptConsolidationProposalRequest = { confirmed_by_user: true },
): Promise<AcceptConsolidationProposalResponse> {
  const payload: Record<string, unknown> = {
    confirmed_by_user: true,
  };
  if (typeof request.statement === "string" && request.statement.trim()) {
    payload.statement = request.statement.trim();
  }
  if (request.not_when !== undefined) {
    if (Array.isArray(request.not_when)) {
      payload.not_when = request.not_when.map((s) => s.trim()).filter(Boolean);
    } else if (typeof request.not_when === "string") {
      const trimmed = request.not_when.trim();
      payload.not_when = trimmed ? [trimmed] : [];
    }
  }
  if (request.target) {
    payload.target = request.target;
  }

  const res = await authedFetch(
    `${httpBase()}/v1/memory/consolidation/proposals/${encodeURIComponent(proposalId)}/accept`,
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
    proposal_id: typeof data.proposal_id === "string" ? data.proposal_id : proposalId,
    status: typeof data.status === "string" ? data.status : ok ? "accepted" : undefined,
    target:
      data.target === "personal_asset" ||
      data.target === "user_profile" ||
      data.target === "agent_notes"
        ? data.target
        : undefined,
    version: typeof data.version === "string" ? data.version : undefined,
    proposal:
      data.proposal && typeof data.proposal === "object"
        ? normalizeConsolidationProposal(data.proposal as Record<string, unknown>)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error:
      typeof data.error === "string"
        ? data.error
        : !ok
          ? `HTTP ${res.status}`
          : undefined,
  };
}

export async function dismissConsolidationProposal(
  proposalId: string,
  reason?: string,
): Promise<DismissConsolidationProposalResponse> {
  const payload = reason && reason.trim() ? { reason: reason.trim() } : {};
  const res = await authedFetch(
    `${httpBase()}/v1/memory/consolidation/proposals/${encodeURIComponent(proposalId)}/dismiss`,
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
    proposal_id: typeof data.proposal_id === "string" ? data.proposal_id : proposalId,
    status: typeof data.status === "string" ? data.status : ok ? "dismissed" : undefined,
    proposal:
      data.proposal && typeof data.proposal === "object"
        ? normalizeConsolidationProposal(data.proposal as Record<string, unknown>)
        : undefined,
    code: typeof data.code === "string" ? data.code : undefined,
    error:
      typeof data.error === "string"
        ? data.error
        : !ok
          ? `HTTP ${res.status}`
          : undefined,
  };
}
