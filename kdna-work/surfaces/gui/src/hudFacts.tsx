// 阶段 17m — the right rail's fact layer (Owner direction 2026-09-21).
//
// "Our overview information should not live inside a collapsed block." The HUD (a floating card
// anchored top-right) and the panel's docked header state the SAME facts at two granularities, so
// they must read ONE source: this provider. A second fetch-and-derive path would let the floating
// card say "3 running" while the panel says 2 — the exact failure this layer exists to prevent.
//
// Every number here is a projection of state that already exists and is owned elsewhere:
//   · 子智能体   /v1/kdna/subagents        (coworker.subagents — the agent's own records)
//   · 后台进程   /v1/background-tasks      (coworker.tools.shell — the tasks the agent started)
//   · 自动化     /v1/automations           (coworker.automation — the schedules)
//   · 环境       /v1/sessions/<id>/environment (coworker.environment — git, as counts)
//   · 需要我     /v1/inbox + /v1/tasks     (pending prompts; queued / failed dispatches)
//   · 来源       /v1/channels + /v1/connectors + /v1/satellites + /v1/mcp
//
// Nothing here writes, approves, starts or stops anything. A source that fails to answer is
// recorded as an error for THAT group so the surface can say "cannot read this" instead of
// rendering a confident 0 — a wrong zero is worse than an honest blank.

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  getAutomations,
  getBackgroundTasks,
  getChannels,
  getConnectors,
  getInbox,
  getMcpServers,
  getSatellites,
  getSessionEnvironment,
  getTasks,
  subagentsList,
  WALL_CHANGED,
  type BackgroundTask,
  type SessionEnvironment,
} from "./api";
import { needsInboxAction } from "./inboxFacts";

/** Subagent states that are NOT terminal (`coworker.subagents.core.TERMINAL_STATES`). */
const SUBAGENT_TERMINAL = new Set(["COMPLETED", "FAILED", "EXHAUSTED", "CANCELLED"]);
/** A background task is doing work while its process is alive or its output is still draining. */
const BACKGROUND_LIVE = new Set(["running", "draining"]);

export interface HudFactRow {
  /** Stable id for the row (also the testid suffix). */
  id: string;
  /** Label, already localized by the caller of the row renderer. */
  label: string;
  /** The one value this row states. */
  value: string;
  /** Optional second line: a command, a reason, a title. Never an edit control. */
  detail?: string;
  /** Tone for the value ("warn" = something waits on the person). */
  tone?: "normal" | "warn" | "quiet";
}

export interface HudFacts {
  loaded: boolean;
  subagents: HudSource<{
    running: number;
    done: number;
    lastKind: string | null;
    lastVerdict: string | null;
  }>;
  background: HudSource<{ running: number; rows: BackgroundTask[]; unscoped: number }>;
  automations: HudSource<{ enabled: number; nextRun: number | null; nextTitle: string | null }>;
  environment: HudSource<SessionEnvironment & { workspaceName: string; workspace: string }>;
  attention: {
    // 阶段 17m 对抗审计 R5-b: 待审 has TWO owners in this product — the sidebar badge counts
    // THIS conversation (`SessionInfo.attention`, `manager.py`), while `/v1/inbox` without a
    // session counts EVERY conversation. The card states the cross-session one, on purpose
    // (the card answers "整台机器上等我什么"), and its wording says so; the sidebar badge keeps
    // saying "本会话". Both are honest because both name their scope.
    inbox: HudSource<number>;
    tasks: HudSource<{ queued: number; failed: number }>;
  };
  sources: {
    channels: HudSource<number>;
    connectors: HudSource<number>;
    engines: HudSource<{ present: number; mounted: number }>;
    mcp: HudSource<number>;
  };
}

/**
 * One fact source's answer: **a value, or "we could not read it" — never both, never a guess**
 * (阶段 17m 对抗审计 R5-a). Before this, a dead endpoint and an empty endpoint rendered the same
 * "0 / none running", and one throwing source could freeze the whole card at its initial zeros.
 */
export interface HudSource<T> {
  ok: boolean;
  value: T;
}

const EMPTY: HudFacts = {
  loaded: false,
  subagents: { ok: false, value: { running: 0, done: 0, lastKind: null, lastVerdict: null } },
  background: { ok: false, value: { running: 0, rows: [], unscoped: 0 } },
  automations: { ok: false, value: { enabled: 0, nextRun: null, nextTitle: null } },
  environment: {
    ok: false,
    value: { available: false, workspaceName: "", workspace: "" },
  },
  attention: {
    inbox: { ok: false, value: 0 },
    tasks: { ok: false, value: { queued: 0, failed: 0 } },
  },
  sources: {
    channels: { ok: false, value: 0 },
    connectors: { ok: false, value: 0 },
    engines: { ok: false, value: { present: 0, mounted: 0 } },
    mcp: { ok: false, value: 0 },
  },
};

interface Ctx {
  facts: HudFacts;
  refresh: () => void;
}

const HudFactsContext = createContext<Ctx>({ facts: EMPTY, refresh: () => {} });

/** The one reader both the HUD and the panel's docked header use. */
export function useHudFacts(): Ctx {
  return useContext(HudFactsContext);
}

const folderName = (path: string): string => {
  const parts = path.split("/").filter(Boolean);
  return parts.length ? parts[parts.length - 1] : path;
};

export function HudFactsProvider({
  sessionId,
  workspace,
  intervalMs = 20000,
  enabled = true,
  children,
}: {
  sessionId: string;
  workspace?: string;
  intervalMs?: number;
  /** The app's own boot gate. Reading pending state before the first session connects is a
   *  defect this codebase already fixed once (App.entry.test asserts it) — the fact layer must
   *  obey the same rule, so it fetches nothing until the shell says it is connected. */
  enabled?: boolean;
  children: ReactNode;
}) {
  const [facts, setFacts] = useState<HudFacts>(EMPTY);
  // One in-flight read at a time: a poll that lands while the previous one is still open would
  // let an older response win the race and briefly show stale counts.
  const inFlight = useRef(false);
  const generation = useRef(0), active = useRef(true), refreshAgain = useRef(false);

  const refresh = useCallback(async () => {
    if (!enabled || !active.current) return;
    if (inFlight.current) { refreshAgain.current = true; return; }
    const epoch = generation.current;
    inFlight.current = true;
    // Every source starts UNREAD and is only marked read when its own answer arrives. That is
    // what makes the failure of one source invisible to the others (对抗审计 R5-a): a rejected
    // read leaves its own `ok:false` and touches nothing else.
    const next: HudFacts = {
      ...EMPTY,
      loaded: true,
      subagents: { ...EMPTY.subagents },
      background: { ...EMPTY.background },
      automations: { ...EMPTY.automations },
      environment: { ...EMPTY.environment },
      attention: { inbox: { ...EMPTY.attention.inbox }, tasks: { ...EMPTY.attention.tasks } },
      sources: {
        channels: { ...EMPTY.sources.channels },
        connectors: { ...EMPTY.sources.connectors },
        engines: { ...EMPTY.sources.engines },
        mcp: { ...EMPTY.sources.mcp },
      },
    };
    try {
      const [
        subagents,
        background,
        automations,
        environment,
        inbox,
        tasks,
        channels,
        connectors,
        satellites,
        mcp,
      ] = await Promise.allSettled([
        subagentsList(),
        getBackgroundTasks(sessionId || undefined),
        getAutomations(),
        sessionId ? getSessionEnvironment(sessionId, workspace || undefined) : Promise.resolve(null),
        getInbox(),
        getTasks(),
        getChannels(),
        getConnectors(),
        getSatellites(),
        getMcpServers(),
      ]);

      if (subagents.status === "fulfilled") {
        const rows = subagents.value;
        const live = rows.filter((s) => !SUBAGENT_TERMINAL.has(s.state));
        const finished = rows.filter((s) => SUBAGENT_TERMINAL.has(s.state));
        const last = finished.length ? finished[finished.length - 1] : null;
        next.subagents = {
          ok: true,
          value: {
            running: live.length,
            done: finished.length,
            lastKind: last?.kind ?? null,
            lastVerdict: last?.verdict ?? null,
          },
        };
      }

      if (background.status === "fulfilled") {
        const { tasks: rows, unscoped } = background.value;
        next.background = {
          ok: true,
          value: {
            running: rows.filter((t) => BACKGROUND_LIVE.has(t.status)).length,
            rows: rows.slice(0, 5),
            unscoped,
          },
        };
      }

      if (automations.status === "fulfilled") {
        const enabled = automations.value.filter((a) => a.enabled);
        const due = enabled
          .filter((a) => typeof a.next_run === "number")
          .sort((a, b) => (a.next_run as number) - (b.next_run as number));
        next.automations = {
          ok: true,
          value: {
            enabled: enabled.length,
            nextRun: due.length ? (due[0].next_run as number) : null,
            nextTitle: due.length ? due[0].title : null,
          },
        };
      }

      if (environment.status === "fulfilled" && environment.value) {
        const env = environment.value;
        const ws = env.path || workspace || "";
        next.environment = {
          ok: true,
          value: { ...env, workspace: ws, workspaceName: ws ? folderName(ws) : "" },
        };
      }

      if (inbox.status === "fulfilled") {
        next.attention.inbox = {
          ok: true,
          value: inbox.value.filter(needsInboxAction).length,
        };
      }

      if (tasks.status === "fulfilled") {
        // `counts` is the store's own tally (`coworker.tasks.DispatchedTaskStore.counts`), so these
        // are the same numbers the 派活 surface shows — not a second computation over `tasks`.
        next.attention.tasks = {
          ok: true,
          value: {
            queued: tasks.value.counts.queued ?? 0,
            failed: tasks.value.counts.failed ?? 0,
          },
        };
      }

      if (channels.status === "fulfilled") {
        // 对抗审计 R5-c: `connected` only means "credentials exist" (`coworker.connectors.channels`);
        // a channel that needs a fresh sign-in is `status: "needs_reauth"` and must NOT be counted
        // as connected — the integrations surface already calls that "Sign-in needed".
        next.sources.channels = {
          ok: true,
          value: channels.value.channels.filter(
            (c) => c.connected && c.status !== "needs_reauth",
          ).length,
        };
      }

      if (connectors.status === "fulfilled") {
        next.sources.connectors = {
          ok: true,
          value: connectors.value.filter((c) => c.connected).length,
        };
      }

      if (satellites.status === "fulfilled") {
        next.sources.engines = {
          ok: true,
          value: {
            present: satellites.value.filter((s) => s.present).length,
            mounted: satellites.value.filter((s) => s.mounted).length,
          },
        };
      }

      if (mcp.status === "fulfilled") {
        next.sources.mcp = {
          ok: true,
          value: mcp.value.filter((s) => s.status === "connected").length,
        };
      }
    } catch {
      // A surprise (an unexpected shape, a throwing mapper) must never freeze the card at its
      // initial zeros: publish what we managed to derive, with everything else still marked
      // unread. 对抗审计 R5-a 的根因正是"异常在 setFacts 之前中断，于是一张卡停在 EMPTY"。
    }

    if (!active.current || epoch !== generation.current) return;
    setFacts(next);
    inFlight.current = false;
    if (refreshAgain.current) { refreshAgain.current = false; void refresh(); }
  }, [sessionId, workspace, enabled]);

  useEffect(() => {
    active.current = enabled; generation.current++; inFlight.current = false; refreshAgain.current = false;
    setFacts(EMPTY);
    if (enabled) void refresh();
    const clear = () => { active.current = false; generation.current++; inFlight.current = false; refreshAgain.current = false; setFacts(EMPTY); };
    window.addEventListener(WALL_CHANGED, clear);
    return () => { clear(); window.removeEventListener(WALL_CHANGED, clear); };
  }, [refresh, enabled]);

  useEffect(() => {
    if (!enabled || !intervalMs || intervalMs <= 0) return;
    const timer = setInterval(() => {
      // A background tab has nobody watching the numbers — do not poll for it.
      if (typeof document !== "undefined" && document.hidden) return;
      void refresh();
    }, intervalMs);
    return () => clearInterval(timer);
  }, [intervalMs, refresh, enabled]);

  // The facts move when the objects behind them move. These are the same announcements the
  // surfaces that OWN those objects already fire, so the HUD updates the moment a task is
  // dispatched, an automation runs, a prompt is parked or a session is renamed.
  useEffect(() => {
    const events = [
      "coworker:tasks-changed",
      "coworker:automations-changed",
      "coworker:inbox-changed",
      "coworker:goals-changed",
      "coworker:sessions-changed",
    ];
    const onChanged = () => void refresh();
    const onVisible = () => {
      if (typeof document !== "undefined" && !document.hidden) void refresh();
    };
    for (const name of events) window.addEventListener(name, onChanged);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      for (const name of events) window.removeEventListener(name, onChanged);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [refresh]);

  return (
    <HudFactsContext.Provider value={{ facts, refresh: () => void refresh() }}>
      {children}
    </HudFactsContext.Provider>
  );
}
