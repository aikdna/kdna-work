// The session's active judgment (KDNA), fetched ONCE for the whole app.
//
// Before the side panel became a closed-by-default tab workspace (owner decision 2026-09-16,
// spec §3 D6 rev) this fact was a side effect of the rail's own section: with the rail mounted
// the fetch happened, with it closed nothing did. Three readers now need it — the session-header
// chip, the panel's 判断 tab, and the first-session guide — and two of them are outside the
// panel, so the fetch moved here and the section renders what it is handed.
//
// `refreshKey` is an opaque tag: any change to it re-reads the ledger. The app passes the
// session id, the browser refresh counter (turn end / file writes) and the active surface, so
// returning from the KDNA panel — where activation actually happens — re-reads it.
import { useCallback, useEffect, useState } from "react";
import { getKdnaActivation, type KdnaActivationRecord } from "./api";

export type KdnaFact = {
  state: "loading" | "error" | "ready";
  record: KdnaActivationRecord | null;
};

export function useKdnaFact(
  sessionId: string,
  refreshKey: string | number,
  enabled = true,
): { fact: KdnaFact; reload: () => void } {
  const [fact, setFact] = useState<KdnaFact>({ state: "loading", record: null });
  const [epoch, setEpoch] = useState(0);
  useEffect(() => {
    if (!enabled) { setFact({ state: "loading", record: null }); return; }
    let alive = true;
    // Keep the last known record while re-reading: a refresh must not blank the chip.
    setFact((prev) => ({ state: "loading", record: prev.record }));
    getKdnaActivation()
      .then((status) => {
        if (!alive) return;
        const rec = status.active_record?.state === "active" ? status.active_record : null;
        setFact({ state: "ready", record: rec });
      })
      .catch(() => {
        if (alive) setFact((prev) => ({ state: "error", record: prev.record }));
      });
    return () => {
      alive = false;
    };
  }, [sessionId, refreshKey, epoch, enabled]);
  const reload = useCallback(() => setEpoch((e) => e + 1), []);
  return { fact, reload };
}
