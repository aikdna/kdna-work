import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  cancelTask,
  DEFAULT_PRODUCT_CAPABILITIES,
  getTasks,
  TASKS_CHANGED, WALL_CHANGED,
  takeoverTask,
  type CompanionEdgeCapability,
  type LibraryAssetEntry,
  type LibraryReadSelection,
  type TaskActionResult,
  type DispatchedTask,
  type TasksSnapshot,
} from "../api";
import {
  cancelMobileJudgmentAuthorization,
  getPendingMobileJudgmentAuthorizations,
  type MobileJudgmentAuthorization,
} from "../api/protectedTask";
import { Icon } from "./Icon";
import { PanelHead } from "./IntegrationsView";
import { PageShell, PageRefresh } from "./PageShell";
import { AsyncNote, type AsyncState } from "./AsyncState";
import { CARD } from "./kdna-ui";
import { TaskCreatePanel } from "./TaskCreatePanel";
import { TaskDetailView } from "./TaskDetailView";
import { MobilePairingPanel } from "./MobilePairingPanel";
import { KdnaReaderHost } from "./KdnaEmbeddedReader";
import { protectedEntry } from "./KdnaPersonalCopy";
import { isApprovalDenied, isBindingFailure, pendingTaskLabel, taskFailureCode } from "./taskPresentation";

// Remote work inbox: requests originate on a phone/channel; desktop reviews and continues them.

type Async<T> = { state: AsyncState; data: T };
const pending = <T,>(): Async<T> => ({ state: "loading", data: undefined as T });

//: The states a task can no longer leave. The two actions that can end a live task are hidden
//: once it has an outcome, because "take over a finished task" is not a thing.
const TERMINAL: ReadonlySet<string> = new Set(["answered", "failed", "taken_over", "cancelled"]);

const CHIP = "text-caption px-t2 py-t1 rounded-pill border";
const STATE_CHIP: Record<string, string> = {
  queued: "border-line text-muted",
  running: "border-accent text-accent bg-accentSoft",
  answered: "border-line text-muted",
  failed: "border-danger/40 text-danger",
  taken_over: "border-line text-ink",
  cancelled: "border-line text-faint",
};
const BTN =
  "text-caption px-t2 py-t1 rounded-tok border border-line text-muted hover:text-ink hover:border-lineStrong disabled:opacity-40 disabled:hover:text-muted disabled:hover:border-line";

function relTime(t: (k: string, o?: Record<string, unknown>) => string, iso?: string): string {
  if (!iso) return "";
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return "";
  const secs = Math.max(0, Math.floor((Date.now() - ms) / 1000));
  if (secs < 90) return t("common.relJustNow");
  const mins = Math.floor(secs / 60);
  if (mins < 60) return t("common.relMinsAgo", { count: mins });
  const hrs = Math.floor(mins / 60);
  if (hrs < 48) return t("common.relHoursAgo", { count: hrs });
  return t("common.relDaysAgo", { count: Math.floor(hrs / 24) });
}

export function sourceLabel(
  t: (k: string, o?: Record<string, unknown>) => string,
  task: DispatchedTask,
): string {
  if (task.source !== "mobile") return t("tasks.sourceDesktop");
  const name = task.source_label || task.device_name;
  return name ? t("tasks.sourceMobile", { name }) : t("tasks.sourceMobileUnknown");
}

export function stateLabel(
  t: (k: string, o?: Record<string, unknown>) => string,
  state: string,
): string {
  return t(`tasks.state.${state}`, { defaultValue: state });
}

// One dispatched task: where it came from, when, where it stands, and what can still be done.
function TaskRow({
  task,
  busy,
  actionError,
  onOpen,
  onDetail,
  onTakeover,
  onCancel,
}: {
  task: DispatchedTask;
  busy: string;
  actionError: string;
  onOpen: (task: DispatchedTask) => void;
  onDetail: (task: DispatchedTask) => void;
  onTakeover: (task: DispatchedTask) => void;
  onCancel: (task: DispatchedTask) => void;
}) {
  const { t } = useTranslation();
  const done = TERMINAL.has(task.state);
  const approvalDenied = isApprovalDenied(task);
  const replyWithRefusal = task.state === "answered" && task.file_operation_denied === true;
  const waiting = pendingTaskLabel(task);
  const working = busy === task.task_id;
  // "Continue" is the ordinary way to open a conversation. A task whose run never got a working
  // directory has no thread to open, and the button says so instead of opening a blank session.
  const special = task.session_navigation === "task";
  const openable = task.session_navigation !== "unavailable" && (special || (!!task.session_id && task.state !== "cancelled"));
  return (
    <div
      className={CARD + " p-t3 space-y-t2"}
      data-testid={`task-row-${task.task_id}`}
      data-task-state={task.state}
      data-task-source={task.source}
    >
      <div className="text-body text-ink break-words" data-testid={`task-text-${task.task_id}`}>
        {task.text}
      </div>
      <div className="flex items-center gap-t2 flex-wrap">
        <span
          className={CHIP + " border-line text-muted inline-flex items-center gap-t1"}
          data-testid={`task-source-${task.task_id}`}
          data-task-source={task.source}
        >
          <Icon name={task.source === "mobile" ? "phone" : "diamond"} size={12} />
          {sourceLabel(t, task)}
        </span>
        <span
          className={CHIP + " " + (STATE_CHIP[task.state] || "border-line text-muted")}
          data-testid={`task-state-${task.task_id}`}
        >
          {approvalDenied ? t("tasks.approvalDeniedStatus") : replyWithRefusal ? t("tasks.repliedStatus")
            : waiting ? t(waiting) : stateLabel(t, task.state)}
        </span>
        <span
          className="text-caption text-faint"
          data-testid={`task-time-${task.task_id}`}
          title={task.created_at}
        >
          {relTime(t, task.created_at)}
        </span>
        <span className="flex-1" />
        <button
          className={BTN}
          data-testid={`task-detail-${task.task_id}`}
          title={t("tasks.detailOpenHint")}
          onClick={() => onDetail(task)}
        >
          {t("tasks.detailOpen")}
        </button>
        <button
          className={BTN}
          data-testid={`task-open-${task.task_id}`}
          disabled={!openable}
          title={openable ? t(special ? "superAssistant.taskReadOnly" : "tasks.openHint")
            : t(task.state === "cancelled" && task.session_id ? "tasks.openStopped" : "tasks.openUnavailable")}
          onClick={() => openable && onOpen(task)}
        >
          {t(special ? "superAssistant.taskDetail" : "tasks.open")}
        </button>
        {!done && (
          <>
            <button
              className={BTN}
              data-testid={`task-takeover-${task.task_id}`}
              disabled={working}
              title={t("tasks.takeoverHint")}
              onClick={() => onTakeover(task)}
            >
              {t("tasks.takeover")}
            </button>
            <button
              className={BTN}
              data-testid={`task-cancel-${task.task_id}`}
              disabled={working}
              title={t("tasks.cancelHint")}
              onClick={() => onCancel(task)}
            >
              {t("tasks.cancel")}
            </button>
          </>
        )}
      </div>
      {task.assistant_task && <p className="text-caption text-muted">{task.assistant_task.assistant_name} · {t("superAssistant.phoneRecipient", { device: task.assistant_task.recipient_name })}</p>}

      {!approvalDenied && task.result && (
        <div className="text-caption text-muted break-words" data-testid={`task-result-${task.task_id}`}>
          {t(replyWithRefusal ? "tasks.reply" : "tasks.result")}: {task.result}
        </div>
      )}
      {replyWithRefusal && <p className="text-caption text-muted">{t("tasks.replyFileOperationDenied")}</p>}
      {approvalDenied ? (
        <p className="text-caption text-muted break-words" data-testid={`task-error-${task.task_id}`}>
          {t("tasks.approvalDeniedDetail")}
        </p>
      ) : task.error && (
        <div className="text-caption text-danger break-words" data-testid={`task-error-${task.task_id}`}>
          {isBindingFailure(task) ? (
            <>
              <div data-testid={`task-error-summary-${task.task_id}`}>
                {t("tasks.detailBindingFailure")}
                {taskFailureCode(task) ? (
                  <> · <code data-testid={`task-error-code-${task.task_id}`}>{taskFailureCode(task)}</code></>
                ) : null}
              </div>
              <details className="text-muted" data-testid={`task-error-raw-${task.task_id}`}>
                <summary>{t("tasks.technicalInfo")}</summary>
                {task.failure_kind && <div>{task.failure_kind}</div>}
                <div className="break-all">{task.error}</div>
              </details>
            </>
          ) : (
            <>
              {t("tasks.failure")}: {task.error}
              {task.failure_kind ? ` (${task.failure_kind})` : ""}
            </>
          )}
        </div>
      )}
      {working && (
        <div className="text-caption text-faint" data-testid={`task-busy-${task.task_id}`}>
          {t("tasks.working")}
        </div>
      )}
      {actionError && (
        <div className="text-caption text-danger" data-testid={`task-action-error-${task.task_id}`}>
          {actionError}
        </div>
      )}
    </div>
  );
}

export function TasksView({
  onOpenSession,
  onOpenInbox,
  onOpenChannels,
  onOpenAccount,
  phoneDevices,
  allowProtected = false,
  activeModel,
  companionEdge = DEFAULT_PRODUCT_CAPABILITIES.companion_edge,
  cloudIdentityEnabled = DEFAULT_PRODUCT_CAPABILITIES.cloud_identity.enabled,
}: {
  onOpenSession: (task: DispatchedTask) => void;
  onOpenInbox?: (itemId: string) => void;
  onOpenChannels?: () => void;
  onOpenAccount?: () => void;
  phoneDevices?: React.ReactNode;
  allowProtected?: boolean;
  activeModel?: string;
  companionEdge?: CompanionEdgeCapability;
  cloudIdentityEnabled?: boolean;
}) {
  const { t, i18n } = useTranslation();
  const [snap, setSnap] = useState<Async<TasksSnapshot>>(pending());
  const [busy, setBusy] = useState("");
  const [refreshFailed, setRefreshFailed] = useState(false);
  const [actionError, setActionError] = useState<{ id: string; message: string }>({
    id: "",
    message: "",
  });
  // F3-2: the explicit creation panel and the task detail are separate views;
  // neither is part of the phone hub's default first screen.
  const [creating, setCreating] = useState<{ mode: "desktop" } | { mode: "phone"; epoch: number } | null>(null);
  const [detailId, setDetailId] = useState("");
  const [body, setBody] = useState<{ entry: LibraryAssetEntry; selection?: LibraryReadSelection } | null>(null);
  const [createdNote, setCreatedNote] = useState("");
  const [phoneAuthorizations, setPhoneAuthorizations] = useState<MobileJudgmentAuthorization[]>([]);
  const [phoneReadFailed, setPhoneReadFailed] = useState(false);
  const [phoneCancelError, setPhoneCancelError] = useState("");
  const [phoneCancelling, setPhoneCancelling] = useState("");
  const generation = useRef(0), read = useRef(0), active = useRef(true);
  const showPhoneAuthorization = allowProtected && companionEdge.state === "ready" && companionEdge.edge_mode === "sealed";
  const createMode = creating?.mode === "phone" && !showPhoneAuthorization ? null : creating?.mode;

  const load = useCallback(() => {
    if (!active.current) return; const epoch = generation.current, request = ++read.current;
    const valid = () => active.current && epoch === generation.current && request === read.current;
    setSnap((cur) => (cur.state === "ready" || cur.state === "empty" ? cur : pending()));
    getTasks()
      .then((data) => { if (valid()) { setSnap({ state: data.tasks.length ? "ready" : "empty", data }); setRefreshFailed(false); } })
      .catch(() => { if (valid()) { setRefreshFailed(true); setSnap((cur) =>
          cur.state === "ready" || cur.state === "empty"
            ? cur
            : { state: "error", data: { tasks: [], counts: {}, pending: [], running: [] } },
        ); } });
    if (showPhoneAuthorization) {
      getPendingMobileJudgmentAuthorizations()
        .then(authorizations => {
          if (!valid()) return;
          setPhoneAuthorizations(authorizations);
          setPhoneReadFailed(false);
        })
        .catch(() => { if (valid()) setPhoneReadFailed(true); });
    }
  }, [showPhoneAuthorization]);

  useEffect(() => {
    active.current = true; generation.current++; load();
    const onChanged = () => load();
    window.addEventListener(TASKS_CHANGED, onChanged);
    // The home broadcasts when a task is accepted, ends, or is projected -- but a *live* turn
    // moves queued → running → answered without an event of its own, so the surface also re-reads
    // on a slow interval. Four seconds, the same cadence the browser tab uses for its own
    // server-owned state.
    const timer = window.setInterval(load, 4000);
    const clear = () => {
      generation.current++; setBusy(""); setRefreshFailed(false);
      setSnap({state:"error",data:{tasks:[],counts:{},pending:[],running:[]}});
      setActionError({id:"",message:""});
      setCreatedNote("");
      setCreating(null); setPhoneAuthorizations([]); setPhoneReadFailed(false);
      setPhoneCancelError(""); setPhoneCancelling("");
      setDetailId(""); setBody(null);
    };
    window.addEventListener(WALL_CHANGED, clear);
    return () => {
      active.current = false; generation.current++; window.removeEventListener(WALL_CHANGED, clear);
      window.removeEventListener(TASKS_CHANGED, onChanged);
      window.clearInterval(timer);
    };
  }, [load]);

  const counts = snap.data?.counts ?? {};
  const live = (counts.queued ?? 0) + (counts.running ?? 0);
  const rows = useMemo(() => snap.data?.tasks ?? [], [snap.data]);

  const cancelPhoneAuthorization = async (permitId: string) => {
    if (phoneCancelling) return;
    const epoch = generation.current;
    setPhoneCancelling(permitId);
    setPhoneCancelError("");
    setCreatedNote("");
    try {
      const cancelled = await cancelMobileJudgmentAuthorization(permitId);
      if (active.current && epoch === generation.current) {
        setPhoneAuthorizations(current => current.filter(entry => entry.permit_id !== permitId));
        if (!cancelled) setCreatedNote(t("tasks.phoneAuthorization.noLongerPending"));
      }
    } catch {
      if (active.current && epoch === generation.current) setPhoneCancelError(permitId);
    } finally {
      if (active.current && epoch === generation.current) {
        setPhoneCancelling("");
        load();
      }
    }
  };

  const act = async (task: DispatchedTask, kind: "takeover" | "cancel") => {
    if (!active.current) return; const epoch = generation.current;
    setBusy(task.task_id);
    setActionError({ id: "", message: "" });
    const result: TaskActionResult = await (
      kind === "takeover" ? takeoverTask : cancelTask
    )(task.task_id).catch(() => ({ ok: false, error: t("tasks.actionFailed") }));
    if (!active.current || epoch !== generation.current) return;
    setBusy("");
    if (!result.ok) {
      setActionError({ id: task.task_id, message: `${result.code || "error"}: ${result.error || ""}` });
    } else if (result.changed === false) {
      // The task already had an outcome -- the state is the answer, and it is shown above.
      setActionError({ id: task.task_id, message: t("tasks.alreadySettled") });
    }
    load();
  };

  // A task's real reader performs fresh catalog/exact reads; the detail page never
  // passes stored content into it.
  if (body) {
    const isProt = protectedEntry(body.entry);
    return (
      <PageShell testId="tasks-surface">
        <KdnaReaderHost
          tabId={`task-read-${body.entry.asset_id}@${body.entry.version}`}
          active
          descriptor={
            isProt
              ? { kind: "library-protected", entry: body.entry }
              : { kind: "library-public", entry: body.entry }
          }
          initialEntry={body.selection?.judgment_ids?.[0] && body.selection.judgment_ids[0] !== "*" ? "judgment" : "asset"}
          initialJudgmentId={
            body.selection?.judgment_ids?.[0] && body.selection.judgment_ids[0] !== "*"
              ? body.selection.judgment_ids[0]
              : null
          }
          onBack={() => setBody(null)}
        />
      </PageShell>
    );
  }
  if (detailId) {
    return (
      <PageShell testId="tasks-surface">
        <TaskDetailView
          key={detailId}
          taskId={detailId}
          onBack={() => setDetailId("")}
          onOpenBody={(entry, selection) => setBody({ entry, selection })}
          onOpenInbox={onOpenInbox}
          onStop={(task) => act(task, "cancel")}
          stopping={busy === detailId}
          actionError={actionError.id === detailId ? actionError.message : ""}
        />
      </PageShell>
    );
  }

  return (
    <PageShell testId="tasks-surface">
      <div className="flex items-start justify-between gap-4">
        <PanelHead title={t("tasks.title")} sub={t("tasks.sub")} />
        <div className="flex items-center gap-t2">
          {!createMode && (
            <button className={BTN} data-testid="tasks-create-open"
              onClick={() => { setCreating({ mode: "desktop" }); setCreatedNote(""); }}>
              {t("tasks.createOpen")}
            </button>
          )}
          {!createMode && showPhoneAuthorization && (
            <button className={BTN} data-testid="tasks-phone-create-open"
              onClick={() => { setCreating({ mode: "phone", epoch: generation.current }); setCreatedNote(""); }}>
              {t("tasks.phoneAuthorization.open")}
            </button>
          )}
          <PageRefresh label={t("tasks.refreshTasks")} onClick={load} testId="tasks-refresh" />
        </div>
      </div>

      {createMode ? (
        <TaskCreatePanel
          key={createMode}
          maxJudgmentIds={snap.data?.max_judgment_ids ?? 1}
          defaultWorkspace={snap.data?.desktop_workspace}
          allowProtected={allowProtected}
          targetModel={createMode === "desktop" ? activeModel : undefined}
          onCancel={() => setCreating(null)}
          onCreated={() => {
            setCreating(null);
            setCreatedNote(t("tasks.createSent"));
            load();
          }}
          onPhoneAuthorized={createMode === "phone" ? authorization => {
            if (creating?.mode !== "phone" || !active.current || creating.epoch !== generation.current) return;
            setCreating(null);
            setPhoneAuthorizations(current => [authorization, ...current.filter(item => item.permit_id !== authorization.permit_id)]);
            load();
          } : undefined}
        />
      ) : (
        <>
          <section className="remote-connections" aria-label={t("tasks.connections")}>
            {companionEdge.state === "ready" && phoneDevices && (
              <div>
                {phoneDevices}
                <div className="mt-4">
                  <MobilePairingPanel
                    onOpenAccountSettings={cloudIdentityEnabled ? onOpenAccount : undefined}
                    cloudIdentityEnabled={cloudIdentityEnabled}
                    edgeModeHint={companionEdge.edge_mode}
                  />
                </div>
              </div>
            )}
            {onOpenChannels && <div><div><h2>{t("tasks.channelTitle")}</h2><p>{t("tasks.channelHelp")}</p></div><button className={BTN} onClick={onOpenChannels} data-testid="remote-channels">
              {t("tasks.channels")}
            </button></div>}
          </section>
          {createdNote && (
            <p className="text-caption text-muted" data-testid="tasks-created-note" role="status">{createdNote}</p>
          )}
          {showPhoneAuthorization && (phoneAuthorizations.length > 0 || phoneReadFailed) && (
            <section className="mb-t4 space-y-t2" aria-label={t("tasks.phoneAuthorization.pending")}>
              <h2 className="text-body font-semibold">{t("tasks.phoneAuthorization.pending")}</h2>
              {phoneReadFailed && <AsyncNote kind="error" text={t("tasks.phoneAuthorization.statusUnavailable")} onRetry={load} />}
              {phoneAuthorizations.map(authorization => {
                const expires = new Date(authorization.expires_at);
                const validTime = Number.isFinite(expires.getTime());
                const time = validTime ? expires.toLocaleTimeString(i18n.language, { hour: "numeric", minute: "2-digit" }) : "";
                return (
                  <div key={authorization.permit_id} className={CARD + " p-t3 space-y-t2"} data-testid="tasks-phone-authorization">
                    <div className="flex flex-wrap items-center gap-t2 text-caption text-muted">
                      <span>{authorization.device_name || authorization.device_id}</span>
                      {validTime && <time dateTime={authorization.expires_at}>{t("tasks.phoneAuthorization.expires", { time })}</time>}
                      <button type="button" className={BTN} disabled={!!phoneCancelling}
                        onClick={() => void cancelPhoneAuthorization(authorization.permit_id)}>
                        {t(phoneCancelling === authorization.permit_id ? "tasks.phoneAuthorization.cancelling" : "tasks.phoneAuthorization.cancel")}
                      </button>
                    </div>
                    <p className="text-body text-ink whitespace-pre-wrap break-words">{authorization.text}</p>
                    <p className="text-caption text-muted">{t("tasks.phoneAuthorization.sendExact")}</p>
                    {phoneCancelError === authorization.permit_id && (
                      <p className="text-caption text-danger" role="alert">{t("tasks.phoneAuthorization.cancelFailed")}</p>
                    )}
                  </div>
                );
              })}
            </section>
          )}
          <h2 className="text-body font-semibold mb-t3">{t("tasks.history")}</h2>
          {refreshFailed && (snap.state === "ready" || snap.state === "empty") &&
            <AsyncNote kind="error" text={t("tasks.loadFailed")} onRetry={load} testId="tasks-refresh-error" />}
          {snap.state === "loading" && <AsyncNote kind="loading" testId="tasks-loading" />}
          {snap.state === "error" && (
            <AsyncNote
              kind="error"
              text={t("tasks.loadFailed")}
              onRetry={load}
              testId="tasks-error"
            />
          )}
          {snap.state === "empty" && (
            <div className={CARD + " py-t8 px-t6 text-center"} data-testid="tasks-empty">
              <div className="text-body font-medium text-ink">{t("tasks.emptyTitle")}</div>
              <p className="text-caption text-muted mt-t2">{t("tasks.emptyHow")}</p>
            </div>
          )}
          {snap.state === "ready" && (
            <>
              <div className="text-caption text-faint mb-t2" data-testid="tasks-counts">
                {t("tasks.countLine", {
                  total: rows.length,
                  live,
                })}
              </div>
              <div className="space-y-t2" data-testid="tasks-list">
                {rows.map((task) => (
                  <TaskRow
                    key={task.task_id}
                    task={task}
                    busy={busy}
                    actionError={actionError.id === task.task_id ? actionError.message : ""}
                    onOpen={task => { if (active.current) onOpenSession(task); }}
                    onDetail={(row) => setDetailId(row.task_id)}
                    onTakeover={(row) => void act(row, "takeover")}
                    onCancel={(row) => void act(row, "cancel")}
                  />
                ))}
              </div>
            </>
          )}
        </>
      )}
    </PageShell>
  );
}
