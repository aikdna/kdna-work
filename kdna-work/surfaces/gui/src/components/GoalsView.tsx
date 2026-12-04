import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  goalCancel,
  goalGet,
  goalPause,
  goalResume,
  goalsList,
  subagentCancel,
  subagentGet,
  subagentsList,
  GOALS_CHANGED,
  type GoalRecord,
  type GoalSummary,
  type SubagentRecord,
  type SubagentSummary,
} from "../api";
import { PageRefresh, PageShell, PageTitle } from "./PageShell";
import { AsyncBlock, AsyncNote, type AsyncState } from "./AsyncState";
import { BTN_COMPACT, BTN_COMPACT_DANGER, CARD } from "./kdna-ui";
import { LineIllustration } from "./LineIllustration";
import { getWorkHomeUi } from "../locales/workHomeUi";
import "./WorkHome.css";

// W10.2 task card — goals + subagents. The state shown here is the REAL store
// state (file-first GoalStore / SubagentStore over REST); polling keeps it
// live. Empty states are rendered honestly: an empty list is shown as empty,
// never masked by a stale cache. W10.3 adds the action surface: pause/resume/
// cancel — every click sends confirmed:true (a click IS the explicit
// confirmation), and cancel double-confirms in the UI because it is an
// irreversible terminal write. W10.4 adds the strategic-discipline telemetry:
// cost (token burn), waste_suspect, and the parking_lot (shelved-but-visible
// work with dwell time — an item that only enters becomes a dump).
//
// Design-token discipline (#3): sizes/spacing ride the M1 token utilities
// (text-body/text-caption, t1..t12, rounded-tok, duration-fast + ease-tok);
// CARD and the compact buttons come from kdna-ui (single source of truth —
// the local CARD/BTN duplicates this file carried are gone). No raw px and no
// raw color scales — designTokens.test.ts ratchets this file.

const GOAL_TERMINAL = new Set(["DONE", "EXHAUSTED", "CANCELLED"]);
const SUBAGENT_ACTIVE = new Set(["SPAWNED", "RUNNING"]);

function goalStateLabel(t: (key: string, options?: Record<string, unknown>) => string, state: string): string {
  return t(`goals.state.${state}`, { defaultValue: state });
}

// Async states ride the shared three-piece set (AsyncState.tsx): the first
// fetch shows loading, a failed first fetch shows an honest error with retry —
// never a fake empty. A later failed POLL keeps the last real data (sticky).
type Async<T> = { state: AsyncState; data: T };
const pending = <T,>(): Async<T> => ({ state: "loading", data: undefined as T });
// A detail fetch tagged with the row it belongs to, so poll-driven re-fetches
// never flash loading over already-loaded content, and one goal's detail can
// never render under another row.
type Detail<T> = { id: string; state: AsyncState; data: T | null };

// dwell time of a parked item, in human-readable units (minutes/hours/days).
function dwell(iso: string): string {
  const ms = Date.now() - Date.parse(iso);
  if (!Number.isFinite(ms) || ms < 0) return "0m";
  const mins = Math.floor(ms / 60000);
  if (mins < 60) return `${mins}m`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h`;
  return `${Math.floor(hours / 24)}d`;
}

function fmtTokens(tokens?: { input: number; output: number; cache_read: number; cache_write: number }): string {
  if (!tokens) return "0";
  const total = tokens.input + tokens.output + tokens.cache_read + tokens.cache_write;
  return String(total);
}

const shortDigest = (d: string | undefined | null): string =>
  d ? `${d.slice(0, 12)}…` : "";

function BudgetBar({ label, used, max }: { label: string; used: number; max: number }) {
  const pct = max > 0 ? Math.min(100, Math.round((used / max) * 100)) : 0;
  return (
    <div className="mt-t1">
      <div className="flex justify-between text-caption text-faint">
        <span>{label}</span>
        <span className="font-mono">
          {used}/{max}
        </span>
      </div>
      <div className="h-t2 rounded-tok bg-paper border border-line overflow-hidden">
        <div className="h-full bg-accent" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

function Badge({ text }: { text: string }) {
  return (
    <span className="text-caption px-t2 py-t1 rounded-tok border border-line bg-paper text-muted font-mono">
      {text}
    </span>
  );
}

// --------------------------------------------------------------------------- #
// goal detail (expanded)
// --------------------------------------------------------------------------- #

function GoalDetail({ goal }: { goal: GoalRecord }) {
  const { t } = useTranslation();
  const c = goal.contract || {};
  const steering = c.steering_judgment || {};
  return (
    <div className="mt-t3 border-t border-line pt-t3 space-y-t3">


      <div>
        <div className="text-caption text-faint mb-t1">{t("goals.contract")}</div>
        <div className="space-y-t1 text-caption text-muted">
          <div>
            <span className="text-faint">{t("goals.desiredEndState")}: </span>
            {c.desired_end_state || t("goals.none")}
          </div>
          <div>
            <span className="text-faint">{t("goals.verificationEvidence")}: </span>
            {c.verification_evidence || t("goals.none")}
          </div>
          {c.verification_command && (
            <div className="font-mono">
              <span className="text-faint">{t("goals.verificationCommand")}: </span>
              {c.verification_command}
            </div>
          )}
          {Array.isArray(c.inviolable_constraints) && c.inviolable_constraints.length > 0 && (
            <div>
              <span className="text-faint">{t("goals.constraints")}: </span>
              {c.inviolable_constraints.join(" · ")}
            </div>
          )}
          {Array.isArray(c.non_goals) && c.non_goals.length > 0 && (
            <div>
              <span className="text-faint">{t("goals.nonGoals")}: </span>
              {c.non_goals.join(" · ")}
            </div>
          )}
          {Array.isArray(c.acceptance_criteria) && c.acceptance_criteria.length > 0 && (
            <div className="font-mono">
              <span className="text-faint">{t("goals.acceptanceCriteria")}: </span>
              {c.acceptance_criteria.map((cr: any) => cr.id).join(", ")}
            </div>
          )}
          {c.allowed_scope && (
            <div>
              <span className="text-faint">{t("goals.scope")}: </span>
              {c.allowed_scope}
            </div>
          )}
          {c.iteration_strategy && (
            <div>
              <span className="text-faint">{t("goals.strategy")}: </span>
              {c.iteration_strategy}
            </div>
          )}
          {c.blocked_report && (
            <div>
              <span className="text-faint">{t("goals.blockedReport")}: </span>
              {c.blocked_report}
            </div>
          )}
        </div>
      </div>

      <details className="subpage-disclosure">
        <summary>{t("goals.budget")}</summary>
        <BudgetBar
          label={t("goals.rounds")}
          used={goal.usage?.rounds ?? 0}
          max={goal.budget?.max_rounds ?? 0}
        />
        <BudgetBar
          label={t("goals.toolCalls")}
          used={goal.usage?.tool_calls ?? 0}
          max={goal.budget?.max_tool_calls ?? 0}
        />
        <div className="mt-t1 flex items-center gap-t2 text-caption text-faint font-mono">
          <span>{t("goals.cost")}:</span>
          <span>
            {t("goals.tokens")} {fmtTokens(goal.usage?.tokens)}
          </span>
          {goal.blocked_improvement_attempts > 0 && (
            <span>
              {t("goals.blockedImprovements")}: {goal.blocked_improvement_attempts}
            </span>
          )}
        </div>
      </details>

      {((steering.assets || []).length > 0 || (steering.recommendations || []).length > 0) && (
        <div>
          <div className="text-caption text-faint mb-t1">{t("goals.steering")}</div>
          <div className="space-y-t1 text-caption text-muted">

      {(steering.assets || []).map((a: any, i: number) => (
              <div key={i} className="font-mono">
                {a.asset_id}
                {a.governs ? <span className="text-faint"> — {a.governs}</span> : null}
              </div>
            ))}
            {(steering.recommendations || []).length > 0 && (
              <div className="text-caption text-faint">
                {t("goals.steeringRecommendations")}:{" "}
                {(steering.recommendations || []).map((r: any) => r.asset_id).join(", ")}
                {steering.source ? ` (${t("goals.steeringSource")}: ${steering.source})` : ""}
              </div>
            )}
          </div>
        </div>
      )}

      {(goal.execution?.runs || []).length > 0 && (
        <div>
          <div className="text-caption text-faint mb-t1">{t("goals.executionRuns")}</div>
          <div className="space-y-t2">
            {(goal.execution?.runs || []).map((run, ri) => (
              <div key={ri} className="border border-line rounded-tok p-t2">
                <div className="flex items-center gap-t2 text-caption text-faint">
                  <span className="font-mono">{run.at}</span>
                  <Badge text={`${t("goals.outcome")}: ${goalStateLabel(t, run.outcome)}`} />
                </div>
                {run.subagents.map((s) => (
                  <div key={s.subagent_id} className="mt-t2 text-caption text-muted">
                    <div className="flex items-center gap-t2 flex-wrap">
                      <span className="font-mono">{s.subagent_id}</span>
                      <Badge text={goalStateLabel(t, s.state)} />
                      {s.verdict ? <Badge text={`${t("goals.verdict")}: ${goalStateLabel(t, s.verdict)}`} /> : null}
                      <span className="text-caption text-faint font-mono">
                        {t("goals.toolCalls")}: {s.tool_calls}
                      </span>
                    </div>
                    {s.compliance_assets.length > 0 && (
                      <div className="text-caption text-faint mt-t1">
                        {t("goals.complianceAssets")}:{" "}
                        {s.compliance_assets.map((a) => (
                          <span key={a.asset_id} className="font-mono">
                            {a.asset_id}
                            {a.digest ? ` [${shortDigest(a.digest)}]` : ""}{" "}
                          </span>
                        ))}
                      </div>
                    )}
                    {s.deviations.length > 0 ? (
                      <div className="mt-t1 space-y-t1">
                        {s.deviations.map((d, di) => (
                          <div key={di} className="text-caption">
                            <span className="text-faint">{t("goals.deviations")}: </span>
                            <span className="font-mono">{d.entry}</span>
                            {d.reason ? <span> — {d.reason}</span> : null}
                            {d.digest ? (
                              <span className="text-faint font-mono"> [{shortDigest(d.digest)}]</span>
                            ) : null}
                          </div>
                        ))}
                      </div>
                    ) : (
                      <div className="text-caption text-faint mt-t1">{t("goals.noDeviations")}</div>
                    )}
                  </div>
                ))}
                {run.verify && (
                  <div className="text-caption text-faint mt-t1 font-mono">
                    {t("goals.verify")}: exit_code={String(run.verify.exit_code)}
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {(goal.parking_lot || []).length > 0 && (
        <div>
          <div className="text-caption text-faint mb-t1">{t("goals.parkingLot")}</div>
          <div className="space-y-t1">
            {(goal.parking_lot || []).map((p) => (
              <div key={p.item_id} className="text-caption text-muted">
                <Badge text={goalStateLabel(t, p.status)} />{" "}
                <span className="font-mono">{p.item}</span>
                <span className="text-faint">
                  {" "}· {t("goals.dwell")} {dwell(p.parked_at)}
                </span>
                {p.status === "consumed" && p.destination && (
                  <span className="text-faint"> → {p.destination}</span>
                )}
                {p.status === "archived" && p.archived_at && (
                  <span className="text-faint"> · {t("goals.archived")}</span>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {!!goal.timeline?.length && <div>
        <div className="text-caption text-faint mb-t1">{t("goals.timeline")}</div>
        <div className="space-y-t1">
          {(goal.timeline || []).map((tl, i) => (
            <div key={i} className="text-caption text-muted">
              <span className="font-mono text-faint">{tl.at}</span>{" "}
              <Badge text={goalStateLabel(t, tl.phase)} /> {tl.note ? <span className="text-faint">{tl.note}</span> : null}
            </div>
          ))}
        </div>
      </div>}
    </div>
  );
}

// --------------------------------------------------------------------------- #
// subagent detail (expanded)
// --------------------------------------------------------------------------- #

function SubagentDetail({ sub }: { sub: SubagentRecord }) {
  const { t } = useTranslation();
  const [showReport, setShowReport] = useState(false);
  return (
    <div className="mt-t3 border-t border-line pt-t3 space-y-t2 text-caption text-muted">
      {sub.workspace_info && (
        <div className="text-caption">
          <span className="text-faint">{t("goals.workspace")}: </span>
          <Badge text={sub.workspace_info.isolation} />{" "}
          <span className="font-mono">{sub.workspace_info.path}</span>
          {sub.workspace_info.branch ? (
            <span className="text-faint font-mono"> ({sub.workspace_info.branch})</span>
          ) : null}
        </div>
      )}
      {sub.compliance_assets.length > 0 && (
        <div className="text-caption">
          <span className="text-faint">{t("goals.complianceAssets")}: </span>
          {sub.compliance_assets.map((a) => (
            <span key={a.asset_id} className="font-mono">
              {a.asset_id}
              {a.digest ? ` [${shortDigest(a.digest)}]` : ""}{" "}
            </span>
          ))}
        </div>
      )}
      {sub.deviations.length > 0 ? (
        <div className="space-y-t1">
          {sub.deviations.map((d, i) => (
            <div key={i} className="text-caption">
              <span className="text-faint">{t("goals.deviations")}: </span>
              <span className="font-mono">{d.entry}</span>
              {d.reason ? <span> — {d.reason}</span> : null}
              {d.digest ? (
                <span className="text-faint font-mono"> [{shortDigest(d.digest)}]</span>
              ) : null}
            </div>
          ))}
        </div>
      ) : (
        <div className="text-caption text-faint">{t("goals.noDeviations")}</div>
      )}
      {sub.verdict_reason && (
        <div className="text-caption">
          <span className="text-faint">{t("goals.verdict")}: </span>
          {sub.verdict_reason}
        </div>
      )}
      {sub.report && (
        <div>
          <button
            className="text-caption text-accent"
            onClick={() => setShowReport((v) => !v)}
          >
            {t("goals.report")} {showReport ? "−" : "+"}
          </button>
          {showReport && (
            <pre className="mt-t1 text-caption font-mono whitespace-pre-wrap break-words bg-paper border border-line rounded-tok p-t2 text-muted">
              {sub.report}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}

// --------------------------------------------------------------------------- #
// the view
// --------------------------------------------------------------------------- #

export function GoalsView({ sessionId, onOpenWork }: { sessionId?: string; onOpenWork?: () => void }) {
  // A new scope owns new async state; former requests cannot populate its rows.
  return <GoalWorkspaceView key={sessionId || "workspace"} sessionId={sessionId} onOpenWork={onOpenWork} />;
}

function GoalWorkspaceView({ sessionId, onOpenWork }: { sessionId?: string; onOpenWork?: () => void }) {
  const { t, i18n } = useTranslation();
  const ui = getWorkHomeUi(i18n.resolvedLanguage || i18n.language).goals;
  const [actionError, setActionError] = useState(false);
  const [actionPending, setActionPending] = useState(false);
  const [confirmCancel, setConfirmCancel] = useState<{ kind: "goal" | "subagent"; id: string } | null>(null);
  const [goals, setGoals] = useState<Async<GoalSummary[]>>(pending());
  const [subs, setSubs] = useState<Async<SubagentSummary[]>>(pending());
  const [openGoal, setOpenGoal] = useState<string | null>(null);
  const [goalDetail, setGoalDetail] = useState<Detail<GoalRecord> | null>(null);
  const [openSub, setOpenSub] = useState<string | null>(null);
  const [subDetail, setSubDetail] = useState<Detail<SubagentRecord> | null>(null);

  const loadGoals = useCallback(() => {
    setGoals((cur) => (cur.state === "ready" || cur.state === "empty" ? cur : pending()));
    goalsList(sessionId)
      .then((r) => setGoals({ state: r.length ? "ready" : "empty", data: r }))
      .catch(() =>
        setGoals((cur) =>
          cur.state === "ready" || cur.state === "empty" ? cur : { state: "error", data: [] },
        ),
      );
  }, [sessionId]);
  const loadSubs = useCallback(() => {
    setSubs((cur) => (cur.state === "ready" || cur.state === "empty" ? cur : pending()));
    subagentsList(sessionId)
      .then((r) => setSubs({ state: r.length ? "ready" : "empty", data: r }))
      .catch(() =>
        setSubs((cur) =>
          cur.state === "ready" || cur.state === "empty" ? cur : { state: "error", data: [] },
        ),
      );
  }, [sessionId]);
  const refresh = useCallback(() => {
    loadGoals();
    loadSubs();
  }, [loadGoals, loadSubs]);

  const loadGoalDetail = useCallback((id: string) => {
    setGoalDetail((cur) =>
      cur && cur.id === id && cur.state === "ready" ? cur : { id, state: "loading", data: null },
    );
    goalGet(id, sessionId)
      .then((d) => setGoalDetail({ id, state: "ready", data: d }))
      .catch(() =>
        setGoalDetail((cur) =>
          cur && cur.id === id && cur.state === "ready"
            ? cur
            : { id, state: "error", data: null },
        ),
      );
  }, [sessionId]);
  const loadSubDetail = useCallback((id: string) => {
    setSubDetail((cur) =>
      cur && cur.id === id && cur.state === "ready" ? cur : { id, state: "loading", data: null },
    );
    subagentGet(id, sessionId)
      .then((d) => setSubDetail({ id, state: "ready", data: d }))
      .catch(() =>
        setSubDetail((cur) =>
          cur && cur.id === id && cur.state === "ready"
            ? cur
            : { id, state: "error", data: null },
        ),
      );
  }, [sessionId]);

  // WS-incremental refresh (perf §9.8): goal writes broadcast data_changed → the
  // app re-dispatches GOALS_CHANGED; we refetch on that event instead of a fixed
  // 5s poll. Local mutations (pause/resume/cancel below) refetch synchronously.
  useEffect(() => {
    refresh();
    const onGoalsChanged = () => refresh();
    window.addEventListener(GOALS_CHANGED, onGoalsChanged);
    return () => window.removeEventListener(GOALS_CHANGED, onGoalsChanged);
  }, [refresh]);

  useEffect(() => {
    if (!openGoal) {
      setGoalDetail(null);
      return;
    }
    loadGoalDetail(openGoal);
  }, [openGoal, goals, loadGoalDetail]);

  useEffect(() => {
    if (!openSub) {
      setSubDetail(null);
      return;
    }
    loadSubDetail(openSub);
  }, [openSub, subs, loadSubDetail]);

  // W10.3 action surface. Every call carries confirmed:true server-side; the
  // click is the explicit confirmation. Cancel double-confirms inline — an
  // irreversible terminal write is never a single casual click or blocking alert.
  const act = (operation: () => Promise<unknown>) => {
    if (actionPending) return;
    setActionPending(true);
    setActionError(false);
    void operation().then(refresh).catch(() => setActionError(true)).finally(() => setActionPending(false));
  };
  const onPause = (goalId: string) => {
    setConfirmCancel(null);
    act(() => goalPause(goalId, sessionId));
  };
  const onResume = (goalId: string) => {
    setConfirmCancel(null);
    act(() => goalResume(goalId, sessionId));
  };
  const onConfirmCancelGoal = (goalId: string) => {
    setConfirmCancel(null);
    act(() => goalCancel(goalId, t("goals.cancelReasonUi"), sessionId));
  };
  const onConfirmCancelSub = (subagentId: string) => {
    setConfirmCancel(null);
    act(() => subagentCancel(subagentId, t("goals.cancelReasonUi"), sessionId));
  };

  const goalsData = goals.data ?? [];
  const subsData = subs.data ?? [];
  const allEmpty = goals.state === "empty" && subs.state === "empty";

  // W10.5 adoption rate: of all recommendations offered across goals, how many
  // were actually bound (交集口径 — 随便绑了别的不算采纳).
  const offered = goalsData.reduce((n, g) => n + (g.recommended_count || 0), 0);
  const adopted = goalsData.reduce((n, g) => n + (g.adopted_count || 0), 0);
  const adoptionPct = offered > 0 ? Math.round((adopted / offered) * 100) : null;

  return (
    <PageShell centered={allEmpty}>
      <PageTitle>{t("shell.goals")}</PageTitle>
      <PageRefresh
        label={t("common.refresh")}
        onClick={refresh}
        disabled={goals.state === "loading" && subs.state === "loading"}
        testId="goals-refresh"
      />
      <header className="work-home-header" data-testid="work-home-intro-goals">
        <div className="work-home-header-copy">
          <h2 className="work-home-title">{ui.heading}</h2>
          <p className="work-home-description">{ui.description}</p>
        </div>
        {allEmpty && onOpenWork && (
          <div className="work-home-header-actions">
            <button type="button" className="work-home-cta" data-testid="goals-open-work" onClick={onOpenWork}>
              {ui.action}
            </button>
          </div>
        )}
      </header>
      {actionError && <AsyncNote kind="error" testId="goals-action-error" />}

      {offered > 0 && (
        <div className="mb-t4 text-caption text-muted font-mono">
          {t("goals.adoptionRate")}: {adopted}/{offered} ({adoptionPct}%)
        </div>
      )}

      {allEmpty ? (
        <div className="work-home-empty-card" data-testid="goals-empty-all">
          <div className="work-home-empty-copy">
            <h3 className="work-home-empty-title">{t("goals.emptyTitle")}</h3>
            <p className="work-home-empty-text">{t("goals.emptyHelp")}</p>
          </div>
          <LineIllustration name="goal-path" className="work-home-empty-illustration" />
        </div>
      ) : (
        <div className="space-y-t6">
          <section>
            <h3 className="text-caption text-faint mb-t2">{t("goals.goalsSection")}</h3>
            {goals.state === "loading" && (
              <AsyncNote kind="loading" testId="goals-loading-goals" />
            )}
            {goals.state === "error" && (
              <AsyncNote kind="error" onRetry={loadGoals} testId="goals-error-goals" />
            )}
            {goals.state === "empty" && (
              <div className={CARD + " p-t4 text-body text-muted"} data-testid="goals-empty-goals">
                {t("goals.emptyGoals")}
              </div>
            )}
            {goals.state === "ready" && (
              <div className="space-y-t2">
                {goalsData.map((g) => (
                  <div key={g.goal_id} className={CARD + " p-t4"}>
                    <button
                      className="w-full text-left"
                      onClick={() => setOpenGoal(openGoal === g.goal_id ? null : g.goal_id)}
                    >
                      <div className="flex items-center gap-t2 flex-wrap">
                        <span className="text-body font-medium text-ink">
                          {g.title || g.goal_id}
                        </span>
                        <Badge text={goalStateLabel(t, g.state)} />
                        {g.paused ? <Badge text={t("goals.paused")} /> : null}
                        {g.waste_suspect ? <Badge text={t("goals.wasteSuspect")} /> : null}
                        {g.parked_count > 0 ? (
                          <Badge text={`${t("goals.parkingLot")}: ${g.parked_count}`} />
                        ) : null}
                        {g.recommended_count > 0 && (
                          <span className="text-caption text-faint font-mono">
                            {t("goals.recommendation")}: {g.adopted_count}/{g.recommended_count}
                          </span>
                        )}
                        <span className="text-caption text-faint font-mono">
                          {t("goals.iteration")}: {g.iteration}
                        </span>
                      </div>
                    </button>
                    {!GOAL_TERMINAL.has(g.state) && (
                      confirmCancel?.kind === "goal" && confirmCancel.id === g.goal_id ? (
                        <div className="work-home-inline-confirm" role="alertdialog" data-testid={`goal-cancel-confirm-${g.goal_id}`}>
                          <p>{t("goals.confirmCancelGoal")}</p>
                          <div className="work-home-inline-confirm-actions">
                            <button
                              type="button"
                              className={BTN_COMPACT_DANGER}
                              data-testid={`goal-cancel-confirm-yes-${g.goal_id}`}
                              disabled={actionPending}
                              onClick={() => onConfirmCancelGoal(g.goal_id)}
                            >
                              {t("goals.confirmCancelAction")}
                            </button>
                            <button
                              type="button"
                              className={BTN_COMPACT}
                              data-testid={`goal-cancel-confirm-no-${g.goal_id}`}
                              disabled={actionPending}
                              onClick={() => setConfirmCancel(null)}
                            >
                              {t("goals.keepRunning")}
                            </button>
                          </div>
                        </div>
                      ) : (
                        <div className="flex items-center gap-t2 mt-t2">
                          {g.paused ? (
                            <button className={BTN_COMPACT} disabled={actionPending} onClick={() => onResume(g.goal_id)}>
                              {t("goals.resume")}
                            </button>
                          ) : (
                            <button className={BTN_COMPACT} disabled={actionPending} onClick={() => onPause(g.goal_id)}>
                              {t("goals.pause")}
                            </button>
                          )}
                          <button
                            className={BTN_COMPACT_DANGER}
                            disabled={actionPending}
                            onClick={() => setConfirmCancel({ kind: "goal", id: g.goal_id })}
                          >
                            {t("goals.cancel")}
                          </button>
                        </div>
                      )
                    )}
                    {openGoal === g.goal_id && goalDetail && goalDetail.id === g.goal_id && (
                      <AsyncBlock
                        state={goalDetail.state}
                        onRetry={() => loadGoalDetail(g.goal_id)}
                        testId={`goal-detail-${g.goal_id}`}
                      >
                        {goalDetail.data ? <GoalDetail goal={goalDetail.data} /> : null}
                      </AsyncBlock>
                    )}
                  </div>
                ))}
              </div>
            )}
          </section>

          <section>
            <h3 className="text-caption text-faint mb-t2">{t("goals.subagentsSection")}</h3>
            {subs.state === "loading" && (
              <AsyncNote kind="loading" testId="goals-loading-subagents" />
            )}
            {subs.state === "error" && (
              <AsyncNote kind="error" onRetry={loadSubs} testId="goals-error-subagents" />
            )}
            {subs.state === "empty" && (
              <div className={CARD + " p-t4 text-body text-muted"} data-testid="goals-empty-subagents">
                {t("goals.emptySubagents")}
              </div>
            )}
            {subs.state === "ready" && (
              <div className="space-y-t2">
                {subsData.map((s) => (
                  <div key={s.subagent_id} className={CARD + " p-t4"}>
                    <button
                      className="w-full text-left"
                      onClick={() => setOpenSub(openSub === s.subagent_id ? null : s.subagent_id)}
                    >
                      <div className="flex items-center gap-t2 flex-wrap">
                        <span className="font-mono text-caption text-ink">{s.subagent_id}</span>
                        <Badge
                          text={s.kind === "explore" ? t("goals.kindExplore") : t("goals.kindTask")}
                        />
                        <Badge text={goalStateLabel(t, s.state)} />
                        {s.verdict ? <Badge text={`${t("goals.verdict")}: ${goalStateLabel(t, s.verdict)}`} /> : null}
                        {s.model ? (
                          <span className="text-caption text-faint font-mono">
                            {t("goals.model")}: {s.model}
                          </span>
                        ) : null}
                        {s.goal_id ? (
                          <span className="text-caption text-faint font-mono">
                            {t("goals.goalLink")}: {s.goal_id}
                          </span>
                        ) : null}
                      </div>
                      {s.budget && (
                        <BudgetBar
                          label={t("goals.toolCalls")}
                          used={s.tool_calls}
                          max={s.budget.max_tool_calls}
                        />
                      )}
                    </button>
                    {SUBAGENT_ACTIVE.has(s.state) && (
                      confirmCancel?.kind === "subagent" && confirmCancel.id === s.subagent_id ? (
                        <div className="work-home-inline-confirm" role="alertdialog" data-testid={`subagent-cancel-confirm-${s.subagent_id}`}>
                          <p>{t("goals.confirmCancelSubagent")}</p>
                          <div className="work-home-inline-confirm-actions">
                            <button
                              type="button"
                              className={BTN_COMPACT_DANGER}
                              data-testid={`subagent-cancel-confirm-yes-${s.subagent_id}`}
                              disabled={actionPending}
                              onClick={() => onConfirmCancelSub(s.subagent_id)}
                            >
                              {t("goals.confirmCancelAction")}
                            </button>
                            <button
                              type="button"
                              className={BTN_COMPACT}
                              data-testid={`subagent-cancel-confirm-no-${s.subagent_id}`}
                              disabled={actionPending}
                              onClick={() => setConfirmCancel(null)}
                            >
                              {t("goals.keepRunning")}
                            </button>
                          </div>
                        </div>
                      ) : (
                        <div className="flex items-center gap-t2 mt-t2">
                          <button
                            className={BTN_COMPACT_DANGER}
                            disabled={actionPending}
                            onClick={() => setConfirmCancel({ kind: "subagent", id: s.subagent_id })}
                          >
                            {t("goals.cancel")}
                          </button>
                        </div>
                      )
                    )}
                    {openSub === s.subagent_id && subDetail && subDetail.id === s.subagent_id && (
                      <AsyncBlock
                        state={subDetail.state}
                        onRetry={() => loadSubDetail(s.subagent_id)}
                        testId={`sub-detail-${s.subagent_id}`}
                      >
                        {subDetail.data ? <SubagentDetail sub={subDetail.data} /> : null}
                      </AsyncBlock>
                    )}
                  </div>
                ))}
              </div>
            )}
          </section>
        </div>
      )}
    </PageShell>
  );
}
