import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { getSettings, WALL_CHANGED } from "./api";

export type AssistantModelConfiguration = { state: "unknown" | "loading" | "error" | "unconfigured" | "configured"; model?: string };
export type AssistantModelReturn = { taskId?: string };

/** Same-account app memory only. Configuration is not a provider/connectivity test. */
export function useAssistantModelSetup(identityId: string | undefined, surface: string) {
  const [configuration, setConfiguration] = useState<AssistantModelConfiguration>({ state: "unknown" });
  const [returnTarget, setReturnTarget] = useState<AssistantModelReturn | null>(null);
  const target = useRef<AssistantModelReturn | null>(null), owner = useRef(identityId);
  const epoch = useRef(0), read = useRef(0), currentSurface = useRef(surface);
  currentSurface.current = surface;
  const discardReturn = () => { target.current = null; setReturnTarget(null); };
  const clear = () => { epoch.current++; read.current++; discardReturn(); setConfiguration({ state: "unknown" }); };
  useLayoutEffect(() => {
    if (identityId !== undefined && owner.current !== identityId) { owner.current = identityId; clear(); }
    if (surface !== "settings") discardReturn();
  }, [identityId, surface]);
  useEffect(() => {
    const reset = () => { owner.current = undefined; clear(); };
    window.addEventListener(WALL_CHANGED, reset);
    return () => { epoch.current++; read.current++; window.removeEventListener(WALL_CHANGED, reset); };
  }, []);
  const scope = epoch.current;
  const owns = () => !!identityId && owner.current === identityId && scope === epoch.current;
  const refresh = useCallback(async () => {
    if (!identityId || owner.current !== identityId || currentSurface.current !== "super-assistant") return;
    const version = epoch.current, request = ++read.current;
    setConfiguration({ state: "loading" });
    try {
      const settings = await getSettings();
      if (version !== epoch.current || request !== read.current || owner.current !== identityId) return;
      const model = typeof settings.model === "string" ? settings.model.trim() : "";
      setConfiguration(settings.model_ready === false ? { state: "unconfigured" } :
        settings.model_ready === true && model ? { state: "configured", model } : { state: "unknown" });
    } catch {
      if (version === epoch.current && request === read.current) setConfiguration({ state: "error" });
    }
  }, [identityId]);
  useEffect(() => {
    if (surface === "super-assistant") void refresh();
    return () => { read.current++; };
  }, [refresh, surface]);
  return {
    isCurrent: owns,
    configuration: identityId && identityId === owner.current ? configuration : { state: "unknown" } as AssistantModelConfiguration,
    refresh,
    returnTarget: identityId && identityId === owner.current && surface === "settings" ? returnTarget : null,
    beginSettings: (next: AssistantModelReturn) => {
      if (!owns() || currentSurface.current !== "super-assistant") return false;
      target.current = next; setReturnTarget(next); return true;
    },
    takeReturn: () => {
      if (!owns() || currentSurface.current !== "settings") return null;
      const next = target.current; discardReturn(); return next;
    },
    discardReturn,
  };
}
export type AssistantModelSetup = ReturnType<typeof useAssistantModelSetup>;
