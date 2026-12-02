import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  createAutomation,
  deleteAutomation,
  getAutomation,
  getAutomations,
  markAutomationSeen,
  announceAutomationsChanged,
  AUTOMATIONS_CHANGED,
  updateAutomation,
  type Automation,
  type AutomationRun,
} from "../api";
import { Icon } from "./Icon";
import { AutomationQuickstart } from "./AutomationQuickstart";
import { PageShell, PageBack, PageTitle, PageActions } from "./PageShell";
import { AsyncNote, type AsyncState } from "./AsyncState";
import { LineIllustration } from "./LineIllustration";
import { getWorkHomeUi } from "../locales/workHomeUi";
import "./WorkHome.css";

// Shared utility strings (the §28 page shell — mirrors IntegrationsView's constants).
const CARD = "rounded-tokcard border border-line bg-panel";
const RUN_STATUS: Record<string, string> = { running: "tasks.state.running", ok: "tasks.state.answered", error: "tasks.state.failed", skipped: "auto.runSkipped", blocked: "auto.runBlocked" };
const RUN_TRIGGER: Record<string, string> = { schedule: "auto.triggerSchedule", catchup: "auto.triggerCatchup", event: "auto.triggerEvent", manual: "auto.triggerManual", test: "auto.triggerTest" };

// Async states ride the shared three-piece set (AsyncState.tsx): the first
// fetch shows loading, a failed first fetch shows an honest error with retry —
// never a fake empty. A later failed POLL keeps the last real data (sticky).
type Async<T> = { state: AsyncState; data: T };
const pending = <T,>(): Async<T> => ({ state: "loading", data: undefined as T });

// Only represent schedules this editor can preserve exactly. Other schedules remain unchanged
// unless the user explicitly elects to replace them.
function fromCron(cron?: string | null): { time: string; freq: string } | null {
  const parts = (cron || "").trim().split(/\s+/);
  if (parts.length !== 5) return null;
  const [m, h, day, month, dow] = parts;
  if (!/^\d+$/.test(m) || !/^\d+$/.test(h) || Number(m)>59 || Number(h)>23 || day!=="*" || month!=="*" || !["*","1-5","0,6","6,0"].includes(dow)) return null;
  return {time:`${h.padStart(2,"0")}:${m.padStart(2,"0")}`,freq:dow === "1-5" ? "weekdays" : dow === "*" ? "daily" : "weekends"};
}

const fmt = (t: number | null, language: string) =>
  t ? new Date(t * 1000).toLocaleString(language, { dateStyle: "medium", timeStyle: "short" }) : "—";

// Map a simple time-of-day + frequency selection to a 5-field cron string.
function toCron(time: string, freq: string): string {
  const [h, m] = (time || "09:00").split(":").map((x) => parseInt(x, 10) || 0);
  const dow = freq === "weekdays" ? "1-5" : freq === "weekends" ? "0,6" : "*";
  return `${m} ${h} * * ${dow}`;
}

interface Props {
  // `task` gives the opened run session its context (banner + "Back to runs"; owner ask 2026-07-04).
  onOpenRun: (
    sessionId: string,
    workspace: string,
    agent: string,
    task?: { id: string; title: string },
  ) => void;
  onRunNow: (taskId: string, title?: string) => void;
  // Open directly on a task's detail (set by the run banner's "Back to runs").
  initialOpenId?: string | null;
}

export function ScheduledView({ onOpenRun, onRunNow, initialOpenId }: Props) {
  const { t, i18n } = useTranslation();
  const ui = getWorkHomeUi(i18n.resolvedLanguage || i18n.language).automations;
  const [tasks, setTasks] = useState<Async<Automation[]>>(pending());
  const [openId, setOpenId] = useState<string | null>(initialOpenId ?? null);
  const [showForm, setShowForm] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [refreshError, setRefreshError] = useState(false);
  const [createError, setCreateError] = useState(false);

  // The sidebar's Scheduled band can retarget an ALREADY-open Automations surface —
  // initial state alone would ignore the change (UX-023).
  useEffect(() => {
    if (initialOpenId) setOpenId(initialOpenId);
  }, [initialOpenId]);

  const refresh = useCallback(() => {
    setTasks((cur) => (cur.state === "ready" || cur.state === "empty" ? cur : pending()));
    return getAutomations()
      .then((r) => { setTasks({ state: r.length ? "ready" : "empty", data: r }); setRefreshError(false); })
      .catch(() => {
        setRefreshError(true);
        setTasks((cur) =>
          cur.state === "ready" || cur.state === "empty" ? cur : { state: "error", data: [] },
        );
      });
  }, []);
  // WS-incremental refresh (perf §9.8): automation writes (create/update/delete/seen
  // locally or in another window) broadcast data_changed → the app re-dispatches
  // AUTOMATIONS_CHANGED; we refetch on that instead of a fixed 5s poll.
  useEffect(() => {
    refresh();
    const onChanged = () => refresh();
    window.addEventListener(AUTOMATIONS_CHANGED, onChanged);
    return () => window.removeEventListener(AUTOMATIONS_CHANGED, onChanged);
  }, [refresh]);
  const backToList = useCallback(() => { setOpenId(null); refresh(); }, [refresh]);

  // Create from a payload, refresh the list, and open the new task's detail. `permissions`
  // rides through for quickstart recipes (§25 write grants).
  const create = async (payload: {
    title: string;
    instructions: string;
    cron?: string;
    permissions?: { tool: string; target: string; access: "read" | "write" }[];
  }) => {
    if (busy !== null) return;
    setBusy(payload.title); setCreateError(false);
    try {
      const res = await createAutomation(payload);
      if (!res.ok || !res.task) throw new Error("automation-create-failed");
      announceAutomationsChanged();
      await refresh();
      setShowForm(false);
      setOpenId(res.task.id);
    } catch {
      setCreateError(true);
    } finally {
      setBusy(null);
    }
  };

  if (openId) {
    return (
      <TaskDetail
        key={openId}
        id={openId}
        onBack={backToList}
        onOpenRun={onOpenRun}
        onRunNow={onRunNow}
      />
    );
  }

  const empty = tasks.state === "empty";
  const showIntroduction = empty && !showForm;

  return (
    <PageShell>
      <PageTitle>{t("shell.automations")}</PageTitle>
      {!empty && !showForm && <PageActions><button
          className="text-caption px-3 py-t2 rounded-tok border border-lineStrong bg-panel hover:border-accent hover:text-accent shrink-0"
          data-testid="automation-create-open"
          onClick={() => setShowForm(true)}
        >
          {t("auto.new")}
        </button></PageActions>}
      <div className={showIntroduction ? "kdna-page-home" : undefined}>
        <header className={`kdna-page-intro work-home-introduction ${showIntroduction ? "kdna-page-intro--center" : "kdna-page-intro--compact"}`} data-testid="work-home-intro-automations">
          {showIntroduction && <LineIllustration name="automation-rhythm" className="kdna-page-intro-illustration" />}
          <h2 className="kdna-page-intro-title">{ui.heading}</h2>
          <p className="kdna-page-intro-description">{ui.description}</p>
          {showIntroduction && <div className="kdna-page-intro-actions">
            <button className="kdna-page-primary" data-testid="automation-create-open" onClick={() => setShowForm(true)}>{t("auto.new")}</button>
          </div>}
        </header>
      </div>

      <p className={`work-home-note${showIntroduction ? " is-centered" : ""}`}>{t("auto.runNote")}</p>

      {createError && <AsyncNote kind="error" text={t("auto.actionFailed")} testId="sched-create-error" />}
      {showForm && (
        <NewAutomationForm
          busy={busy !== null}
          onCancel={() => setShowForm(false)}
          onCreate={create}
        />
      )}

      {/* The quickstart (§29): ONE template system — role recipes + generic templates, each
          card with §27 connector dots; picking one expands the configure card. */}
      {(empty || showForm) && <details className="work-home-templates" data-testid="automation-templates">
        <summary>{t("auto.chooseTemplate")}</summary>
        <AutomationQuickstart busy={busy !== null} onCreate={create} />
      </details>}

      {refreshError && (tasks.state === "ready" || tasks.state === "empty") &&
        <AsyncNote kind="error" onRetry={refresh} testId="sched-list-refresh-error" />}
      {tasks.state === "loading" ? (
        <AsyncNote kind="loading" testId="sched-list-loading" />
      ) : tasks.state === "error" ? (
        <AsyncNote kind="error" onRetry={refresh} testId="sched-list-error" />
      ) : empty ? null : (
        <div className="flex flex-col gap-t3">
          {(tasks.data ?? []).map((a_) => (
            <div
              className={CARD + " sched-card px-4 py-3 cursor-pointer hover:border-lineStrong transition-colors"}
              key={a_.id}
              role="button" tabIndex={0} aria-label={a_.title}
              onKeyDown={e => {if(e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) {e.preventDefault();setOpenId(a_.id);}}}
              onClick={() => setOpenId(a_.id)}
            >
              <div className="flex items-center justify-between gap-t3 mb-1">
                <span className="text-body font-semibold truncate">{a_.title}</span>
                <button
                  className="sched-card-del focus-visible:!opacity-100"
                  title={t("auto.delete")}
                  aria-label={t("auto.deleteAria", { title: a_.title })}
                  onClick={async (e) => {
                    e.stopPropagation();
                    await deleteAutomation(a_.id);
                    refresh();
                  }}
                >
                  <Icon name="trash" size={14} />
                </button>
              </div>
              <div className="flex items-center gap-t2 text-caption text-muted">
                <Icon name="clock" size={13} className="text-faint shrink-0" />
                {a_.enabled ? a_.schedule : t("auto.paused")} · {t("auto.next", { time: fmt(a_.next_run, i18n.resolvedLanguage || i18n.language) })} · {t("auto.runCount", { count: a_.run_count })}
                {a_.last_status ? t("auto.lastStatus", { status: t(RUN_STATUS[a_.last_status] || "auto.runUnknown") }) : ""}
              </div>
            </div>
          ))}
        </div>
      )}
    </PageShell>
  );
}

function NewAutomationForm({
  busy,
  onCancel,
  onCreate,
}: {
  busy: boolean;
  onCancel: () => void;
  onCreate: (p: { title: string; instructions: string; cron?: string }) => void;
}) {
  const { t } = useTranslation();
  const [title, setTitle] = useState("");
  const [instructions, setInstructions] = useState("");
  const [time, setTime] = useState("09:00");
  const [freq, setFreq] = useState("daily");

  const valid = title.trim() && instructions.trim() && /^([01]\d|2[0-3]):[0-5]\d$/.test(time);

  return (
    <div className={CARD + " tmpl-form p-4 mb-4"}>
      <div className="text-caption uppercase tracking-[0.05em] text-faint mb-t3">
        {t("auto.new")}
      </div>
      <input
        className="tmpl-input"
        aria-label={t("auto.titlePlaceholder")}
        placeholder={t("auto.titlePlaceholder")}
        value={title}
        onChange={(e) => setTitle(e.target.value)}
      />
      <textarea
        className="tmpl-input tmpl-textarea"
        aria-label={t("auto.instructionsPlaceholder")}
        placeholder={t("auto.instructionsPlaceholder")}
        value={instructions}
        onChange={(e) => setInstructions(e.target.value)}
      />
      <div className="tmpl-sched">
        <label className="tmpl-field">
          <span>{t("auto.at")}</span>
          <input
            type="time"
            className="tmpl-input tmpl-time"
            value={time}
            onChange={(e) => setTime(e.target.value)}
          />
        </label>
        <label className="tmpl-field">
          <span>{t("auto.repeat")}</span>
          <select
            className="tmpl-input tmpl-select"
            value={freq}
            onChange={(e) => setFreq(e.target.value)}
          >
            <option value="daily">{t("auto.freqDaily")}</option>
            <option value="weekdays">{t("auto.freqWeekdays")}</option>
            <option value="weekends">{t("auto.freqWeekends")}</option>
          </select>
        </label>
      </div>
      <div className="tmpl-form-actions">
        <button
          className="btn-primary sm"
          disabled={!valid || busy}
          onClick={() =>
            onCreate({
              title: title.trim(),
              instructions: instructions.trim(),
              cron: toCron(time, freq),
            })
          }
        >
          {busy ? t("auto.creating") : t("auto.create")}
        </button>
        <button className="link" onClick={onCancel}>{t("common.cancel")}</button>
      </div>
    </div>
  );
}

function TaskDetail({
  id,
  onBack,
  onOpenRun,
  onRunNow,
}: {
  id: string;
  onBack: () => void;
  onOpenRun: (
    sessionId: string,
    workspace: string,
    agent: string,
    task?: { id: string; title: string },
  ) => void;
  onRunNow: (taskId: string, title?: string) => void;
}) {
  const { t, i18n } = useTranslation();
  const [task, setTask] = useState<Automation | null>(null);
  const [runs, setRuns] = useState<AutomationRun[]>([]);
  // loading → error/ready. A failed fetch is an honest error with retry —
  // never "Loading…" forever (the trap the deleted-task path already fixed).
  const [detailState, setDetailState] = useState<AsyncState>("loading");
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState("");
  const [instructions, setInstructions] = useState("");
  const [time, setTime] = useState("09:00");
  const [freq, setFreq] = useState("daily");
  const [scheduleEditing, setScheduleEditing] = useState(false), [scheduleDirty, setScheduleDirty] = useState(false);
  const [saveError, setSaveError] = useState(false);
  const [saving, setSaving] = useState(false);
  const [refreshError, setRefreshError] = useState(false);
  type DetailAction = { kind: "toggle"; enabled: boolean } | { kind: "delete" } | { kind: "revoke"; entry: string };
  const [actionError, setActionError] = useState<DetailAction | null>(null);
  const [actionBusy, setActionBusy] = useState(false);
  const actionPending = useRef(false);

  // The seen mark AS OF opening — the "new" pills compare against this frozen value
  // while mark-seen advances the stored one (badge clears; highlights survive).
  const [seenMark, setSeenMark] = useState<number | null>(null);
  const load = useRef({ active: false, sequence: 0, opening: true, pending: false, queued: false });

  const refresh = useCallback(async (): Promise<void> => {
    const state = load.current;
    if (!state.active) return;
    // Preserve the opening seen snapshot before acknowledging it. Events arriving
    // during that first read are coalesced, not allowed to replace its snapshot.
    if (state.opening && state.pending) { state.queued = true; return; }
    const opening = state.opening;
    const sequence = ++state.sequence;
    if (opening) state.pending = true;
    setDetailState((cur) => (cur === "ready" ? cur : "loading"));
    try {
      const d = await getAutomation(id);
      if (!state.active || sequence !== state.sequence) return;
      if (!d.task) {
        // Deleted (or a stale reopen target): "Loading…" forever is a trap —
        // fall back to the overview (owner-hit 2026-07-20).
        onBack();
        return;
      }
      setTask(d.task);
      setRuns(d.runs || []);
      setDetailState("ready");
      setRefreshError(false);
      if (opening) {
        state.opening = false;
        setSeenMark(d.task.seen_runs_at ?? 0);
        // Once per opening, never on event refresh (which this announcement triggers).
        markAutomationSeen(id).then(() => announceAutomationsChanged()).catch(() => {});
      }
    } catch {
      if (state.active && sequence === state.sequence) {
        setRefreshError(true);
        setDetailState((cur) => (cur === "ready" ? cur : "error"));
      }
    } finally {
      if (opening) {
        state.pending = false;
        if (state.queued && state.active) { state.queued = false; void refresh(); }
      }
    }
  }, [id, onBack]);
  useEffect(() => {
    load.current.active = true;
    void refresh();
    const onChanged = () => { void refresh(); };
    window.addEventListener(AUTOMATIONS_CHANGED, onChanged);
    return () => {
      load.current.active = false;
      load.current.sequence += 1;
      window.removeEventListener(AUTOMATIONS_CHANGED, onChanged);
    };
  }, [refresh]);

  if (detailState !== "ready" || !task)
    return (
      <PageShell><PageBack label={t("auto.backToAutomations")} onClick={onBack}/><PageTitle>{t("shell.automations")}</PageTitle>
        <div className="py-t8 flex justify-center">
          {detailState === "error" ? (
            <AsyncNote kind="error" onRetry={refresh} testId="sched-detail-error" />
          ) : (
            <AsyncNote kind="loading" testId="sched-detail-loading" />
          )}
        </div>
      </PageShell>
    );

  const startEdit = () => {
    setTitle(task.title);
    setInstructions(task.instructions);
    const schedule = fromCron(task.schedule_raw?.cron);
    setTime(schedule?.time || "09:00"); setFreq(schedule?.freq || "daily");
    setScheduleEditing(!!schedule); setScheduleDirty(false); setSaveError(false);
    setEditing(true);
  };
  const saveEdit = async () => {
    if (saving || !title.trim() || !instructions.trim() || (scheduleDirty && !/^([01]\d|2[0-3]):[0-5]\d$/.test(time))) return;
    setSaving(true);
    try {
      setSaveError(false);
      const result = await updateAutomation(id, {
        title: title.trim(),
        instructions: instructions.trim(),
        ...(scheduleDirty ? {cron: toCron(time, freq)} : {}),
      });
      if (result.ok === false) throw new Error("save-failed");
      await refresh();
      setEditing(false);
    } catch { setSaveError(true); } finally {
      setSaving(false);
    }
  };
  const performAction = async (action: DetailAction) => {
    if (actionPending.current) return;
    actionPending.current = true;
    setActionBusy(true); setActionError(null);
    try {
      const result = action.kind === "delete"
        ? await deleteAutomation(id)
        : await updateAutomation(id, action.kind === "toggle" ? { enabled: action.enabled } : { revoke: action.entry });
      if (result?.ok !== true) throw new Error("automation-action-failed");
      if (action.kind === "delete") {
        announceAutomationsChanged();
        if (load.current.active) onBack();
      } else await refresh();
    } catch {
      if (load.current.active) setActionError(action);
    } finally {
      actionPending.current = false;
      if (load.current.active) setActionBusy(false);
    }
  };

  return (
    <PageShell>
      <PageBack label={t("auto.backToAutomations")} onClick={onBack}/>
      <PageTitle>{task.title}</PageTitle>
      <div className="sched-detail">
        <div className="sched-detail-head">
          {editing ? (
            <label className="tmpl-field">
            <span>{t("auto.title")}</span>
            <input
              aria-label={t("auto.title")} className="tmpl-input sched-edit-title"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder={t("auto.title")}
            />
            </label>
          ) : (
            <span className="text-body text-muted">{t("auto.detailsLabel")}</span>
          )}
          <PageActions><div className="sched-actions">
            {editing ? (
              <>
                <button className="btn-primary sm" disabled={saving || !title.trim() || !instructions.trim() || (scheduleDirty && !/^([01]\d|2[0-3]):[0-5]\d$/.test(time))} onClick={saveEdit}>
                  {saving ? t("auto.saving") : t("common.save")}
                </button>
                <button className="link" onClick={() => {setEditing(false);setSaveError(false);}}>{t("common.cancel")}</button>
              </>
            ) : (
              <>
                <button className="btn-primary sm" onClick={() => onRunNow(id, task.title)}>
                  {t("auto.runNow")}
                </button>
                <button className="btn sm" disabled={actionBusy} onClick={startEdit}>{t("common.edit")}</button>
                <button className="btn sm danger-btn" disabled={actionBusy} onClick={() => { void performAction({ kind: "delete" }); }}>
                  <Icon name="trash" size={14} /> {t("common.delete")}
                </button>
              </>
            )}
          </div></PageActions>
        </div>

        {saveError && <p role="alert" className="text-danger text-caption">{t("auto.saveFailed")}</p>}
        {refreshError && <AsyncNote kind="error" onRetry={refresh} testId="sched-detail-refresh-error" />}
        {actionError && <AsyncNote kind="error" text={t("auto.actionFailed")} onRetry={() => { void performAction(actionError); }} testId="sched-detail-action-error" />}
        {editing ? (
          !scheduleEditing ? <div className="text-body text-muted"><p>{task.schedule} · {t("auto.keepSchedule")}</p><button className="btn sm mt-3" onClick={() => {setScheduleEditing(true); setScheduleDirty(true);}}>{t("auto.changeSchedule")}</button></div> : <div className="tmpl-sched sched-edit-sched">
            <label className="tmpl-field">
              <span>{t("auto.at")}</span>
              <input type="time" className="tmpl-input tmpl-time" value={time} onChange={(e) => {setTime(e.target.value); setScheduleDirty(true);}} />
            </label>
            <label className="tmpl-field">
              <span>{t("auto.repeat")}</span>
              <select className="tmpl-input tmpl-select" value={freq} onChange={(e) => {setFreq(e.target.value); setScheduleDirty(true);}}>
                <option value="daily">{t("auto.freqDaily")}</option>
                <option value="weekdays">{t("auto.freqWeekdays")}</option>
                <option value="weekends">{t("auto.freqWeekends")}</option>
              </select>
            </label>
          </div>
        ) : (
          <div className="conn-meta">
            <label className="switch">
              <input type="checkbox" aria-label={t("auto.enabledLabel")} checked={task.enabled} disabled={actionBusy} onChange={() => { void performAction({ kind: "toggle", enabled: !task.enabled }); }} />
              <span className="slider" />
            </label>{" "}
            {task.enabled ? t("auto.activeNext", { time: fmt(task.next_run, i18n.resolvedLanguage || i18n.language) }) : t("auto.paused")} · {task.schedule}
          </div>
        )}

        <div className="sa-sub">{t("auto.instructions")}</div>
        {editing ? (
          <textarea
            aria-label={t("auto.instructions")} className="tmpl-input tmpl-textarea sched-edit-instr"
            value={instructions}
            onChange={(e) => setInstructions(e.target.value)}
          />
        ) : (
          <div className="sched-instructions">{task.instructions}</div>
        )}

        {(task.always_allowed || []).length > 0 && (
          <>
            <div className="sa-sub">{t("auto.alwaysAllowed")}</div>
            <div className="dim" style={{ marginBottom: 8, fontSize: 12.5 }}>
              {t("auto.alwaysAllowedHelp")}
            </div>
            <div className="sched-grants" data-testid="task-grants">
              {(task.always_allowed || []).map((rule) => (
                <div className="sched-grant" key={rule.entry}>
                  <span className="sched-grant-rule">
                    <code>{rule.tool}</code>
                    {rule.target && <span className="sched-grant-target"> → {rule.target}</span>}
                  </span>
                  <button
                    className="link"
                    title={t("auto.willAskAgain")}
                    disabled={actionBusy}
                    onClick={() => { void performAction({ kind: "revoke", entry: rule.entry }); }}
                  >
                    {t("shell.revoke")}
                  </button>
                </div>
              ))}
            </div>
          </>
        )}

        <div className="sa-sub">{t("auto.runsTitle")}</div>
        <div className="dim" style={{ marginBottom: 8, fontSize: 12.5 }}>
          {t("auto.runsSub")}
        </div>
        {runs.length === 0 && <div className="dim">{t("auto.noRuns")}</div>}
        {runs.map((r) => (
          <div
            className="sched-run open"
            key={r.run_id}
            role={r.session_id ? "button" : undefined} tabIndex={r.session_id ? 0 : undefined}
            onKeyDown={e => {if(r.session_id && (e.key === "Enter" || e.key === " ")) {e.preventDefault();onOpenRun(r.session_id, task.workspace, task.agent, {id:task.id,title:task.title});}}}
            onClick={() =>
              r.session_id &&
              onOpenRun(r.session_id, task.workspace, task.agent, {
                id: task.id,
                title: task.title,
              })
            }
            title={t("auto.openRun")}
          >
            <div className="sched-run-row">
              <span>
                {seenMark !== null && r.started_at > seenMark && (
                  <span className="run-new-pill" data-testid="run-new">{t("auto.newPill")}</span>
                )}
                {fmt(r.started_at, i18n.resolvedLanguage || i18n.language)} · <span className={"run-" + r.status}>{t(RUN_STATUS[r.status] || "auto.runUnknown")}</span> · {t(RUN_TRIGGER[r.trigger] || "auto.triggerUnknown")}
                {r.artifacts.length > 0 && <span className="dim"> {t("auto.fileCount", { count: r.artifacts.length })}</span>}
              </span>
              <span className="sched-run-go" aria-hidden>
                {t("auto.openGo")}
              </span>
            </div>
            {r.result_text && <div className="sched-run-peek">{r.result_text}</div>}
            {r.error && <div className="mcp-error">{r.error}</div>}
          </div>
        ))}
      </div>
    </PageShell>
  );
}
