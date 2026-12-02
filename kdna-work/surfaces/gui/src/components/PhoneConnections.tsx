import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { getAssistantPhoneDevices, WALL_CHANGED, type AssistantPhoneDevice } from "../api";
import { Icon } from "./Icon";

/** Read the device registry; pairing and delivery readiness are not inferred here. */
export function PhoneConnections() {
  const { t } = useTranslation();
  const [devices, setDevices] = useState<AssistantPhoneDevice[] | null>(null);
  const [error, setError] = useState(false);
  const active = useRef(false), sequence = useRef(0);
  const load = useCallback(async () => {
    if (!active.current) return;
    const ticket = ++sequence.current; setError(false);
    try { const rows = await getAssistantPhoneDevices(); if (active.current && ticket === sequence.current) setDevices(rows); }
    catch { if (active.current && ticket === sequence.current) setError(true); }
  }, []);
  useEffect(() => {
    active.current = true; void load();
    // Invalidate the previous account's response; the mounted page must still
    // be able to retry a fresh read after the account change.
    const clear = () => { sequence.current++; setDevices(null); setError(true); };
    window.addEventListener(WALL_CHANGED, clear);
    return () => { active.current = false; sequence.current++; window.removeEventListener(WALL_CHANGED, clear); };
  }, [load]);
  return <div data-testid="phone-connections">
    <h2 className="text-body font-semibold mb-t2">{t("tasks.devices")}</h2>
    {error ? <p role="status" className="text-caption text-muted">{t("tasks.devicesFailed")} <button className="underline min-h-6" onClick={() => void load()}>{t("common.refresh")}</button></p> : devices === null ? <p>{t("common.loading")}</p> : !devices.length ? <p className="text-caption text-muted">{t("tasks.noDevices")}</p> : <ul className="space-y-t2">{devices.map(d => <li key={d.device_id} className="flex items-center gap-t2 text-body"><Icon name="phone" size={16}/><span>{d.display_name}</span><span className="text-caption text-muted">{t(d.state === "active" ? "tasks.deviceActive" : "tasks.deviceInactive")}</span></li>)}</ul>}
  </div>;
}
