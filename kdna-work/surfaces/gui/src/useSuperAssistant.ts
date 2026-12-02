import { useCallback, useEffect, useRef, useState } from "react";
import { getSuperAssistant, nameSuperAssistant, setAssistantContext, WALL_CHANGED, type SuperAssistantSnapshot } from "./api";

/** No browser-persisted identity: account changes invalidate pending responses and names. */
export function useSuperAssistant(ready: boolean) {
  const [snapshot, setSnapshot] = useState<SuperAssistantSnapshot | null>(null);
  const [error, setError] = useState(false);
  const [loading, setLoading] = useState(false);
  const [epoch, setEpoch] = useState(0);
  const generation = useRef(0);
  useEffect(() => {
    const reset = () => {
      generation.current += 1;
      setAssistantContext();
      setSnapshot(null);
      setError(false);
      setEpoch((n) => n + 1);
    };
    window.addEventListener(WALL_CHANGED, reset);
    return () => window.removeEventListener(WALL_CHANGED, reset);
  }, []);
  useEffect(() => {
    const request = ++generation.current;
    setSnapshot(null);
    setError(false);
    if (!ready) { setLoading(false); return; }
    setLoading(true);
    Promise.resolve().then(getSuperAssistant).then((next) => {
      if (request === generation.current) { setAssistantContext(next.context); setSnapshot(next); setError(false); }
    }).catch(() => { if (request === generation.current) setError(true); })
      .finally(() => { if (request === generation.current) setLoading(false); });
    return () => { generation.current += 1; };
  }, [ready, epoch]);
  const save = useCallback(async (name: string, id?: string) => {
    const request = generation.current;
    if ((!snapshot?.authenticated && !snapshot?.context) || !snapshot?.context) throw new Error("authentication_required");
    const identity = await nameSuperAssistant(name, snapshot.context, id);
    if (request !== generation.current) throw new Error("account_changed");
    setSnapshot({ ...snapshot, identity });
    return identity;
  }, [snapshot]);
  return { snapshot, error, loading, pending: ready && !snapshot && !error,
    save, retry: () => setEpoch((n) => n + 1) };
}
