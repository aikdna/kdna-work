// Dual-model routing settings, per-session cost limits, and capability discovery API client (Pillar E2).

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

function finiteOrNull(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

function nonNegNumber(value: unknown, fallback = 0): number {
  const n = Number(value);
  return Number.isFinite(n) && n >= 0 ? n : fallback;
}

// ---- Dual-model routing settings (/v1/settings/routing) ----

export interface DualModelRoutingSettings {
  ok?: boolean;
  enabled: boolean;
  lead_model: string;
  worker_model: string;
  available_models?: string[];
  model_labels?: Record<string, string>;
  default_model?: string;
  capability_gateway?: boolean;
  code?: string;
  error?: string;
}

export interface DualModelRoutingPatch {
  enabled?: boolean;
  lead_model?: string;
  worker_model?: string;
  capability_gateway?: boolean;
}

export interface TurnRoutingTelemetry {
  lead_calls: number;
  worker_calls: number;
  actual_cost_usd?: number | null;
  lead_baseline_cost_usd?: number | null;
  estimated_savings_usd?: number | null;
  lead_model?: string;
  worker_model?: string;
}

function normalizeRoutingSettings(
  raw: Record<string, unknown>,
  httpOk: boolean,
  status: number,
): DualModelRoutingSettings {
  const nested =
    raw.routing && typeof raw.routing === "object"
      ? (raw.routing as Record<string, unknown>)
      : raw;
  const enabled = Boolean(
    nested.enabled ?? nested.dual_model_routing ?? raw.enabled ?? raw.dual_model_routing ?? false,
  );
  const leadModel = String(nested.lead_model ?? raw.lead_model ?? "");
  const workerModel = String(nested.worker_model ?? raw.worker_model ?? "");
  const availableRaw = raw.available_models ?? raw.models ?? nested.available_models;
  const availableModels = Array.isArray(availableRaw)
    ? availableRaw.map((m) => String(m ?? "").trim()).filter(Boolean)
    : undefined;
  const labelsRaw = raw.model_labels ?? nested.model_labels;
  const modelLabels =
    labelsRaw && typeof labelsRaw === "object" && !Array.isArray(labelsRaw)
      ? Object.fromEntries(
          Object.entries(labelsRaw as Record<string, unknown>).map(([k, v]) => [k, String(v ?? "")]),
        )
      : undefined;
  const ok = httpOk && raw.ok !== false;
  return {
    ok,
    enabled,
    lead_model: leadModel,
    worker_model: workerModel,
    available_models: availableModels,
    model_labels: modelLabels,
    default_model:
      typeof raw.default_model === "string"
        ? raw.default_model
        : typeof nested.default_model === "string"
          ? nested.default_model
          : undefined,
    capability_gateway:
      typeof raw.capability_gateway === "boolean"
        ? raw.capability_gateway
        : typeof nested.capability_gateway === "boolean"
          ? nested.capability_gateway
          : undefined,
    code: typeof raw.code === "string" ? raw.code : undefined,
    error: typeof raw.error === "string" ? raw.error : !ok ? `HTTP ${status}` : undefined,
  };
}

export async function getRoutingSettings(): Promise<DualModelRoutingSettings> {
  const res = await authedFetch(`${httpBase()}/v1/settings/routing`);
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  return normalizeRoutingSettings(data, res.ok, res.status);
}

export async function updateRoutingSettings(
  patch: DualModelRoutingPatch,
): Promise<DualModelRoutingSettings> {
  const body: Record<string, unknown> = {};
  if (patch.enabled !== undefined) body.enabled = Boolean(patch.enabled);
  if (patch.lead_model !== undefined) body.lead_model = patch.lead_model;
  if (patch.worker_model !== undefined) body.worker_model = patch.worker_model;
  if (patch.capability_gateway !== undefined) body.capability_gateway = Boolean(patch.capability_gateway);

  const res = await authedFetch(`${httpBase()}/v1/settings/routing`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  return normalizeRoutingSettings(data, res.ok, res.status);
}

// ---- Per-session limits (/v1/sessions/{id}/limits) ----

export interface SessionLimitsSnapshot {
  ok: boolean;
  session_id?: string;
  max_steps: number;
  max_cost_usd: number;
  session_cost_limit_usd: number;
  turn_token_limit: number;
  wall_seconds: number;
  format_error_limit: number;
  turn_cost_usd: number | null;
  session_cost_usd: number | null;
  cost_known: boolean;
  turn_total_tokens: number;
  session_tokens: number;
  code?: string;
  error?: string;
}

export interface SessionLimitsPatch {
  max_cost_usd?: number;
  session_cost_limit_usd?: number;
  max_steps?: number;
  turn_token_limit?: number;
  wall_seconds?: number;
  format_error_limit?: number;
}

function normalizeLimitsSnapshot(
  raw: Record<string, unknown>,
  httpOk: boolean,
  status: number,
  fallbackSessionId?: string,
): SessionLimitsSnapshot {
  const src =
    raw.limits && typeof raw.limits === "object"
      ? (raw.limits as Record<string, unknown>)
      : raw;
  const ok = httpOk && raw.ok !== false;
  const costKnown = Boolean(src.cost_known ?? raw.cost_known ?? false);
  return {
    ok,
    session_id:
      typeof raw.session_id === "string"
        ? raw.session_id
        : typeof src.session_id === "string"
          ? src.session_id
          : fallbackSessionId,
    max_steps: nonNegNumber(src.max_steps),
    max_cost_usd: nonNegNumber(src.max_cost_usd ?? src.turn_cost_limit_usd),
    session_cost_limit_usd: nonNegNumber(src.session_cost_limit_usd),
    turn_token_limit: nonNegNumber(src.turn_token_limit),
    wall_seconds: nonNegNumber(src.wall_seconds),
    format_error_limit: nonNegNumber(src.format_error_limit),
    turn_cost_usd: costKnown ? finiteOrNull(src.turn_cost_usd) : null,
    session_cost_usd: costKnown ? finiteOrNull(src.session_cost_usd) : null,
    cost_known: costKnown,
    turn_total_tokens: nonNegNumber(src.turn_total_tokens),
    session_tokens: nonNegNumber(src.session_tokens),
    code: typeof raw.code === "string" ? raw.code : undefined,
    error: typeof raw.error === "string" ? raw.error : !ok ? `HTTP ${status}` : undefined,
  };
}

export async function getSessionLimits(sessionId: string): Promise<SessionLimitsSnapshot> {
  const res = await authedFetch(
    `${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/limits`,
  );
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  return normalizeLimitsSnapshot(data, res.ok, res.status, sessionId);
}

export async function updateSessionLimits(
  sessionId: string,
  patch: SessionLimitsPatch,
): Promise<SessionLimitsSnapshot> {
  const payload: Record<string, number> = {};
  for (const [k, v] of Object.entries(patch)) {
    if (typeof v === "number" && Number.isFinite(v) && v >= 0) {
      payload[k] = v;
    }
  }
  const res = await authedFetch(
    `${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/limits`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
  );
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  return normalizeLimitsSnapshot(data, res.ok, res.status, sessionId);
}

// ---- Unified on-demand capability/judgment discovery (/v1/capabilities/{search,describe}) ----

export type CapabilityKind = "tool" | "mcp" | "skill" | "connector" | "kdna_judgment";

export interface CapabilityCard {
  id: string;
  kind: CapabilityKind | string;
  title: string;
  summary: string;
  source?: string;
  protected?: boolean;
}

export interface CapabilitySearchResponse {
  ok: boolean;
  query: string;
  items: CapabilityCard[];
  total?: number;
  code?: string;
  error?: string;
}

export type CapabilityDetail = CapabilityCard & {
  schema?: Record<string, unknown> | null;
  instructions?: string | string[] | null;
  actions?: unknown[];
  catalog?: unknown[] | Record<string, unknown> | null;
  metadata?: Record<string, unknown> | null;
  [key: string]: unknown;
};

export interface CapabilityDetailResponse {
  ok: boolean;
  capability?: CapabilityDetail;
  code?: string;
  error?: string;
}

export async function searchCapabilities(opts: {
  query: string;
  kinds?: CapabilityKind[];
  limit?: number;
}): Promise<CapabilitySearchResponse> {
  const params = new URLSearchParams();
  params.set("q", opts.query);
  if (opts.kinds && opts.kinds.length > 0) {
    params.set("kinds", opts.kinds.join(","));
  }
  if (typeof opts.limit === "number" && opts.limit > 0) {
    params.set("limit", String(opts.limit));
  }
  const res = await authedFetch(`${httpBase()}/v1/capabilities/search?${params.toString()}`);
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const rawList = Array.isArray(data.items)
    ? data.items
    : Array.isArray(data.results)
      ? data.results
      : Array.isArray(data.capabilities)
        ? data.capabilities
        : [];
  const items: CapabilityCard[] = rawList
    .filter((x): x is Record<string, unknown> => Boolean(x && typeof x === "object"))
    .map((x) => ({
      id: String(x.id ?? x.capability_id ?? ""),
      kind: String(x.kind ?? "tool"),
      title: String(x.title ?? x.name ?? x.id ?? ""),
      summary: String(x.summary ?? x.description ?? ""),
      source: typeof x.source === "string" ? x.source : undefined,
      protected: typeof x.protected === "boolean" ? x.protected : undefined,
    }))
    .filter((item) => item.id.length > 0);
  const ok = res.ok && data.ok !== false;
  return {
    ok,
    query: opts.query,
    items,
    total: typeof data.total === "number" ? data.total : items.length,
    code: typeof data.code === "string" ? data.code : undefined,
    error: typeof rawError(data) === "string" ? rawError(data) : !ok ? `HTTP ${res.status}` : undefined,
  };
}

function rawError(data: Record<string, unknown>): string | undefined {
  return typeof data.error === "string" ? data.error : undefined;
}

export async function describeCapability(
  capabilityId: string,
): Promise<CapabilityDetailResponse> {
  const params = new URLSearchParams({ id: capabilityId });
  const res = await authedFetch(`${httpBase()}/v1/capabilities/describe?${params.toString()}`);
  const data = await parseJsonSafe<Record<string, unknown>>(res);
  const ok = res.ok && data.ok !== false;
  const rawCap =
    data.capability && typeof data.capability === "object"
      ? (data.capability as Record<string, unknown>)
      : ok && (data.id || data.capability_id)
        ? data
        : null;

  let capability: CapabilityDetail | undefined;
  if (rawCap) {
    const rest: Record<string, unknown> = { ...rawCap };
    if (rawCap === data) {
      delete rest.ok;
    }
    capability = {
      ...rest,
      id: String(rawCap.id ?? rawCap.capability_id ?? capabilityId),
      kind: String(rawCap.kind ?? "tool"),
      title: String(rawCap.title ?? rawCap.name ?? capabilityId),
      summary: String(rawCap.summary ?? rawCap.description ?? ""),
      source: typeof rawCap.source === "string" ? rawCap.source : undefined,
      protected: typeof rawCap.protected === "boolean" ? rawCap.protected : undefined,
      schema:
        rawCap.schema && typeof rawCap.schema === "object" && !Array.isArray(rawCap.schema)
          ? (rawCap.schema as Record<string, unknown>)
          : null,
      instructions:
        typeof rawCap.instructions === "string" || Array.isArray(rawCap.instructions)
          ? (rawCap.instructions as string | string[])
          : null,
      actions: Array.isArray(rawCap.actions) ? rawCap.actions : undefined,
      catalog:
        Array.isArray(rawCap.catalog) ||
        (rawCap.catalog && typeof rawCap.catalog === "object")
          ? (rawCap.catalog as unknown[] | Record<string, unknown>)
          : null,
      metadata:
        rawCap.metadata && typeof rawCap.metadata === "object" && !Array.isArray(rawCap.metadata)
          ? (rawCap.metadata as Record<string, unknown>)
          : null,
    };
  }

  return {
    ok,
    capability,
    code: typeof data.code === "string" ? data.code : undefined,
    error: typeof data.error === "string" ? data.error : !ok ? `HTTP ${res.status}` : undefined,
  };
}
