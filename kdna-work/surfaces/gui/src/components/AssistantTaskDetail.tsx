import { PageBack } from "./PageShell";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { cancelTask, getTasks, TASKS_CHANGED, WALL_CHANGED, type DispatchedTask } from "../api";
import { sourceLabel, stateLabel } from "./TasksView";

export const isModelUnavailableAssistantTask = (task: DispatchedTask) =>
  task.session_navigation === "task" && task.assistant_task?.task_id === task.task_id &&
  task.state === "failed" && task.failure_kind === "assistant_model_unavailable";
export type AssistantTaskRecovery = {
  onConfigureModel?: (taskId: string) => void;
  onPrepareTask?: (task: DispatchedTask, replace?: boolean) => "ready" | "conflict" | "waiting" | "unavailable";
  onKeepDraft?: () => void;
};

export function AssistantTaskDetail({ task, summaryShown = false, recipientName, onOpenInbox, onCancel, busy, onConfigureModel, onPrepareTask, onKeepDraft }: {
  task: DispatchedTask; summaryShown?: boolean; recipientName?: string; onOpenInbox?: (id: string, taskId?: string) => void;
  onCancel: (task: DispatchedTask) => void; busy?: boolean;
} & AssistantTaskRecovery) {
  const { t } = useTranslation();
  const [preparing, setPreparing] = useState("");
  const prepareRef = useRef<HTMLDivElement>(null), active = useRef(true);
  const prepareButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    active.current = true; setPreparing("");
    const clear = () => { active.current = false; setPreparing(""); };
    window.addEventListener(WALL_CHANGED, clear);
    return () => { active.current = false; window.removeEventListener(WALL_CHANGED, clear); };
  }, [task.task_id]);
  useEffect(() => { if (preparing && preparing !== "ready") prepareRef.current?.focus(); }, [preparing]);
  function prepare(replace = false) {
    if (active.current && isModelUnavailableAssistantTask(task)) setPreparing(onPrepareTask?.(task, replace) || "unavailable");
  }
  const recipient = task.assistant_task?.recipient_name?.trim() || task.device_name?.trim() || recipientName?.trim();
  const provenance = [task.assistant_task?.assistant_name?.trim(), sourceLabel(t, task),
    recipient ? t("superAssistant.phoneRecipient", { device: recipient }) : null].filter(Boolean).join(" · ");
  return <div className="phone-task-body">
    {!summaryShown && <><p className="phone-task-title">{task.text}</p><p role="status">{stateLabel(t, task.state)}</p></>}
    {task.result && <p className="phone-task-result">{task.result}</p>}{task.error && <p role="alert">{task.error}</p>}
    {provenance && <p className="phone-task-provenance">{provenance}</p>}
    {isModelUnavailableAssistantTask(task) && <div>
      <p>{t("superAssistant.modelFailedHelp")}</p>
      {onConfigureModel && <button className="btn" onClick={() => { if (active.current) onConfigureModel(task.task_id); }}>{t("superAssistant.configureModel")}</button>}
      {onPrepareTask && <button ref={prepareButton} className="btn" onClick={() => prepare()}>{t("superAssistant.prepareNewTask")}</button>}
      {preparing && preparing !== "ready" && <div ref={prepareRef} tabIndex={-1} role="alert">
        <p>{t(`superAssistant.draftPreparation.${preparing}`)}</p>
        {preparing === "conflict" && <>
          <button className="btn" onClick={() => prepare(true)}>{t("superAssistant.replaceDraft")}</button>
          <button className="btn" onClick={() => { if (active.current) onKeepDraft?.(); }}>{t("superAssistant.keepDraft")}</button>
        </>}
        <button className="btn" onClick={() => { setPreparing(""); prepareButton.current?.focus(); }}>{t("common.cancel")}</button>
      </div>}
    </div>}
    <p>{t(task.delivery_retired ? "superAssistant.phoneDeliveryRetired" : task.delivery_pending ? "superAssistant.phoneDeliveryPending" : "superAssistant.phoneNoReceipt")}</p>
    {task.inbox_item_id && onOpenInbox && <button className="btn" onClick={() => onOpenInbox(task.inbox_item_id!, task.task_id)}>{t("superAssistant.phoneOpenInbox")}</button>}
    {["queued", "running"].includes(task.state) && <button className="btn" disabled={busy} onClick={() => onCancel(task)}>{t("tasks.cancel")}</button>}
  </div>;
}

/** Opens the existing task read model, never the runtime-owned session's chat/WS. */
export function AssistantTaskView({ taskId, onBack, onOpenInbox, ...recovery }: {
  taskId: string; onBack: () => void; onOpenInbox?: (id: string, taskId?: string) => void;
} & AssistantTaskRecovery) {
  const { t } = useTranslation();
  const [task, setTask] = useState<DispatchedTask | null>(null), [error, setError] = useState("");
  const [loading, setLoading] = useState(true), [busy, setBusy] = useState(false);
  const epoch = useRef(0), read = useRef(0), active = useRef(true), blocked = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null), errorRef = useRef<HTMLParagraphElement>(null);
  async function load() {
    const version = epoch.current, request = ++read.current;
    try {
      const row = (await getTasks()).tasks.find(item => item.task_id === taskId && item.session_navigation === "task" && item.assistant_task?.task_id === taskId);
      if (active.current && !blocked.current && epoch.current === version && request === read.current) { setTask(row || null); setError(""); setLoading(false); }
    } catch {
      if (active.current && !blocked.current && epoch.current === version && request === read.current) { setTask(null); setError(t("superAssistant.taskReadError")); setLoading(false); }
    }
  }
  useEffect(() => {
    active.current = true; blocked.current = false; epoch.current++; setTask(null); setLoading(true); setError("");
    heading.current?.focus(); void load();
    const changed = () => { if (!blocked.current) void load(); };
    const clear = () => { blocked.current = true; epoch.current++; setTask(null); setError(""); setLoading(false); setBusy(false); };
    window.addEventListener(TASKS_CHANGED, changed); window.addEventListener(WALL_CHANGED, clear);
    const timer = setInterval(changed, 2500);
    return () => { active.current = false; epoch.current++; clearInterval(timer); window.removeEventListener(TASKS_CHANGED, changed); window.removeEventListener(WALL_CHANGED, clear); };
  }, [taskId]);
  useEffect(() => { if (error) errorRef.current?.focus(); }, [error]);
  async function stop(row: DispatchedTask) {
    if (busy || blocked.current) return; const version = epoch.current; setBusy(true);
    try {
      const response = await cancelTask(row.task_id);
      if (!response.ok) throw new Error("rejected");
      if (active.current && version === epoch.current) await load();
    } catch { if (active.current && version === epoch.current) setError(t("superAssistant.taskActionError")); }
    finally { if (active.current && version === epoch.current) setBusy(false); }
  }
  return <section className="assistant-section" aria-label={t("superAssistant.taskDetail")}>
    <PageBack label={t("superAssistant.backPhone")} onClick={onBack}/>
    <h2 ref={heading} tabIndex={-1} className="mt-6">{t("superAssistant.taskDetail")}</h2>
    <p>{t("superAssistant.taskReadOnly")}</p>
    {loading ? <p role="status">{t("common.loading")}</p> : error ? <p ref={errorRef} tabIndex={-1} role="alert">{error} <button className="btn" onClick={() => void load()}>{t("common.refresh")}</button></p> : task ?
      <AssistantTaskDetail task={task} onOpenInbox={onOpenInbox} onCancel={stop} busy={busy} {...recovery}/> : <p role="status">{t("superAssistant.taskUnavailable")}</p>}
  </section>;
}
