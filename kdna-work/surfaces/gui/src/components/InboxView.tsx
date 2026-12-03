import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  getConnectors,
  getInbox,
  getInboxRouting,
  getPersonas,
  getRecentChannels,
  getUnrouted,
  resolveInboxItem,
  INBOX_CHANGED, TASKS_CHANGED, WALL_CHANGED,
  type InboxItem,
  type Persona,
  type RecentChannel,
} from "../api";
import { Icon } from "./Icon";
import { InboxItemCard } from "./InboxItemCard";
import type { PlannedJudgmentTarget } from "./ApprovalCard";
import { InboxConfigure } from "./InboxConfigure";
import { PanelHead } from "./IntegrationsView";
import { PageShell, PageBack } from "./PageShell";
import { AsyncNote, type AsyncState } from "./AsyncState";
import { shortPersonaName } from "../personaScope";
import { isAssistantResult, needsInboxAction } from "../inboxFacts";
import { stateLabel } from "./TasksView";

// Async states ride the shared three-piece set (AsyncState.tsx). The pending
// list shows loading first and an honest error (with retry) when the first
// fetch fails — never a fake "nothing pending". The unrouted count keeps a
// null = unknown state on failure: the badge hides on unknown instead of
// lying "0".
type Async<T> = { state: AsyncState; data: T };
const pending = <T,>(): Async<T> => ({ state: "loading", data: undefined as T });

const ICON_FOR: Record<string, "diamond" | "chat" | "code"> = {
  cowork: "diamond",
  chat: "chat",
  code: "code",
};

const KIND_TABS: { key: string; labelKey: string }[] = [
  { key: "all", labelKey: "inbox.all" },
  { key: "approval", labelKey: "inbox.approvals" },
  { key: "question", labelKey: "inbox.questions" },
];

const CHIP = (active: boolean) =>
  "text-caption px-t3 py-1 rounded-pill border " +
  (active
    ? "border-accent text-accent bg-accentSoft"
    : "border-line text-muted hover:border-lineStrong");

// Page-level tabs (§28): underline style, one visual level ABOVE the filter chips.
const TAB = (active: boolean) =>
  "pb-2 -mb-px text-body border-b-2 flex items-center gap-t2 " +
  (active
    ? "text-ink font-medium border-accent"
    : "text-muted border-transparent hover:text-ink");

// The Inbox: pending approvals / questions / notifications from across sessions, including
// unattended ones. Resolving here releases any agent suspended on the item. Each item links back
// to its originating session so you can see the context before answering. Items whose session
// was deleted are closed server-side (an orphaned prompt can never be answered), so everything
// listed here has a known context. Assistant task results and a resolved focused item are
// read-only; ordinary pending items retain their existing actions. Filters: kind and persona.
// Page tabs: Pending (actions), Results (canonical assistant outcomes), and Configure (Messaging
// routing — mirror channel, DM route, subscriptions, Unrouted). Pending's routing status
// is read-only and links to Configure; the old inline editor was the mirror setting's SECOND
// editor and is gone.
export function InboxView({
  onOpenSession,
  focusItemId, onOpenAssistantTask, returnTaskId, onOpenProject, onChooseJudgment,
}: {
  onOpenSession: (sessionId: string, workspace: string, agent: string) => void;
  // 阶段 1 ②: an Inbox item id to open ON (the employee roster links here instead of rendering a
  // second queue). The row is highlighted and scrolled to; nothing about resolving changes.
  focusItemId?: string | null;
  onOpenAssistantTask?: (id: string) => void; returnTaskId?: string | null;
  onOpenProject?: (projectId: string, taskId: string) => void;
  onChooseJudgment?: (target: PlannedJudgmentTarget) => void;
}) {
  const { t } = useTranslation();
  const [tab, setTab] = useState<"pending" | "results" | "configure">("pending");
  const [items, setItems] = useState<Async<InboxItem[]>>(pending());
  const [personas, setPersonas] = useState<Persona[] | null>(null);
  const [routing, setRouting] = useState<string | null>(null); // e.g. "slack:C0123" or null
  const [slackConnected, setSlackConnected] = useState(false);
  const [recent, setRecent] = useState<RecentChannel[]>([]);
  // null = unknown (never fetched, or the last fetch failed). The ⚠ badge only
  // renders on a KNOWN positive count — a failed count fetch hides it rather
  // than silently claiming 0.
  const [unroutedCount, setUnroutedCount] = useState<number | null>(null);
  const [kind, setKind] = useState<string>("all");
  const [personaFilter, setPersonaFilter] = useState<string>("all");
  const focusRef = useRef<HTMLDivElement | null>(null);
  const focusTarget = useRef("");
  const autoFocusAllowed = useRef(false);
  const [focusPosition, setFocusPosition] = useState(0);
  const generation = useRef(0), read = useRef(0), active = useRef(true);
  const [focusMissing, setFocusMissing] = useState(false), [focusError, setFocusError] = useState(false);

  // Arriving from an employee detail must land ON that item: the filters can only narrow the
  // queue, so a link widens them instead of silently hiding the row the user clicked for.
  useEffect(() => {
    autoFocusAllowed.current = !!focusItemId;
    if (focusItemId) {
      focusTarget.current = "";
      setKind("all");
      setPersonaFilter("all");
      setTab("pending");
    }
  }, [focusItemId, returnTaskId]);

  const chooseTab = (next: "pending" | "results" | "configure") => {
    // A person's later navigation supersedes the outstanding automatic deep link.
    // Reads may still update data; only a new explicit focus target can re-arm it.
    autoFocusAllowed.current = false;
    setTab(next);
  };

  useEffect(() => {
    // Optional call: jsdom (unit tests) has no scrollIntoView, and a browser always does.
    if (focusPosition && autoFocusAllowed.current && active.current) {
      focusRef.current?.focus({ preventScroll: true });
      focusRef.current?.scrollIntoView?.({ block: "nearest" });
    }
  }, [focusPosition]);

  const load = useCallback(() => {
    if (!active.current) return;
    const epoch = generation.current, request = ++read.current;
    const valid = () => active.current && epoch === generation.current && request === read.current;
    setItems((cur) => (cur.state === "ready" || cur.state === "empty" ? cur : pending()));
    void (async () => {
      try {
        const rows = await getInbox();
        let focus = rows.find(row => row.id === focusItemId);
        if (!valid()) return;
        if (focus && returnTaskId && focus.assistant_task?.task_id !== returnTaskId) focus = undefined;
        const data = rows.filter(row => (row.state === "pending" || isAssistantResult(row) || row === focus) &&
          (row.id !== focusItemId || row === focus));
        if (focus && autoFocusAllowed.current) {
          const target = `${focus.id}:${isAssistantResult(focus) ? "results" : "pending"}`;
          if (focusTarget.current !== target) {
            focusTarget.current = target;
            setTab(isAssistantResult(focus) ? "results" : "pending");
            setFocusPosition(position => position + 1);
          }
        }
        setItems({ state: data.length ? "ready" : "empty", data });
        setFocusMissing(!!focusItemId && !focus); setFocusError(false);
      } catch {
        if (valid()) { setFocusError(!!focusItemId); setFocusMissing(false); setItems({state:"error",data:[]}); }
      }
    })();
    getUnrouted().then(u => { if (valid()) setUnroutedCount(u.length); })
      .catch(() => { if (valid()) setUnroutedCount(null); });
  }, [focusItemId, returnTaskId]);
  const loadRouting = useCallback(
    () =>
      { const epoch = generation.current; return getInboxRouting()
        .then((bindings) => {
          if (!active.current || epoch !== generation.current) return;
          const bound = bindings.find((b) => b.channel);
          setRouting(bound ? `${bound.channel}:${bound.target}` : null);
        })
        .catch(() => { if (active.current && epoch === generation.current) setRouting(null); }); },
    [],
  );
  useEffect(() => {
    active.current = true; const epoch = ++generation.current;
    const valid = () => active.current && epoch === generation.current;
    load();
    loadRouting();
    getPersonas().then(rows => { if (valid()) setPersonas(rows); }).catch(() => {});
    getConnectors()
      .then((cs) => { if (valid()) setSlackConnected(!!cs.find((c) => c.name === "slack" && c.connected)); })
      .catch(() => {});
    getRecentChannels().then(rows => { if (valid()) setRecent(rows); }).catch(() => { if (valid()) setRecent([]); });
    // WS-incremental (perf §9.8): inbox writes (resolve, binding edits on the
    // Configure tab, an item parking on any session) broadcast data_changed →
    // INBOX_CHANGED; refetch on the event instead of a fixed 4s poll.
    const onInbox = () => {
      load();
      loadRouting(); // edits happen on the Configure tab; keep Pending's status line honest
    };
    window.addEventListener(INBOX_CHANGED, onInbox);
    window.addEventListener(TASKS_CHANGED, load);
    const clear = () => { active.current = false; generation.current++; autoFocusAllowed.current = false; setItems({state:"empty",data:[]}); setTab("pending"); focusTarget.current = ""; setRouting(null); setRecent([]); setPersonas(null); setSlackConnected(false); setUnroutedCount(null); setFocusMissing(false); setFocusError(false); setResponseError(null); };
    window.addEventListener(WALL_CHANGED, clear);
    return () => { active.current = false; generation.current++; window.removeEventListener(INBOX_CHANGED, onInbox); window.removeEventListener(TASKS_CHANGED, load); window.removeEventListener(WALL_CHANGED, clear); };
  }, [load, loadRouting]);

  const [responseError, setResponseError] = useState<string | null>(null);
  const responseErrorRef = useRef<HTMLDivElement>(null);
  useEffect(() => { responseErrorRef.current?.focus({ preventScroll: true }); }, [responseError]);
  const resolve = async (id: string, resolution: string) => {
    if (!active.current) return false;
    const epoch = generation.current;
    try {
      await resolveInboxItem(id, resolution);
      if (!active.current || epoch !== generation.current) return false;
      setResponseError(null);
      load();
      return true;
    } catch (error) {
      if (!active.current || epoch !== generation.current) return false;
      // R3 语言一致：同上——去掉 `String(Error)` 的 `Error: ` 前缀。
      setResponseError(error instanceof Error ? error.message : String(error));
      return false;
    }
  };

  const itemsData = items.data ?? [];
  const pendingCount = itemsData.filter(needsInboxAction).length;
  const resultCount = itemsData.filter(isAssistantResult).length;

  // Personas that actually have pending items drive the filter chips (no empty chips).
  const personasWithItems = useMemo(() => {
    const ids = [...new Set(itemsData.map((i) => i.session_agent).filter(Boolean))] as string[];
    return ids.map((id) => ({
      id,
      label: shortPersonaName(personas?.find((p) => p.id === id)?.name, id),
    }));
  }, [itemsData, personas]);

  const visible = itemsData.filter(
    (it) =>
      (tab === "results" ? isAssistantResult(it) : !isAssistantResult(it)) &&
      (kind === "all" || it.kind === kind) &&
      (personaFilter === "all" || it.session_agent === personaFilter),
  );

  // The originating-session chip: persona icon + session title, clickable to open that session.
  const sessionChip = (it: InboxItem) => {
    const special = it.session_navigation === "task";
    const project = it.session_navigation === "project" ? it.assistant_project : undefined;
    const exists = it.session_navigation !== "unavailable" && (it.session_navigation === "project" ? !!project && !!onOpenProject : special ? !!it.assistant_task && !!onOpenAssistantTask : it.session_exists !== false);
    const p = personas?.find((x) => x.id === it.session_agent);
    const label = project ? `${project.project_title} · ${project.member_name}` : special ? `${it.assistant_task?.assistant_name} · ${t("superAssistant.taskDetail")}` : it.session_navigation === "unavailable" ? t("superAssistant.taskUnavailable") : it.session_title || it.session_id;
    const icon = (p && ICON_FOR[p.icon]) || "diamond";
    const cls = `ico-${p?.icon || "cowork"}`;
    return (
      <button
        className="inbox-session-chip"
        title={exists ? t("inbox.openSession", { label }) : t("inbox.sessionUnavailable")}
        disabled={!exists}
        onClick={() =>
          active.current && exists && (project ? onOpenProject?.(project.project_id, project.task_id) : special ? onOpenAssistantTask?.(it.assistant_task!.task_id) : onOpenSession(it.session_id, it.session_workspace || "", it.session_agent || "cowork"))
        }
      >
        <span className={"inbox-chip-ico " + cls}>
          <Icon name={icon} size={11} />
        </span>
        <span className="inbox-chip-label">{label}</span>
        {exists && <Icon name="chevronRight" size={13} className="inbox-chip-go" />}
      </button>
    );
  };

  const routingName = routing ? recent.find((c) => c.channel === routing)?.name : undefined;
  const routingLabel = routingName ? `#${routingName}` : routing;

  return (
    <PageShell fill>
      <div className="flex-1 flex flex-col" onClickCapture={() => { autoFocusAllowed.current = false; }} onFocusCapture={event => {
        // Keyboard navigation can express intent before a button is activated.
        // Do not treat our own one-time focus placement as a manual navigation.
        if (event.target !== focusRef.current) autoFocusAllowed.current = false;
      }}>
      <PanelHead
        title={t("shell.inbox")}
        sub={t("inbox.sub")}
      />

      <div className="flex flex-wrap gap-x-5 gap-y-3 border-b border-line mb-4">
        <button
          className={TAB(tab === "pending")}
          data-testid="inbox-tab-pending"
          aria-pressed={tab === "pending"}
          onClick={() => {
            chooseTab("pending");
            // Configure-tab edits change the mirror target — re-read so the status line
            // is honest the moment the user lands back on Pending, not a poll later.
            loadRouting();
            load();
          }}
        >
          {t("inbox.pending")}
          {pendingCount > 0 && (
            <span className="text-caption px-t2 rounded-pill bg-accentSoft text-accent leading-4">
              {pendingCount}
            </span>
          )}
        </button>
        <button
          className={TAB(tab === "results")}
          data-testid="inbox-tab-results"
          aria-pressed={tab === "results"}
          onClick={() => { chooseTab("results"); setKind("all"); setPersonaFilter("all"); load(); }}
        >
          {t("inbox.taskResults")}
          {resultCount > 0 && <span className="text-caption text-muted">{resultCount}</span>}
        </button>
        <button
          className={TAB(tab === "configure")}
          data-testid="inbox-tab-configure"
          aria-pressed={tab === "configure"}
          onClick={() => chooseTab("configure")}
        >
          {t("inbox.configure")}
          {unroutedCount != null && unroutedCount > 0 && (
            <span className="text-caption px-t2 rounded-pill bg-warnSoft text-warnInk leading-4">
              ⚠ {unroutedCount}
            </span>
          )}
        </button>
      </div>

      {tab === "configure" ? (
        <InboxConfigure />
      ) : (
        <>
          {tab === "results" && <p className="text-caption text-muted mb-4">{t("inbox.resultsReadOnly")}</p>}
          {tab === "pending" && (itemsData.some(it => !it.session_navigation) || !itemsData.length) ? <div className="text-caption text-faint -mt-1 mb-4" data-testid="inbox-routing">
            {itemsData.some(it => it.session_navigation) && <span>{t("inbox.ordinaryRoutingOnly")} </span>}
            {routing ? (
              <span>
                {t("inbox.alsoDeliveredPre")}{" "}
                <span className="text-muted" title={routing}>
                  {routingLabel}
                </span>{" "}
                {t("inbox.alsoDeliveredPost")}{" "}
              </span>
            ) : slackConnected ? (
              <span>{t("inbox.hereOnly")} </span>
            ) : (
              <span>
                {t("inbox.hereOnlyConnect")}{" "}
              </span>
            )}
            <button
              className="text-accent hover:underline"
              data-testid="inbox-route-configure"
              onClick={() => chooseTab("configure")}
            >
              {t("inbox.configureLink")}
            </button>
          </div> : null}
          {returnTaskId && onOpenAssistantTask && <PageBack label={t("superAssistant.backTask")} onClick={() => { if(active.current) onOpenAssistantTask(returnTaskId); }}/>}
          {focusMissing && <p role="status">{t("inbox.focusMissing")}</p>}
          {focusError && <p role="alert">{t("inbox.focusReadError")}</p>}

          {tab === "pending" && <div className="flex items-center gap-2 flex-wrap mb-4" data-testid="inbox-filters">
            {KIND_TABS.map((kt) => (
              <button key={kt.key} className={CHIP(kind === kt.key)} onClick={() => setKind(kt.key)}>
                {t(kt.labelKey)}
              </button>
            ))}
            {personasWithItems.length > 1 && (
              <>
                <span className="w-px h-4 bg-line mx-1" />
                <button
                  className={CHIP(personaFilter === "all")}
                  onClick={() => setPersonaFilter("all")}
                >
                  {t("inbox.allCoworkers")}
                </button>
                {personasWithItems.map((p) => (
                  <button
                    key={p.id}
                    className={CHIP(personaFilter === p.id)}
                    onClick={() => setPersonaFilter(p.id)}
                  >
                    {p.label}
                  </button>
                ))}
              </>
            )}
          </div>}

          {items.state === "loading" ? (
            <AsyncNote kind="loading" testId="inbox-pending-loading" />
          ) : items.state === "error" ? (
            <AsyncNote kind="error" onRetry={load} testId="inbox-pending-error" />
          ) : (
            <>
              {visible.length === 0 ? (
                <div className="page-empty-stage">
                  <div className="manage-empty page-empty-stage-body">
                    <span className="page-empty-stage-icon" aria-hidden="true">
                      <Icon name="inbox" size={20} />
                    </span>
                    <p className="page-empty-stage-title">
                      {tab === "results" ? t("inbox.resultsEmpty") : pendingCount === 0 ? t("inbox.empty") : t("inbox.emptyFilter")}
                    </p>
                  </div>
                </div>
              ) : null}

              <div className="space-y-4">
                {responseError && <div ref={responseErrorRef} role="alert" tabIndex={-1}>
                  <p>{responseError}</p>
                  <button className="btn" onClick={() => { setResponseError(null); load(); }}>{t("common.refresh")}</button>
                </div>}
                {visible.map((it) => (
                  <div
                    key={it.id}
                    ref={it.id === focusItemId ? focusRef : undefined}
                    tabIndex={it.id === focusItemId ? -1 : undefined}
                    data-testid={it.id === focusItemId ? "inbox-item-focus" : undefined}
                    className={it.id === focusItemId ? "rounded-tokcard ring-2 ring-accent" : ""}
                  >
                    {it.session_navigation === "task" && it.assistant_task && <p className="text-caption text-muted mb-2">{t("inbox.assistantDelivery", { name: it.assistant_task.assistant_name, device: it.assistant_task.recipient_name || t("superAssistant.phoneDevice"), source: t(it.assistant_task.source === "desktop" ? "tasks.sourceDesktop" : "inbox.sourcePhone") })}</p>}
                    {isAssistantResult(it) && it.assistant_result && <p className="text-caption text-muted mb-2">{stateLabel(t, it.assistant_result.state)} · {t(it.assistant_result.delivery_retired ? "superAssistant.phoneDeliveryRetired" : it.assistant_result.delivery_pending ? "superAssistant.phoneDeliveryPending" : "superAssistant.phoneNoReceipt")}</p>}
                    <InboxItemCard item={it} onResolve={resolve} chip={sessionChip(it)} readOnly={it.session_navigation === "unavailable"}
                      onChooseJudgment={onChooseJudgment && (async target => {
                        if (await resolve(it.id, "deny")) onChooseJudgment(target);
                      })} />
                  </div>
                ))}
              </div>
            </>
          )}
        </>
      )}
      </div>
    </PageShell>
  );
}
