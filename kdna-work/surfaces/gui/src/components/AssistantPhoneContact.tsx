import { useEffect, useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { cancelTask, changeAssistantPhoneConsent, getAssistantPhoneDevices,
  getAssistantPhoneTasks, WALL_CHANGED, type AssistantPhoneDevice, type AssistantPhoneTask, type DispatchedTask } from "../api";
import type { AssistantPhoneRequests } from "../useAssistantPhoneRequests";
import { AssistantModelStatus } from "./AssistantModelStatus";
import type { AssistantModelConfiguration } from "../useAssistantModelSetup";
import type { AssistantTaskRecovery } from "./AssistantTaskDetail";
import { AssistantTaskDetail } from "./AssistantTaskDetail";
import { stateLabel } from "./TasksView";

/** Local dispatch; a selected phone is the recipient, not the task's origin. */
export function AssistantPhoneContact({ name, onOpenInbox, requests, configuration, onRefreshModel, onConfigureModel, onPrepareTask, onKeepDraft }: { name: string; onOpenInbox?: (id: string, taskId?: string) => void; requests: AssistantPhoneRequests; configuration: AssistantModelConfiguration; onRefreshModel: () => void } & AssistantTaskRecovery) {
  const { t } = useTranslation();
  const [devices, setDevices] = useState<AssistantPhoneDevice[]>([]), [selected, setSelected] = useState("");
  const [dispatchOpen, setDispatchOpen] = useState(false), [devicesLoaded, setDevicesLoaded] = useState(false);
  const [tasks, setTasks] = useState<AssistantPhoneTask[]>([]);
  const text = requests.draft, setText = requests.setDraft;
  const [error, setError] = useState(""), [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(""), [loading, setLoading] = useState(true), [confirm, setConfirm] = useState("");
  const waiting = requests.records.some(row => !row.released && !row.result);
  const alive = useRef(true), generation = useRef(0), locked = useRef(false), selection = useRef("");
  const devicesRead = useRef(0), tasksRead = useRef(0);
  const errorRef = useRef<HTMLParagraphElement>(null), requestErrorRef = useRef<HTMLParagraphElement>(null);
  const draftRef = useRef<HTMLTextAreaElement>(null), firstDeviceRef = useRef<HTMLInputElement>(null), resumeFocus = useRef(false);
  const device = devices.find(d => d.device_id === selected);
  useEffect(() => { setSelected(""); selection.current = ""; if (text.trim()) {setDispatchOpen(true); resumeFocus.current = true;} }, [requests.draftRevision]);
  useEffect(() => { if (text || waiting) setDispatchOpen(true); }, [text, waiting]);
  const fail = (cause: unknown) => { setError(cause instanceof Error ? cause.message : "assistant_phone_unavailable"); };
  async function refresh() {
    const epoch = generation.current, read = ++devicesRead.current;
    try {
      const rows = await getAssistantPhoneDevices();
      if (!alive.current || epoch !== generation.current || read !== devicesRead.current) return;
      setDevices(rows); setDevicesLoaded(true); setLoading(false);
    } catch (e) { if (alive.current && epoch === generation.current && read === devicesRead.current) { fail(e); setLoading(false); } }
  }
  useEffect(() => {
    alive.current = true;
    const clear = () => { generation.current++; locked.current = false; selection.current = "";
      setDevices([]); setDevicesLoaded(false); setDispatchOpen(false); setSelected(""); setTasks([]); setText(""); setConfirm(""); setBusy(""); setNotice(""); setError(""); };
    window.addEventListener(WALL_CHANGED, clear); void refresh();
    return () => { alive.current = false; generation.current++; window.removeEventListener(WALL_CHANGED, clear); };
  }, []);
  useEffect(() => {
    selection.current = selected; tasksRead.current++; setTasks([]);
    if (!selected) return;
    let live = true; const epoch = generation.current;
    const poll = async () => {
      const read = ++tasksRead.current;
      try { const rows = await getAssistantPhoneTasks(selected); if (live && read === tasksRead.current && epoch === generation.current && selected === selection.current) setTasks(rows); }
      catch (e) { if (live && read === tasksRead.current && epoch === generation.current && selected === selection.current) fail(e); }
    };
    void poll(); const timer = setInterval(poll, 2500);
    return () => { live = false; clearInterval(timer); };
  }, [selected]);
  const requestError = requests.records.find(row => row.error)?.error;
  useEffect(() => { if (error) errorRef.current?.focus(); }, [error]);
  useEffect(() => { if (requestError) requestErrorRef.current?.focus(); }, [requestError]);
  useEffect(() => {
    if (!waiting && dispatchOpen && resumeFocus.current) { resumeFocus.current = false; (draftRef.current || firstDeviceRef.current)?.focus(); }
  }, [waiting, dispatchOpen]);
  const owned = (epoch: number) => alive.current && generation.current === epoch;
  async function consent(d: AssistantPhoneDevice, revoke = false) {
    if (locked.current) return; locked.current = true; const epoch = generation.current;
    devicesRead.current++; setBusy(d.device_id); setError(""); setNotice("");
    try {
      const updated = await changeAssistantPhoneConsent(d, revoke);
      if (owned(epoch)) { devicesRead.current++; setDevices(rows => rows.map(row => row.device_id === d.device_id ? updated : row));
        setConfirm(""); setNotice(t(revoke ? "superAssistant.phoneRevoked" : "superAssistant.phoneAuthorized")); }
    } catch (e) { if (owned(epoch)) { fail(e); await refresh(); } }
    finally { if (owned(epoch)) { locked.current = false; setBusy(""); } }
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    if (locked.current || waiting || configuration.state !== "configured" || !device || device.state !== "active" || device.consent_state !== "authorized" || !text.trim()) return;
    // The App owns the request before the POST starts, including while this view is absent.
    void requests.send(device, text); setText(""); setError(""); setNotice("");
  }
  async function stop(task: DispatchedTask) {
    if (locked.current) return; locked.current = true; const epoch = generation.current; setBusy(task.task_id); setError("");
    try { const out = await cancelTask(task.task_id); if (!out.ok) throw new Error(out.code || "assistant_phone_unavailable");
      const rows = await getAssistantPhoneTasks(task.device_id); if (owned(epoch)) { tasksRead.current++; setTasks(rows); }
    } catch (e) { if (owned(epoch)) fail(e); }
    finally { if (owned(epoch)) { locked.current = false; setBusy(""); } }
  }
  return <div className="assistant-phone">
    <h2>{t("superAssistant.phone")}</h2><p>{t("superAssistant.phoneHelp")}</p>

    {error && <p ref={errorRef} tabIndex={-1} role="alert" className="phone-error">{t("superAssistant.phoneError")} <code>{error}</code>
      <button className="btn" disabled={!!busy} onClick={() => { setError(""); void refresh(); }}>{t("common.refresh")}</button></p>}
    <p role="status" aria-live="polite">{notice || (loading ? t("common.loading") : "")}</p>
    {!!requests.records.length && <section className="phone-requests" aria-label={t("superAssistant.phoneRequests")}>
      <h3>{t("superAssistant.phoneRequests")}</h3>
      <p>{t("superAssistant.phoneRequestLifetime")}</p>
      {requests.records.map(row => <article key={row.request.task_id} className="phone-request">
        <p><strong>{t("superAssistant.phoneRecipient", { device: row.recipient })}</strong> · <code>{row.request.task_id}</code></p>
        <p className="phone-request-text">{row.request.text}</p>
        <p role="status">{t(row.result ? "superAssistant.phoneReconciled" : row.phase === "submitting" ? "superAssistant.phoneSubmitting" : row.phase === "checking" ? "superAssistant.phoneChecking" : row.phase === "missing" ? "superAssistant.phoneMissing" : "superAssistant.phoneUncertain")}</p>
        {!row.result && !loading && devicesLoaded && !devices.some(d => d.device_id === row.request.device_id && d.state === "active" && d.consent_state === "authorized" && d.revision === row.request.revision) && <p>{t("superAssistant.phoneRecipientChanged")}</p>}
        {row.error && <p role="alert" tabIndex={-1} ref={row === requests.records.find(record => record.error) ? requestErrorRef : undefined} className="phone-error">{t("superAssistant.phoneQueryError")} <code>{row.error}</code></p>}
        {!row.result && <>
          <button className="btn" disabled={["submitting", "checking"].includes(row.phase)} onClick={() => void requests.query(row.request.task_id)}>{row.phase === "checking" ? "◌ " : ""}{t("superAssistant.phoneReconcile")}</button>
          {row.released ? <p>{t("superAssistant.phoneWaitEnded")}</p> : <button className="btn" onClick={() => { resumeFocus.current = true; setDispatchOpen(true); requests.release(row.request.task_id); }}>{t("superAssistant.phoneEndWaiting")}</button>}
          <p>{t("superAssistant.phoneEndWaitingHelp")}</p>
        </>}
      </article>)}
    </section>}
    <button className="btn" disabled={!!busy} onClick={() => void refresh()}>{t("superAssistant.phoneRefreshDevices")}</button>
    {!loading && devicesLoaded && !devices.length && <p>{t("superAssistant.phoneEmpty")}</p>}
    <div className="phone-devices">{devices.map((d, index) => <div key={d.device_id} className="phone-device">
      <label><input ref={index === 0 ? firstDeviceRef : undefined} type="radio" name="assistant-phone" value={d.device_id} checked={selected === d.device_id}
        disabled={!!busy} onChange={() => { setSelected(d.device_id); setNotice(""); setError(""); }} />
        <span><strong>{d.display_name}</strong><small>{d.platform || t("superAssistant.phoneDevice")} · {t(`superAssistant.phoneConsent.${d.consent_state}`)}{d.state !== "active" ? ` · ${t("superAssistant.phoneInactive")}` : ""}</small></span></label>
      {confirm === d.device_id ? <div className="phone-confirm" role="group" aria-label={`${t("superAssistant.phoneConfirmRevoke")} · ${d.display_name}`}><p>{t("superAssistant.phoneRevokeHelp")}</p>
        <button className="btn" onClick={() => void consent(d, true)} disabled={!!busy}>{busy === d.device_id ? "◌ " : ""}{t("superAssistant.phoneConfirmRevoke")}</button>
        <button className="btn" disabled={!!busy} onClick={() => setConfirm("")}>{t("common.cancel")}</button></div> :
        d.consent_state === "authorized" ? <button className="btn" disabled={!!busy} onClick={() => setConfirm(d.device_id)}>{t("superAssistant.phoneRevoke")}</button> :
        <button className="btn" disabled={!!busy || d.state !== "active"} onClick={() => void consent(d)}>{busy === d.device_id ? "◌ " : ""}{t("superAssistant.phoneAuthorize")}</button>}
    </div>)}</div>
    {configuration.state === "configured" ? <details className="subpage-disclosure phone-model-settings"><summary>{t("superAssistant.taskSettings")}</summary><AssistantModelStatus configuration={configuration} onRefresh={onRefreshModel} onConfigure={() => onConfigureModel?.("")}/></details> : <AssistantModelStatus configuration={configuration} onRefresh={onRefreshModel} onConfigure={() => onConfigureModel?.("")}/>}
    {(devices.length > 0 || text) && <div className="phone-dispatch">
      <details className="subpage-disclosure" open={dispatchOpen}><summary onClick={e => {e.preventDefault();setDispatchOpen(value => !value);}}>{t("superAssistant.desktopTask")}</summary><form onSubmit={submit}>
        <label htmlFor="assistant-phone-task">{device ? t("superAssistant.phonePrompt", { name, device: device.display_name }) : t("superAssistant.phoneDraftPrompt", { name })}</label>
        <textarea ref={draftRef} id="assistant-phone-task" name="task" value={text} maxLength={120} required disabled={!!busy || waiting}
          onChange={e => setText(e.target.value)} onKeyDown={e => { if ((e.metaKey || e.ctrlKey) && e.key === "Enter") { e.preventDefault(); e.currentTarget.form?.requestSubmit(); } }} />
        <p>{t("superAssistant.phoneDraftLifetime")}</p>
        {!device ? <p>{t("superAssistant.phoneReselect")}</p> : device.consent_state !== "authorized" || device.state !== "active" ? <p>{t("superAssistant.phoneNeedsConsent")}</p> : null}
        <p>{t("superAssistant.phoneDeliveryHelp")}</p>
        {waiting && <p>{t("superAssistant.phoneWaitingBeforeNew")}</p>}
        <button className="btn btn-primary" type="submit" disabled={!!busy || waiting || configuration.state !== "configured" || !device || device.state !== "active" || device.consent_state !== "authorized" || !text.trim()}>{t("superAssistant.phoneDispatch")}</button>
      </form></details>
      <div className="phone-tasks">{[...tasks, ...requests.records.flatMap(row => row.result && row.result.device_id === selected && !tasks.some(task => task.task_id === row.result?.task_id) ? [row.result] : [])].map(task => <details key={task.task_id} className="phone-task">
        <summary><span>{task.text}</span><small aria-live="polite">{stateLabel(t, task.state)}</small></summary>
        <AssistantTaskDetail task={task} summaryShown recipientName={devices.find(d => d.device_id === task.device_id)?.display_name} onOpenInbox={onOpenInbox} onCancel={stop} busy={!!busy} onConfigureModel={onConfigureModel} onPrepareTask={onPrepareTask} onKeepDraft={onKeepDraft}/>
      </details>)}</div>
    </div>}
  </div>;
}
