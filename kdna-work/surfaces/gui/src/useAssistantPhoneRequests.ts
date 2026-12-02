import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createAssistantPhoneTask, getAssistantPhoneTasks, WALL_CHANGED,
  type AssistantPhoneDevice, type AssistantPhoneRequest, type AssistantPhoneTask } from "./api";

export type PhoneSubmission = {
  request: AssistantPhoneRequest; recipient: string; released: boolean;
  phase: "submitting" | "unknown" | "checking" | "missing" | "unavailable" | "confirmed";
  error?: string; result?: AssistantPhoneTask;
};

/** App-owned, account-scoped request receipts. No durable task/draft store or authority. */
export function useAssistantPhoneRequests(identityId: string | undefined) {
  const [records, setRecords] = useState<PhoneSubmission[]>([]);
  const [draft, setDraftState] = useState("");
  const [draftRevision, setDraftRevision] = useState(0);
  const draftText = useRef("");
  const current = useRef<PhoneSubmission[]>([]), owner = useRef(identityId), epoch = useRef(0);
  const commit = (rows: PhoneSubmission[]) => { current.current = rows; setRecords(rows); };
  const clear = () => { epoch.current++; commit([]); draftText.current = ""; setDraftState(""); setDraftRevision(n => n + 1); };
  useLayoutEffect(() => {
    // A transient snapshot refresh does not discard same-account receipts. Login/logout
    // invalidates them synchronously via WALL_CHANGED, before any late response can settle.
    if (identityId !== undefined && owner.current !== identityId) { owner.current = identityId; clear(); }
  }, [identityId]);
  useEffect(() => {
    const reset = () => { owner.current = undefined; clear(); };
    window.addEventListener(WALL_CHANGED, reset);
    return () => { epoch.current++; window.removeEventListener(WALL_CHANGED, reset); };
  }, []);
  const patch = (id: string, revision: number, fields: Partial<PhoneSubmission>) => {
    if (revision === epoch.current) commit(current.current.map(row => row.request.task_id === id ? { ...row, ...fields } : row));
  };
  const scope = epoch.current;
  const owns = () => !!identityId && identityId === owner.current && scope === epoch.current;
  const setDraft = (text: string) => {
    if (!owns()) return;
    draftText.current = text; setDraftState(text);
  };
  const prepareDraft = (text: string, replace = false): "ready" | "conflict" | "waiting" | "unavailable" => {
    if (!owns()) return "unavailable";
    if (current.current.some(row => !row.released && !row.result)) return "waiting";
    if (!replace && draftText.current.trim() && draftText.current !== text) return "conflict";
    setDraft(text); setDraftRevision(n => n + 1); return "ready";
  };
  async function send(device: AssistantPhoneDevice, text: string) {
    if (!owns() || device.consent_state !== "authorized" || !text.trim() ||
      current.current.some(row => !row.released && !row.result)) return;
    const revision = epoch.current;
    const request = { device_id: device.device_id, revision: device.revision,
      task_id: "t" + Array.from(crypto.getRandomValues(new Uint8Array(6)), b => b.toString(16).padStart(2, "0")).join(""), text: text.trim() };
    commit([{ request, recipient: device.display_name, released: false, phase: "submitting" }, ...current.current]);
    try {
      const { task } = await createAssistantPhoneTask(request);
      patch(request.task_id, revision, { phase: "confirmed", result: task });
    } catch (e) {
      patch(request.task_id, revision, { phase: "unknown", error: e instanceof Error ? e.message : "assistant_phone_unavailable" });
    }
  }
  async function query(id: string) {
    const row = current.current.find(record => record.request.task_id === id);
    if (!owner.current || !row || ["submitting", "checking"].includes(row.phase)) return;
    const revision = epoch.current;
    patch(id, revision, { phase: "checking", error: undefined });
    try {
      const result = (await getAssistantPhoneTasks(row.request.device_id)).find(task => task.task_id === id);
      // Query only: a missing record never becomes an automatic POST or a new grant.
      patch(id, revision, result ? { phase: "confirmed", result } : { phase: "missing" });
    } catch (e) {
      patch(id, revision, { phase: "unavailable", error: e instanceof Error ? e.message : "assistant_phone_unavailable" });
    }
  }
  return { records: identityId === owner.current ? records : [], draft: identityId === owner.current ? draft : "",
    draftRevision, setDraft, prepareDraft, send, query,
    release: (id: string) => patch(id, epoch.current, { released: true }) };
}
export type AssistantPhoneRequests = ReturnType<typeof useAssistantPhoneRequests>;
