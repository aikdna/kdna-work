// D7 ① (second half, step 7): the scope a judgment asset DECLARES ABOUT ITSELF.
//
// Step 6 put "which judgment did this turn actually carry" on the answer's identity row. That
// answers *who*, not *what it claims to be*. An asset carries its own `judgment_role`
// (`acts_as` / `does_not_act_as` / `responsibility`) inside its capsule — the author's own
// statement of what this judgment is and is not for. Nothing in the per-turn event carries it,
// but the asset's own bytes do, so this reads them from the asset — never from a form field,
// the activation ledger's summary, or an inference of ours.
//
// WHERE THE BYTES COME FROM (both existing endpoints, no backend change):
//   · GET  /v1/kdna/activation → the ledger's records, used ONLY as an `asset_id → path` index.
//   · POST /v1/kdna/load       → `{ok, engine, capsule}`, whose `context.judgment_role` is the
//                                asset's own declaration (coworker/tools/kdna_core.py:355).
//
// IDENTITY GUARD: a path is not proof. The capsule must state the SAME `asset.asset_id` as the
// chip (and the same `asset.version` when the chip carries one). A ledger that drifted, a file
// swapped under the same name, or an asset that only looks similar all fail the guard and
// render nothing at all — an empty claim is worse than silence.
//
// SILENCE IS THE DEFAULT. Asset not in the index / load failed / capsule has no
// `judgment_role` / every field blank → `null`, and the row shows no scope entry whatsoever.
import { useEffect, useState } from "react";
import { getKdnaActivation, kdnaLoad } from "./api";

/** The subset of a capsule's `judgment_role` this UI is allowed to show. */
export type KdnaDeclaredScope = {
  acts_as?: string;
  does_not_act_as?: string;
  responsibility?: string;
};

/** Capsule payloads arrive untyped from the sidecar; read them defensively. */
type Capsule = {
  asset?: { asset_id?: unknown; version?: unknown };
  context?: { judgment_role?: unknown };
};

function nonEmpty(v: unknown): string | undefined {
  return typeof v === "string" && v.trim() ? v.trim() : undefined;
}

/** Pull `judgment_role` out of a capsule, returning null unless something is actually declared. */
function readDeclaredScope(capsule: Capsule): KdnaDeclaredScope | null {
  const role = capsule.context?.judgment_role;
  if (!role || typeof role !== "object") return null;
  const r = role as Record<string, unknown>;
  const scope: KdnaDeclaredScope = {
    acts_as: nonEmpty(r.acts_as),
    does_not_act_as: nonEmpty(r.does_not_act_as),
    responsibility: nonEmpty(r.responsibility),
  };
  return scope.acts_as || scope.does_not_act_as || scope.responsibility ? scope : null;
}

// One attempt per asset_id for the lifetime of the page. The declared scope is a fixed property
// of an (asset_id, version) pair — not a per-turn fact — so re-reading it on every render, every
// turn, or every re-render of the same message would be pure waste. A failure is cached too:
// retrying a 404 on each paint helps nobody, and "we could not read it" renders as silence
// either way.
const cache = new Map<string, Promise<KdnaDeclaredScope | null>>();

/** Test seam only: drop the memo between cases. Not called by product code. */
export function __resetDeclaredScopeCache(): void {
  cache.clear();
}

async function resolveDeclaredScope(
  assetId: string,
  expectedVersion: string | null,
): Promise<KdnaDeclaredScope | null> {
  const status = await getKdnaActivation();
  // `assets` covers every asset the ledger knows; the active record is a fallback for a ledger
  // shape that only reports one. Either way the lookup is by the chip's own id — the question
  // "which asset is active now" is deliberately NOT asked (that is step 6's rule, unchanged).
  const records = status.assets ?? [];
  const record =
    records.find((a) => a.asset_id === assetId) ??
    (status.active_record?.asset_id === assetId ? status.active_record : null);
  if (!record?.path) return null;

  const res = await kdnaLoad(record.path);
  if (!res?.ok) return null;
  // The route answers with the capsule at the top level (`{ok, engine, capsule}`).
  const capsule = (res as unknown as { capsule?: Capsule }).capsule;
  if (!capsule) return null;
  if (capsule.asset?.asset_id !== assetId) return null;
  if (expectedVersion && capsule.asset?.version !== expectedVersion) return null;
  return readDeclaredScope(capsule);
}

/** Memoized `asset_id → declared scope`. Resolves to null for every failure mode. */
export function declaredScopeFor(
  assetId: string,
  expectedVersion: string | null,
): Promise<KdnaDeclaredScope | null> {
  const hit = cache.get(assetId);
  if (hit) return hit;
  const pending = resolveDeclaredScope(assetId, expectedVersion).catch(() => null);
  cache.set(assetId, pending);
  return pending;
}

/**
 * The scope the given judgment asset declares about itself, or null when it declares none, is
 * unreadable, or does not match the identity the turn named. `assetId === null` (a turn whose
 * payload carried no identity) never touches the network.
 */
export function useKdnaDeclaredScope(
  assetId: string | null,
  version: string | null,
): KdnaDeclaredScope | null {
  const [scope, setScope] = useState<KdnaDeclaredScope | null>(null);
  useEffect(() => {
    let alive = true;
    setScope(null);
    if (!assetId) return;
    void declaredScopeFor(assetId, version).then((s) => {
      if (alive) setScope(s);
    });
    return () => {
      alive = false;
    };
  }, [assetId, version]);
  return scope;
}
