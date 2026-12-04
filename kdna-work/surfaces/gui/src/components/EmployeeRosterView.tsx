import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  createEmployee,
  ASSISTANT_CONTEXT_CHANGED,
  WALL_CHANGED,
  getEmployee,
  getEmployees,
  type Employee,
  type EmployeeAttentionItem,
  type EmployeeDetail,
  type EmployeeRoutine,
} from "../api";
import { ProjectTeams } from "./ProjectNavigation";
import { ProjectDetailView } from "./ProjectDetailView";
import { deriveRailView, useProjectOverview } from "../projectView";
import { Icon } from "./Icon";
import { PageShell, PageRefresh, PageTitle } from "./PageShell";
import { AsyncBlock, AsyncNote, type AsyncState } from "./AsyncState";
import { AttnBadge, LiveDot } from "./Sidebar";
import { BTN, CARD, INPUT } from "./kdna-ui";
import { LineIllustration } from "./LineIllustration";
import { getWorkHomeUi } from "../locales/workHomeUi";
import "./WorkHome.css";

// The roster renders `/v1/employees` and `/v1/employees/{id}` records, with
// an empty-state creation form using the same store as the CLI.
// Nothing here invents a status: `liveness` and `attention` are the server's own session
// signals, and `model.source` is what separates a PINNED model from the persona's advisory
// `recommended_models` — the view prints the distinction instead of picking one silently.
//
// R4 first slice (2026-09-25): the *read-only* stance was the failing half of `create-via-ui`
// (V's runs: 「员工由命令行创建（界面这一版只读）」). The roster now offers exactly one write
// control — creating an employee in the empty state — and it goes through `POST /v1/employees`,
// which calls the CLI's own `EmployeeStore.create`. Editing/deleting stay on the CLI.

type Async<T> = { state: AsyncState; data: T };
const pending = <T,>(): Async<T> => ({ state: "loading", data: undefined as T });
type Detail = { id: string; state: AsyncState; data: EmployeeDetail | null };

const H = "text-caption text-faint";
const V = "text-caption text-muted";

const modelText = (employee: Employee): string =>
  employee.model.model || employee.model.pinned || "";

// One "label: value" line of the employee's base facts.
function Fact({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  if (!value) return null;
  return (
    <div>
      <span className={H}>{label}: </span>
      <span className={mono ? V + " font-mono" : V}>{value}</span>
    </div>
  );
}

function routineSentence(t: (k: string, o?: Record<string, unknown>) => string, r: EmployeeRoutine): string {
  const last = r.newest_run;
  if (!last) return t("roster.neverRan");
  const status = last.status;
  if (status === "ok") return t("roster.lastRunOk", { at: last.started });
  if (status === "error") {
    const reason = last.failure_label || status;
    const failure = r.last_failure;
    const sameFailure = !!last.run_id && !!failure && failure.run_id === last.run_id
      && (failure.failure_label || failure.error) === reason;
    return t(sameFailure ? "roster.lastRunFailed" : "roster.lastRunError", { at: last.started, reason });
  }
  if (status === "skipped") return t("roster.lastRunSkipped", { at: last.started });
  return t("roster.lastRunState", { at: last.started, state: status });
}

function RoutineRow({ routine }: { routine: EmployeeRoutine }) {
  const { t } = useTranslation();
  const failure = routine.last_failure;
  return (
    <div className={CARD + " p-t3 space-y-t2"} data-testid={`employee-routine-${routine.id}`}>
      <div className="flex items-center gap-t2 flex-wrap">
        <span className="text-body text-ink">{routine.title || routine.id}</span>
        <span className="text-caption px-t2 py-t1 rounded-pill border border-line text-muted">
          {t(`roster.routineState.${routine.state}`, { defaultValue: routine.state })}
        </span>
        {!routine.enabled && (
          <span className="text-caption px-t2 py-t1 rounded-pill border border-line text-faint">
            {t("roster.routineDisabled")}
          </span>
        )}
        {routine.awaiting_confirmation && (
          <span className="text-caption px-t2 py-t1 rounded-pill border border-warnInk/40 text-warnInk">
            {t("roster.awaitingConfirmation")}
          </span>
        )}
      </div>
      <div className="space-y-t1">
        <Fact label={t("roster.routineSchedule")} value={routine.schedule} mono />
        <Fact label={t("roster.routineNext")} value={routine.next_run_iso} mono />
        <Fact
          label={t("roster.routineRuns")}
          value={t("roster.routineRunCount", { count: routine.run_count })}
        />
        <div className={V}>{routineSentence(t, routine)}</div>
        {failure && (
          <div className="text-caption text-danger" data-testid={`employee-routine-failure-${routine.id}`}>
            {t(failure.run_id === routine.newest_run?.run_id ? "roster.failureReason" : "roster.pastFailure")}: {failure.failure_label || failure.error || "—"}
            {failure.failure_advice ? ` · ${failure.failure_advice}` : ""}
          </div>
        )}
        {routine.degraded_reason && (
          <div className="text-caption text-faint">
            {t("roster.degradedReason")}: {routine.degraded_reason}
          </div>
        )}
        <Fact
          label={t("roster.routineDelivery")}
          value={routine.notify_target || routine.delivery_inbox}
          mono
        />
        {routine.triggers.length > 0 && (
          <Fact label={t("roster.routineTriggers")} value={routine.triggers.join(" · ")} mono />
        )}
      </div>
    </div>
  );
}

function AttentionRow({
  item,
  onOpenInbox,
}: {
  item: EmployeeAttentionItem;
  onOpenInbox: (itemId: string) => void;
}) {
  const { t } = useTranslation();
  return (
    <div
      className={CARD + " p-t3 flex items-start gap-t2"}
      data-testid={`employee-attention-${item.id}`}
    >
      <Icon name="bell" size={14} className="text-faint shrink-0 mt-t1" />
      <div className="min-w-0 flex-1">
        <div className="text-body text-ink break-words">{item.title}</div>
        <div className={V}>
          {t(`roster.kind.${item.kind}`, { defaultValue: item.kind })} · {item.session_title}
        </div>
      </div>
      <button
        className="text-caption text-accent hover:underline shrink-0"
        data-testid={`employee-attention-open-${item.id}`}
        onClick={() => onOpenInbox(item.id)}
      >
        {t("roster.openInInbox")}
      </button>
    </div>
  );
}

function EmployeeDetailPanel({
  detail,
  onOpenInbox,
}: {
  detail: EmployeeDetail;
  onOpenInbox: (itemId: string) => void;
}) {
  const { t } = useTranslation();
  const employee = detail.employee;
  if (!employee) return null;
  const workHours = employee.work_hours;
  const budget = employee.budget;
  const hoursText = workHours.enabled
    ? workHours.windows
        .map((w: any) => `${(w.days || []).join("-")} ${w.start}-${w.end}`)
        .join(", ") || t("roster.workHoursSet")
    : t("roster.workHoursUnset");
  const budgetText =
    budget.max_tokens == null && budget.max_calls == null
      ? t("roster.budgetUnlimited")
      : [
          budget.max_calls != null ? t("roster.budgetCalls", { count: budget.max_calls }) : "",
          budget.max_tokens != null ? t("roster.budgetTokens", { count: budget.max_tokens }) : "",
          t("roster.budgetWindow", { window: budget.window }),
        ]
          .filter(Boolean)
          .join(" · ");

  const recommended = employee.recommended_models.filter((m) => m !== employee.model.pinned);

  return (
    <div
      className="border-t border-line pt-t4 mt-t3 space-y-t4"
      data-testid="employee-detail"
    >
      {employee.problems.length > 0 && (
        <div className="space-y-t1" data-testid="employee-problems">
          <div className="text-caption text-warnInk">{t("roster.problems")}</div>
          {employee.problems.map((p, i) => (
            <div key={i} className="text-caption text-warnInk" data-testid={`employee-problem-${i}`}>
              {p}
            </div>
          ))}
        </div>
      )}



      {/* Routines owned by this employee, each with its newest run's outcome or failure. */}
      <section>
        <h3 className={H + " mb-t2"}>{t("roster.attention")}</h3>
        {detail.attention_items.length === 0 ? (
          <div className={V} data-testid="employee-no-attention">
            {t("roster.noAttention")}
          </div>
        ) : (
          <div className="space-y-t2">
            {detail.attention_items.map((item) => (
              <AttentionRow key={item.id} item={item} onOpenInbox={onOpenInbox} />
            ))}
          </div>
        )}
      </section>
      <section>
        <h3 className={H + " mb-t2"}>{t("roster.routines")}</h3>
        {detail.routines.length === 0 ? (
          <div className={V} data-testid="employee-no-routines">
            {t("roster.noRoutines")}
          </div>
        ) : (
          <div className="space-y-t2">
            {detail.routines.map((r) => (
              <RoutineRow key={r.id} routine={r} />
            ))}
          </div>
        )}
      </section>

      {/* What needs a human: a link into the ONE Inbox queue, not a second queue here. */}


      {/* The employee's own channel claims — declarations, not a delivery guarantee. */}
      <section>
        <h3 className={H + " mb-t2"}>{t("roster.channels")}</h3>
        {employee.channels.length === 0 ? (
          <div className={V} data-testid="employee-no-channels">
            {t("roster.noChannels")}
          </div>
        ) : (
          <div className="space-y-t1">
            {employee.channels.map((c, i) => (
              <div key={i} className={V + " font-mono"} data-testid={`employee-channel-${i}`}>
                {c.channel}
                {c.target ? `:${c.target}` : ""} · {c.inbox}
              </div>
            ))}
          </div>
        )}
      </section>
      {/* Base facts — everything on this list is a stored/resolved field, printed as-is. */}
      <details className="subpage-disclosure">
        <summary>{t("roster.facts")}</summary>
        <div className="space-y-t1">
          <Fact label={t("roster.fPersona")} value={employee.persona} mono />
          <Fact label={t("roster.fWorkspace")} value={employee.workspace} mono />
          <Fact label={t("roster.fOwner")} value={employee.owner} />
          <Fact
            label={t("roster.fMode")}
            value={`${employee.mode.value} (${t(`roster.source.${employee.mode.source}`, { defaultValue: employee.mode.source })})`}
          />
          <Fact
            label={t("roster.fModel")}
            value={
              employee.model.pinned
                ? t("roster.modelPinned", { model: employee.model.pinned })
                : modelText(employee) || t("roster.modelNone")
            }
            mono
          />
          {employee.model.pinned && (
            <div className={V} data-testid="employee-model-resolved">
              {t("roster.fModelResolved")}:{" "}
              {employee.model.ok
                ? employee.model.model
                : t("roster.modelUnresolved", {
                    source: t(`roster.modelSource.${employee.model.source}`, {
                      defaultValue: employee.model.source,
                    }),
                  })}
            </div>
          )}
          {recommended.length > 0 && (
            <div className={V} data-testid="employee-recommended">
              {t("roster.recommended", { models: recommended.join(", ") })}
            </div>
          )}
          {employee.model.warnings.map((w, i) => (
            <div key={i} className="text-caption text-warnInk">
              {w}
            </div>
          ))}
          <Fact label={t("roster.fWorkHours")} value={hoursText} />
          <Fact
            label={t("roster.fBudget")}
            value={`${budgetText} · ${t("roster.budgetMeteredOnly")}`}
          />
          <Fact label={t("roster.fMemory")} value={employee.memory_namespace} mono />
          <Fact label={t("roster.fSkills")} value={employee.skills.value.join(", ")} />
          <Fact
            label={t("roster.fTools")}
            value={`${employee.tools.value.join(", ")} (${t(`roster.source.${employee.tools.source}`, { defaultValue: employee.tools.source })})`}
          />
        </div>
      </details>
    </div>
  );
}

export function EmployeeRosterView({
  onOpenInbox,
}: {
  onOpenInbox: (itemId: string) => void;
}) {
  const { t, i18n } = useTranslation();
  const ui = getWorkHomeUi(i18n.resolvedLanguage || i18n.language).employees;
  const [rows, setRows] = useState<Async<Employee[]>>(pending());
  const [openId, setOpenId] = useState<string | null>(null);
  const [detail, setDetail] = useState<Detail | null>(null);
  // History is a local reading route. It never selects an employee or opens a conversation.
  const projects=useProjectOverview();
  const projectView=useMemo(()=>projects.overview?deriveRailView(projects.overview):null,[projects.overview]);
  const [projectTeamsOpen,setProjectTeamsOpen]=useState(false);
  const [projectHistoryOpen,setProjectHistoryOpen]=useState(false);
  const [historicalProject,setHistoricalProject]=useState<{id:string;title:string}|null>(null);
  const historyReturn=useRef<{id:string;scroll:number}|null>(null);
  const historyEpoch=useRef(0),historyOwner=historyEpoch.current;
  useEffect(()=>{
    const clear=()=>{++historyEpoch.current;historyReturn.current=null;setHistoricalProject(null);setProjectTeamsOpen(false);setProjectHistoryOpen(false);};
    window.addEventListener(WALL_CHANGED,clear);window.addEventListener(ASSISTANT_CONTEXT_CHANGED,clear);
    return()=>{window.removeEventListener(WALL_CHANGED,clear);window.removeEventListener(ASSISTANT_CONTEXT_CHANGED,clear);};
  },[]);
  useLayoutEffect(()=>{
    if(historicalProject||!historyReturn.current)return;
    const target=Array.from(document.querySelectorAll<HTMLButtonElement>('[data-testid="project-history-open"]')).find(row=>row.dataset.projectId===historyReturn.current?.id);
    if(target){const scroll=target.closest<HTMLElement>(".page-scroll");if(scroll)scroll.scrollTop=historyReturn.current.scroll;target.focus({preventScroll:true});}
    else document.querySelector<HTMLElement>('[data-testid="project-history-summary"]')?.focus();
    historyReturn.current=null;
  },[historicalProject]);
  // R4 first slice: the empty state's create form (the only write control on this surface).
  const [newName, setNewName] = useState("");
  const [newPersona, setNewPersona] = useState("cowork");
  const [creating, setCreating] = useState(false);
  const [createNote, setCreateNote] = useState("");
  const [showCreate, setShowCreate] = useState(false);
  const createNameRef = useRef<HTMLInputElement>(null);
  const createOpenRef = useRef<HTMLButtonElement>(null);
  const createFocus = useRef(false);
  useLayoutEffect(() => {
    if (!createFocus.current) return;
    (showCreate ? createNameRef.current : createOpenRef.current)?.focus();
    createFocus.current = false;
  }, [showCreate]);

  const load = useCallback(() => {
    setRows((cur) => (cur.state === "ready" || cur.state === "empty" ? cur : pending()));
    // Archived employees are part of the roster's truth (归档 ≠ 删除): the row says so instead of
    // the record disappearing from a reader who came to check what happened to it.
    getEmployees(true)
      .then((list) => setRows({ state: list.length ? "ready" : "empty", data: list }))
      .catch(() =>
        setRows((cur) =>
          cur.state === "ready" || cur.state === "empty"
            ? cur
            : { state: "error", data: [] as Employee[] },
        ),
      );
  }, []);

  const loadDetail = useCallback((id: string) => {
    setDetail((cur) =>
      cur && cur.id === id && cur.state === "ready" ? cur : { id, state: "loading", data: null },
    );
    getEmployee(id)
      .then((d) =>
        setDetail({
          id,
          state: d.ok === false || !d.employee ? "error" : "ready",
          data: d.ok === false ? null : d,
        }),
      )
      .catch(() =>
        setDetail((cur) =>
          cur && cur.id === id && cur.state === "ready" ? cur : { id, state: "error", data: null },
        ),
      );
  }, []);

  // R4 first slice: the empty state's create form. One write control, one seam
  // (`POST /v1/employees` → the CLI's `EmployeeStore.create`); a refusal is shown as a sentence.
  const submitCreate = useCallback(async () => {
    const name = newName.trim();
    if (!name || creating) return;
    setCreating(true);
    setCreateNote("");
    try {
      const result = await createEmployee({ name, persona: newPersona });
      if (!result.ok) {
        setCreateNote(result.error || t("roster.createFailed"));
        return;
      }
      setNewName("");
      load();
    } catch {
      setCreateNote(t("roster.createFailed"));
    } finally {
      setCreating(false);
    }
  }, [newName, newPersona, creating, load, t]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (!openId) {
      setDetail(null);
      return;
    }
    loadDetail(openId);
  }, [openId, loadDetail]);

  // Expansion keeps the employee name and toggle in view without changing scroll.
  const list = rows.data ?? [];
  // Archived last: they are the roster's past, still readable, never its front door.
  const ordered = useMemo(
    () => [...list].sort((a, b) => Number(a.archived) - Number(b.archived)),
    [list],
  );
  if(historicalProject)return <ProjectDetailView selection={historicalProject} readOnly backLabel={t("projectNav.backEmployees")} onBack={()=>setHistoricalProject(null)}/>;
  return (
    <PageShell
      centered={rows.state === "empty" && !showCreate && !projectTeamsOpen}
      testId="employee-roster"
    >
      <PageTitle>{t("roster.title")}</PageTitle>
      <PageRefresh label={t("common.refresh")} onClick={() => {load(); if (openId) loadDetail(openId);}} testId="employee-roster-refresh" />
      <header className="work-home-header" data-testid="work-home-intro-employees">
        <div className="work-home-header-copy">
          <h2 className="work-home-title">{ui.heading}</h2>
          <p className="work-home-description">{ui.description}</p>
        </div>
        {rows.state === "empty" && !showCreate && (
          <div className="work-home-header-actions">
            <button
              type="button"
              ref={createOpenRef}
              className="work-home-cta"
              data-testid="employee-create-open"
              onClick={() => { createFocus.current = true; setShowCreate(true); }}
            >
              <Icon name="plus" size={14} />
              {ui.action}
            </button>
          </div>
        )}
      </header>

      {rows.state === "loading" && <AsyncNote kind="loading" testId="employee-roster-loading" />}
      {rows.state === "error" && (
        <AsyncNote
          kind="error"
          text={t("roster.loadFailed")}
          onRetry={load}
          testId="employee-roster-error"
        />
      )}
      {rows.state === "empty" && (
        <div data-testid="employee-roster-empty">
          {!showCreate && (
            <div className="work-home-empty-card">
              <div className="work-home-empty-copy">
                <h3 className="work-home-empty-title">{t("roster.emptyCardTitle")}</h3>
                <p className="work-home-empty-text">{t("roster.emptyCardBody")}</p>
              </div>
              <LineIllustration name="employee-team" className="work-home-empty-illustration" />
            </div>
          )}
          <form
            className="work-home-employee-form"
            data-testid="employee-create"
            hidden={!showCreate}
            onSubmit={(e) => { e.preventDefault(); void submitCreate(); }}
          >
            <h3 className="text-body font-medium text-ink">{t("roster.createTitle")}</h3>
            <div className="flex items-center gap-t2 mt-t2 flex-wrap">
              <input
                ref={createNameRef}
                className={INPUT}
                data-testid="employee-create-name"
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                placeholder={t("roster.createName")}
                aria-label={t("roster.createName")}
              />
              <select
                className={INPUT}
                data-testid="employee-create-persona"
                value={newPersona}
                onChange={(e) => setNewPersona(e.target.value)}
                aria-label={ui.role}
              >
                {(["cowork", "ops", "code"] as const).map((p) => <option key={p} value={p}>{ui.roles[p]}</option>)}
              </select>
            </div>
            <div className="work-home-form-actions mt-t3">
              <button
                className={BTN}
                data-testid="employee-create-submit"
                type="submit"
                disabled={creating || !newName.trim()}
              >
                {t("roster.createSubmit")}
              </button>
              <button className="work-home-text-button" type="button" disabled={creating} onClick={() => { createFocus.current = true; setShowCreate(false); }}>{t("common.cancel")}</button>
            </div>
            {createNote && (
              <p role="status" className="text-caption text-warnInk mt-t2 whitespace-pre-wrap"
                 data-testid="employee-create-note">{createNote}</p>
            )}
            <details className="subpage-disclosure mt-t3"><summary>{t("roster.setupHelp")}</summary>
              <p className="text-caption text-muted mt-t1">{t("roster.emptyHow")}</p>
              <pre className="mt-t2 text-caption font-mono whitespace-pre-wrap break-words bg-paper border border-line rounded-tok p-t2 text-muted">{t("roster.emptyCommand")}</pre>
              <p className="text-caption text-faint mt-t2">{t("roster.emptyWrite")}</p>
            </details>
          </form>
        </div>
      )}

      {rows.state === "ready" && (
        <div className="space-y-t2" data-testid="employee-roster-list">
          {ordered.map((e) => (
            <div key={e.id} className={CARD + " p-t3"}>
              <button
                className="w-full text-left"
                data-testid={`employee-row-${e.id}`}
                aria-expanded={openId === e.id}
                onClick={() => setOpenId(openId === e.id ? null : e.id)}
              >
                <div className="flex items-center gap-t2 flex-wrap">
                  <span className="text-body font-medium text-ink">{e.name || e.id}</span>
                  {/* **F-14（Owner 2026-09-27）**：角色词**只读载荷给的 `role_title`**（岗位库的 title）；
                      没有 ⇒ **空着**——**不回落 `role` slug**（`course-designer` 这类机器词不许上屏）。 */}
                  <span className="text-caption text-muted" data-testid={`employee-role-${e.id}`}>{e.role_title || ""}</span>
                  {e.archived && (
                    <span
                      className="text-caption px-t2 py-t1 rounded-pill border border-line text-faint"
                      data-testid={`employee-archived-${e.id}`}
                    >
                      {t("roster.archived")}
                    </span>
                  )}
                  {e.problems.length > 0 && (
                    <span
                      className="text-caption px-t2 py-t1 rounded-pill border border-warnInk/40 text-warnInk"
                      data-testid={`employee-row-problem-${e.id}`}
                    >
                      {t("roster.problems")}
                    </span>
                  )}
                  <span className="flex-1" />
                  <LiveDot state={e.liveness as "working" | "sleeping" | "idle"} />
                  <AttnBadge n={e.attention} />
                  <Icon
                    name={openId === e.id ? "chevronDown" : "chevronRight"}
                    size={15}
                    className="text-faint shrink-0"
                  />
                </div>
                <div className="text-caption text-muted mt-t1 font-mono">
                  {e.model.pinned
                    ? t("roster.modelPinned", { model: e.model.pinned })
                    : t("roster.modelFollows", { model: modelText(e) || t("roster.modelNone") })}
                </div>
              </button>
              {openId === e.id && (
                <div>
                  {detail && detail.id === e.id && (
                    <AsyncBlock
                      state={detail.state}
                      loadingText={t("common.loading")}
                      errorText={t("roster.detailFailed")}
                      onRetry={() => loadDetail(e.id)}
                      testId={`employee-detail-${e.id}`}
                    >
                      {detail.data ? (
                        <EmployeeDetailPanel detail={detail.data} onOpenInbox={onOpenInbox} />
                      ) : null}
                    </AsyncBlock>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
      <div className="mt-t5"><ProjectTeams state={projects.state} view={projectView} onRefresh={projects.reload}
        open={projectTeamsOpen} historyOpen={projectHistoryOpen} onOpenChange={setProjectTeamsOpen} onHistoryOpenChange={setProjectHistoryOpen}
        onOpenArchivedProject={(project,trigger)=>{
          // Re-check the current authoritative overview, rather than trusting an old row closure.
          if(historyEpoch.current!==historyOwner||!projectView?.projects.some(row=>row.archived&&row.id===project.id&&row.title===project.title))return;
          historyReturn.current={id:project.id,scroll:trigger.closest<HTMLElement>(".page-scroll")?.scrollTop||0};
          setHistoricalProject(project);
        }}/></div>
    </PageShell>
  );
}
