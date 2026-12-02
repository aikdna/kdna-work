// Per-session token-usage accumulation (OPE-42). Pure functions so the reducer is
// unit-testable without the app. The server attaches a `usage` sidecar
// ({model, input, output, cache_read, cache_write}) to assistant messages and to the
// assistant_message event; older servers and non-reporting backends send none, and
// everything here no-ops gracefully in that case.

import type { ConversationMessage } from "./api";
import type { SessionUsage, TurnRoutingStats, TurnUsage } from "./types";

export function emptyUsage(): SessionUsage {
  return { byModel: {}, context: 0 };
}

const num = (v: any): number => {
  const n = Number(v);
  return Number.isFinite(n) && n > 0 ? n : 0;
};

const nonNegOrUndefined = (v: unknown): number | undefined => {
  if (v === null || v === undefined || v === "") return undefined;
  const n = Number(v);
  return Number.isFinite(n) && n >= 0 ? n : undefined;
};

function normalizeRoutingStats(raw: unknown): TurnRoutingStats | null {
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Record<string, unknown>;
  const leadCalls = nonNegOrUndefined(obj.lead_calls);
  const workerCalls = nonNegOrUndefined(obj.worker_calls);
  if (leadCalls === undefined && workerCalls === undefined) return null;
  const actual = nonNegOrUndefined(obj.actual_cost_usd);
  const baseline = nonNegOrUndefined(obj.lead_baseline_cost_usd);
  const savings = nonNegOrUndefined(obj.estimated_savings_usd);
  return {
    lead_calls: leadCalls ?? 0,
    worker_calls: workerCalls ?? 0,
    ...(actual !== undefined ? { actual_cost_usd: actual } : {}),
    ...(baseline !== undefined ? { lead_baseline_cost_usd: baseline } : {}),
    ...(savings !== undefined ? { estimated_savings_usd: savings } : {}),
    ...(typeof obj.lead_model === "string" && obj.lead_model ? { lead_model: obj.lead_model } : {}),
    ...(typeof obj.worker_model === "string" && obj.worker_model ? { worker_model: obj.worker_model } : {}),
  };
}

/** Fold one turn's usage sidecar into the session accumulation. */
export function addTurnUsage(prev: SessionUsage, raw: any): SessionUsage {
  if (!raw || typeof raw !== "object") return prev;
  const callCost = nonNegOrUndefined(raw.call_cost_usd);
  const turnCost = nonNegOrUndefined(raw.turn_cost_usd);
  const sessionCost = nonNegOrUndefined(raw.session_cost_usd);
  const turnLimit = nonNegOrUndefined(raw.turn_cost_limit_usd);
  const sessionLimit = nonNegOrUndefined(raw.session_cost_limit_usd);
  const routingRole = typeof raw.routing_role === "string" && raw.routing_role ? raw.routing_role : undefined;
  const hasCostKnown = typeof raw.cost_known === "boolean";
  const rawRouting = "routing" in raw ? normalizeRoutingStats(raw.routing) : undefined;

  const turn: TurnUsage = {
    model: typeof raw.model === "string" && raw.model ? raw.model : null,
    input: num(raw.input),
    output: num(raw.output),
    cache_read: num(raw.cache_read),
    cache_write: num(raw.cache_write),
  };
  const key = turn.model || "unknown";
  const cur = prev.byModel[key];

  const modelEntry: TurnUsage = {
    model: turn.model,
    input: (cur?.input || 0) + turn.input,
    output: (cur?.output || 0) + turn.output,
    cache_read: (cur?.cache_read || 0) + turn.cache_read,
    cache_write: (cur?.cache_write || 0) + turn.cache_write,
  };
  if (callCost !== undefined || typeof cur?.call_cost_usd === "number") {
    modelEntry.call_cost_usd = (cur?.call_cost_usd || 0) + (callCost || 0);
  }
  if (routingRole !== undefined || cur?.routing_role !== undefined) {
    modelEntry.routing_role = routingRole ?? cur?.routing_role;
  }

  const next: SessionUsage = {
    byModel: {
      ...prev.byModel,
      [key]: modelEntry,
    },
    // Prompt-side total of the LATEST round-trip = what currently sits in the
    // context window (not a sum — each request resends the whole history).
    context: turn.input + turn.cache_read + turn.cache_write,
  };

  if (hasCostKnown) {
    next.cost_known = raw.cost_known;
  } else if (prev.cost_known !== undefined) {
    next.cost_known = prev.cost_known;
  }

  if (callCost !== undefined) {
    next.call_cost_usd = callCost;
  } else if (raw.call_cost_usd === null) {
    next.call_cost_usd = null;
  } else if (prev.call_cost_usd !== undefined) {
    next.call_cost_usd = prev.call_cost_usd;
  }

  if (turnCost !== undefined) {
    next.turn_cost_usd = turnCost;
  } else if (raw.turn_cost_usd === null) {
    next.turn_cost_usd = null;
  } else if (prev.turn_cost_usd !== undefined) {
    next.turn_cost_usd = prev.turn_cost_usd;
  }

  if (sessionCost !== undefined) {
    next.session_cost_usd = sessionCost;
  } else if (callCost !== undefined) {
    next.session_cost_usd = (typeof prev.session_cost_usd === "number" ? prev.session_cost_usd : 0) + callCost;
  } else if (raw.session_cost_usd === null) {
    next.session_cost_usd = null;
  } else if (prev.session_cost_usd !== undefined) {
    next.session_cost_usd = prev.session_cost_usd;
  }

  if (turnLimit !== undefined) {
    next.turn_cost_limit_usd = turnLimit;
  } else if (prev.turn_cost_limit_usd !== undefined) {
    next.turn_cost_limit_usd = prev.turn_cost_limit_usd;
  }

  if (sessionLimit !== undefined) {
    next.session_cost_limit_usd = sessionLimit;
  } else if (prev.session_cost_limit_usd !== undefined) {
    next.session_cost_limit_usd = prev.session_cost_limit_usd;
  }

  if (routingRole !== undefined) {
    next.routing_role = routingRole;
  } else if (prev.routing_role !== undefined) {
    next.routing_role = prev.routing_role;
  }

  if (rawRouting !== undefined) {
    next.routing = rawRouting;
  } else if (prev.routing !== undefined) {
    next.routing = prev.routing;
  }

  return next;
}

/** Attach end-of-turn Lead/Worker routing telemetry onto the active SessionUsage. */
export function applyTurnRouting(prev: SessionUsage, rawRouting: unknown): SessionUsage {
  const stats = normalizeRoutingStats(rawRouting);
  if (!stats) return prev;
  return { ...prev, routing: stats };
}

/**
 * Sync per-session limit snapshot changes back into SessionUsage.
 * Only merges the limit fields (`turn_cost_limit_usd` / `session_cost_limit_usd`) so a cold
 * snapshot (`cost_known: false`, `turn_cost_usd: null`, `session_cost_usd: null`) never wipes
 * out accumulated real costs already tracked on the active session.
 */
export function applySessionLimits(
  prev: SessionUsage,
  snap: {
    max_cost_usd?: number | null;
    turn_cost_limit_usd?: number | null;
    session_cost_limit_usd?: number | null;
    turn_cost_usd?: number | null;
    session_cost_usd?: number | null;
    cost_known?: boolean;
  },
): SessionUsage {
  const next: SessionUsage = { ...prev };
  const turnLimit = nonNegOrUndefined(snap.turn_cost_limit_usd ?? snap.max_cost_usd);
  const sessionLimit = nonNegOrUndefined(snap.session_cost_limit_usd);
  if (turnLimit !== undefined) next.turn_cost_limit_usd = turnLimit;
  if (sessionLimit !== undefined) next.session_cost_limit_usd = sessionLimit;
  return next;
}

/** Rebuild the accumulation from a replayed transcript (session load/switch). */
export function usageFromMessages(messages: ConversationMessage[]): SessionUsage {
  let acc = emptyUsage();
  for (const m of messages || []) {
    if (m.role === "assistant" && m.usage) acc = addTurnUsage(acc, m.usage);
  }
  return acc;
}

/** All tokens consumed this session, across models and directions (chip headline). */
export function totalTokens(u: SessionUsage): number {
  return Object.values(u.byModel).reduce(
    (sum, t) => sum + t.input + t.output + t.cache_read + t.cache_write,
    0,
  );
}

/** 980 → "980", 12_400 → "12.4k", 982_000 → "982k", 1_240_000 → "1.24M". */
export function formatTokens(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return "0";
  if (n < 1000) return String(Math.round(n));
  if (n < 1_000_000) {
    const k = n / 1000;
    return (k < 100 ? k.toFixed(1).replace(/\.0$/, "") : String(Math.round(k))) + "k";
  }
  const m = n / 1_000_000;
  return (m < 100 ? m.toFixed(2).replace(/\.?0+$/, "") : String(Math.round(m))) + "M";
}
