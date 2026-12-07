import { useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import type { KdnaNavigationView } from "./KdnaNavigationModel";
import {
  announceWallChanged,
  AUTOMATIONS_CHANGED,
  DEFAULT_PRODUCT_CAPABILITIES,
  getAutomations,
  getPersonas,
  getSettings,
  isAssistantSession,
  NEW_TASK,
  PERSONAS_CHANGED,
  setNavLayout,
  type CompanionEdgeCapability,
  type PreparedProjectFeedback,
  type Automation,
  type Persona,
  type RecentWorkspace,
  type SurfaceVisibility,
  WALL_CHANGED,
  wallLogout,
  wallStatus,
  type WallStatus,
} from "../api";
import type { SessionInfo } from "../types";
import { isProjectScoped, shortPersonaName } from "../personaScope";
import { Icon, type IconName } from "./Icon";
import { BrandMark } from "./BrandMark";
// **一条共用的行菜单**（W25 前置 · 第 68 回合）：会话行的 ⋮ 与员工行的 ⋮ 都用这一处。
import { RowKebab, RowMenuPanel, rowMenuFromAnchor } from "./RowMenu";

import { RailModeSwitch, type RailMode } from "./RailModeSwitch";
// Project navigation uses the same project projection as the detail and team views.
import { ProjectNavigation } from "./ProjectNavigation";
import { deriveRailView, useProjectOverview } from "../projectView";
import { PersonaGlyph, personaGlyph } from "./personaIcon";
import { SearchModal } from "./SearchModal";
import { baseName } from "../paths";
import { showPersonas } from "../flags";
import { displaySessionTitle } from "../humanize";
import { SidebarActivity } from "./SidebarActivity";
import {
  currentUpdateChannelResult,
  FALLBACK_APP_VERSION,
  getAvailableUpdate,
  listenUpdater,
  subscribeAvailableUpdate,
} from "../updates";
import { useUpdateInstallation } from "./UpdateInstallControls";
import {
  KDNA_CLOSE_RECENT_EVENT,
  KDNA_READER_STATE_EVENT,
  getActiveKdnaReaderState,
  humanizeKdnaAssetTitle,
  type KdnaReaderActiveState,
} from "./KdnaEmbeddedReader/kdnaReaderTypes";

// Session surfaces shown as accordions, in display order. The surfaced personas drive this list
// (so third-party / Ops personas appear); the hardcoded set is the fallback before personas load.
// `labelKey` resolves through i18n; "Coworker" stays a product term in every language.
const SURFACES: { key: string; label?: string; labelKey?: string; icon: IconName; cls: string }[] = [
  { key: "cowork", label: "Coworker", icon: "diamond", cls: "ico-cowork" },
  { key: "chat", labelKey: "shell.surfaceChat", icon: "chat", cls: "ico-chat" },
  { key: "code", labelKey: "shell.surfaceCode", icon: "code", cls: "ico-code" },
];

const surfaceFromPersona = (p: Persona) => ({
  key: p.id,
  label: shortPersonaName(p.name, p.id),
  icon: personaGlyph(p.icon, p.family),
  cls: `ico-${p.icon || "cowork"}`,
});

// Attention = Inbox items awaiting a session (an accent count that bubbles session → persona →
// footer Inbox — all views of the one Inbox queue, never a second list). Exported because the
// employee roster reuses THIS badge for an employee's own pending items (阶段 1 ②): one semantic,
// one component — a roster-local count would be the second badge language the spec forbids.
export function AttnBadge({ n }: { n: number }) {
  const { t } = useTranslation();
  if (!n) return null;
  return (
    <span
      className="text-caption font-semibold text-ink bg-faint/30 rounded-full px-1.5 leading-[15px] shrink-0"
      title={t("shell.attnTitle", { count: n })}
    >
      {n > 99 ? "99+" : n}
    </span>
  );
}

/** Shared notification bell + viewport-clamped popover (`通知 / 收件箱 / 更新中心`),
 *  used in both the expanded Sidebar header and the collapsed topbar cluster. */
export function NotificationBellMenu({
  totalAttention,
  onOpenInbox,
  onOpenUpdateCenter,
  buttonClassName,
  iconSize = 18,
  align = "right",
  testId = "rail-top-notify",
}: {
  totalAttention: number;
  onOpenInbox: () => void;
  onOpenUpdateCenter: () => void;
  buttonClassName: string;
  iconSize?: number;
  align?: "left" | "right";
  testId?: string;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<{ top: number; left: number }>({ top: 44, left: 10 });
  const btnRef = useRef<HTMLButtonElement | null>(null);

  const computePos = () => {
    const MENU_W = 224;
    const MARGIN = 10;
    const rect = btnRef.current?.getBoundingClientRect();
    if (!rect || (rect.width === 0 && rect.height === 0)) {
      return { top: 44, left: MARGIN };
    }
    const maxLeft = Math.max(MARGIN, window.innerWidth - MENU_W - MARGIN);
    const preferredLeft = align === "left" ? Math.round(rect.left) : Math.round(rect.right - MENU_W);
    return {
      top: Math.round(rect.bottom + 6),
      left: Math.max(MARGIN, Math.min(preferredLeft, maxLeft)),
    };
  };

  useEffect(() => {
    const onNewTask = () => setOpen(false);
    window.addEventListener(NEW_TASK, onNewTask);
    return () => window.removeEventListener(NEW_TASK, onNewTask);
  }, []);

  useEffect(() => {
    if (!open) return;
    const update = () => setPos(computePos());
    update();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("resize", update);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("resize", update);
      window.removeEventListener("keydown", onKey);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, align]);

  return (
    <div className="relative">
      <button
        ref={btnRef}
        type="button"
        className={buttonClassName}
        title={t("shell.notifications")}
        aria-label={t("shell.notifications")}
        aria-haspopup="menu"
        aria-expanded={open}
        data-testid={testId}
        onClick={() => {
          setOpen((v) => {
            const next = !v;
            if (next) setPos(computePos());
            return next;
          });
        }}
      >
        <Icon name="bell" size={iconSize} />
        {totalAttention > 0 && (
          <span className="absolute top-0.5 right-0.5 w-1.5 h-1.5 rounded-full bg-accent" aria-hidden />
        )}
      </button>
      {open && (
        <>
          <div className="fixed inset-0 z-40" onClick={() => setOpen(false)} />
          <div
            className="fixed z-50 rounded-xl border border-line bg-panel shadow-2xl py-1"
            style={{
              top: `${pos.top}px`,
              left: `${pos.left}px`,
              width: "min(224px, calc(100vw - 20px))",
            }}
            role="menu"
            aria-label={t("shell.notificationsMenuAria")}
            data-testid="notify-menu"
          >
            <div
              aria-hidden="true"
              className="px-3 pt-1 pb-1 text-caption uppercase tracking-[0.06em] text-faint font-semibold"
            >
              {t("shell.notifications")}
            </div>
            <button
              type="button"
              role="menuitem"
              className="w-full flex items-center gap-2.5 px-3 py-1.5 text-body text-left hover:bg-paper"
              data-testid="notify-menu-inbox"
              onClick={() => {
                setOpen(false);
                onOpenInbox();
              }}
            >
              <Icon name="inbox" size={15} className="shrink-0 text-muted" />
              <span className="flex-1">{t("shell.inbox")}</span>
              {totalAttention > 0 && (
                <span aria-hidden>
                  <AttnBadge n={totalAttention} />
                </span>
              )}
            </button>
            <button
              type="button"
              role="menuitem"
              className="w-full flex items-center gap-2.5 px-3 py-1.5 text-body text-left hover:bg-paper"
              data-testid="notify-menu-updates"
              onClick={() => {
                setOpen(false);
                onOpenUpdateCenter();
              }}
            >
              <Icon name="download" size={15} className="shrink-0 text-muted" />
              <span className="flex-1">{t("shell.updateCenter")}</span>
            </button>
          </div>
        </>
      )}
    </div>
  );
}

// UX-023: unseen-run count on a Scheduled entry. Deliberately QUIET — same neutral
// treatment as the attention badge; failure only colors the tooltip's words, not the
// sidebar (owner call 2026-07-20: no color, and the entry alone carries the count).
function UnseenBadge({ n, failed }: { n: number; failed?: boolean }) {
  const { t } = useTranslation();
  if (!n) return null;
  return (
    <span
      className="text-caption font-semibold text-ink bg-faint/30 rounded-full px-1.5 leading-[15px] shrink-0"
      title={failed ? t("shell.unseenRunsFailed", { count: n }) : t("shell.unseenRuns", { count: n })}
    >
      {n > 99 ? "99+" : n}
    </span>
  );
}

// Liveness = working (in-flight turn) / sleeping (a self-wake is pending). A count-less dot that
// never bubbles — it says "this is alive", not "this needs you". Exported for the same reason as
// AttnBadge above: the roster's "state point" is this dot, not a look-alike.
export function LiveDot({ state }: { state?: "working" | "sleeping" | "idle" }) {
  const { t } = useTranslation();
  if (state !== "working" && state !== "sleeping") return null;
  return state === "working" ? (
    <span className="w-1.5 h-1.5 rounded-full bg-accent animate-pulse shrink-0" title={t("shell.workingNow")} />
  ) : (
    <span
      className="w-1.5 h-1.5 rounded-full bg-faint/60 shrink-0"
      title={t("shell.sleeping")}
    />
  );
}

interface Props {
  kdnaRecent?: { path: string; name: string }[];
  onOpenKdnaAsset?: (path?: string) => void;
  onOpenKdnaLocalReader?: () => void;
  kdnaReaderTabCount?: number;
  onCreateKdna?: () => void;
  onNavigateKdna?: (view: KdnaNavigationView) => void;
  kdnaActiveView?: KdnaNavigationView;
  kdnaPendingInsights?: number;
  assistantName?: string;
  assistantActive?: boolean;
  onOpenAssistant?: () => void;
  agent: string;
  workspace: string;
  surfaces: SurfaceVisibility;
  sessions: SessionInfo[];
  unreadSessions?: ReadonlySet<string>;
  projects: RecentWorkspace[];
  activeSession: string;
  onSwitchAgent: (agent: string) => void;
  newTaskActive?: boolean;
  onNewSession: (agent: string) => void;
  onComposeFeedback?: (draft: PreparedProjectFeedback) => boolean;
  feedbackContextKey?: string;
  onSelectSession: (id: string, workspace: string, agent: string) => void;
  onNewProject: (persona: string) => void;
  /** ⑪/⑫ 手动建项目（三步向导）入口：项目区标题右侧的「＋」。缺省 ⇒ 不显示那个「＋」。 */
  onCreateProject?: () => void;
  onRenameSession: (id: string, title: string) => void;
  onDeleteSession: (id: string) => void;
  sessionOperationError?: { sessionId: string; title: string; text: string } | null;
  onDismissSessionOperationError?: () => void;
  onArchiveSession: (id: string, archived: boolean) => void;
  onTogglePin: (id: string, pinned: boolean) => void;
  onManage: () => void;
  onOpenMemory?: () => void;
  onOpenAccount?: () => void;
  // Grouped-nav gear + New-session menu's "Manage personas…" entry points (§7).
  onOpenPersona: (id: string) => void;
  onManagePersonas: () => void;
  onOpenScheduled: () => void;
  // 员工名册 (阶段 1 ②, GUI read surface): an app-level nav row, WORK mode only — it is about
  // "who is working", not about KDNA assets, so it hides with 新任务/最近 in KDNA mode. Read-only
  // surface: nothing behind this row writes an employee (creating one is still the CLI's job).
  onOpenEmployees: () => void;
  // Top phone tool opens connections and remote work history (hidden unless companion edge enables it).
  onOpenTasks: () => void;
  companionEdge?: CompanionEdgeCapability;
  onOpenProject?: (id: string, taskId?: string, memberId?: string) => void;
  onOpenProjectDetails?: (id: string, coordinatorId?: string) => void;
  onProjectDeleted?: (id: string) => void;
  onProjectRenamed?: (id: string, title: string) => void;
  /** 左栏"现在打开的是谁"（Owner 22:5x）：非空 ⇒ 项目/员工行的选中态；空 ⇒ 会话行照旧。 */
  projectSelection?: { projectId?: string; memberId?: string } | null;
  tasksActive?: boolean;
  // Scheduled-band row click: open the Automations surface ON that automation (UX-023).
  onOpenAutomation: (id: string) => void;
  onOpenIntegrations: () => void;
  onOpenAudit: () => void;
  onOpenGoals: () => void;
  onOpenInbox: () => void;
  // Step 16 (D30): the bell is a two-row menu — the Inbox AND the update center. The update
  // center is where "am I up to date, and if you can't tell me, why not?" gets a real answer.
  onOpenUpdateCenter: () => void;
  updateCenterActive?: boolean;
  // The rail's mode switch (D20). `mode` is derived by the caller from the surface it is showing
  // (kdna ⟺ the KDNA workbench), so the rail and the main region can never disagree about which
  // mode is on; the switch owns no state of its own.
  mode: RailMode;
  onModeChange: (mode: RailMode) => void;
  sessionActive?: boolean;
  /** Owner 22:5x：左栏的**选中态必须跟着右区走**——人在"员工面"时，会话行**不许**还亮着。
   *  缺省 true（老调用点不用改）；App 传 `rawSurface === "session"`。 */
  sessionSelectionActive?: boolean;
  scheduledActive: boolean;
  integrationsActive: boolean;
  auditActive: boolean;
  goalsActive: boolean;
  inboxActive: boolean;
  employeesActive: boolean;
  // Collapse controls (⌘B / hover-peek). `onCollapse` docks/undocks; `onPeekLeave` hides the
  // floating peek when the pointer leaves the panel.
  collapsed?: boolean;
  onCollapse?: () => void;
  onPeekLeave?: () => void;
}

// Sessions shown per group before "Show more" comes from Settings (sessions_peek, default 5).

export function Sidebar(props: Props) {
  const sessionOperationErrorRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!props.sessionOperationError) return;
    sessionOperationErrorRef.current?.scrollIntoView?.({ block: "nearest" });
    sessionOperationErrorRef.current?.focus({ preventScroll: true });
  }, [props.sessionOperationError]);
  const { t, i18n } = useTranslation();
  const isZh = (i18n.resolvedLanguage || i18n.language || "zh").toLowerCase().startsWith("zh");
  const [kdnaReaderState, setKdnaReaderState] = useState<KdnaReaderActiveState>(() =>
    getActiveKdnaReaderState(),
  );
  const [dismissedKdnaRecent, setDismissedKdnaRecent] = useState<Set<string>>(() => new Set());
  const prevKdnaRecentRef = useRef<typeof props.kdnaRecent>(props.kdnaRecent);

  useEffect(() => {
    const onReaderState = (event: Event) => {
      const detail = (event as CustomEvent<KdnaReaderActiveState>).detail;
      if (!detail) return;
      setKdnaReaderState(detail);
      if (detail.openPaths?.length) {
        setDismissedKdnaRecent((prev) => {
          let changed = false;
          const next = new Set(prev);
          for (const openPath of detail.openPaths) {
            if (next.delete(openPath)) changed = true;
          }
          return changed ? next : prev;
        });
      }
    };
    window.addEventListener(KDNA_READER_STATE_EVENT, onReaderState);
    return () => window.removeEventListener(KDNA_READER_STATE_EVENT, onReaderState);
  }, []);

  useEffect(() => {
    const prevHead = prevKdnaRecentRef.current?.[0]?.path;
    const nextHead = props.kdnaRecent?.[0]?.path;
    prevKdnaRecentRef.current = props.kdnaRecent;
    if (nextHead && nextHead !== prevHead) {
      setDismissedKdnaRecent((prev) => {
        if (!prev.has(nextHead)) return prev;
        const next = new Set(prev);
        next.delete(nextHead);
        return next;
      });
    }
  }, [props.kdnaRecent]);

  const visibleKdnaRecent = useMemo(
    () => (props.kdnaRecent || []).filter((asset) => !dismissedKdnaRecent.has(asset.path)),
    [props.kdnaRecent, dismissedKdnaRecent],
  );
  const [searchModalOpen, setSearchModalOpen] = useState(false);
  const [appMenuOpen, setAppMenuOpen] = useState(false);
  const [runtimeVersion, setRuntimeVersion] = useState("");
  const availableUpdate = useSyncExternalStore(
    subscribeAvailableUpdate,
    getAvailableUpdate,
    getAvailableUpdate,
  );
  const updateInstallation = useUpdateInstallation();
  const appVersion = runtimeVersion || FALLBACK_APP_VERSION;
  const hasPendingUpdate = Boolean(
    availableUpdate &&
    !(updateInstallation.phase === "up_to_date" && updateInstallation.version === availableUpdate.version),
  );
  useEffect(() => {
    let live = true;
    currentUpdateChannelResult()
      .then((info) => {
        if (live && info?.version) setRuntimeVersion(info.version);
      })
      .catch(() => {});
    const unlisten = listenUpdater({});
    return () => {
      live = false;
      unlisten();
    };
  }, []);
  const [accountActionError, setAccountActionError] = useState("");
  const [signingOut, setSigningOut] = useState(false);
  // B3: the rail's project band. ONE fetch, ONE derivation for both views — see
  // `projectView.ts`. A second fetch here would be a second truth.
  const projects = useProjectOverview();
  const projectView = useMemo(
    () => (projects.overview ? deriveRailView(projects.overview) : null),
    [projects.overview],
  );
  // The account row: optional AIKDNA ID identity. Refreshed on focus and menu open.
  const [wall, setWall] = useState<WallStatus | null>(null);
  const refreshWall = () => {
    wallStatus().then(setWall).catch(() => {});
  };
  useEffect(() => {
    refreshWall();
    const onFocus = () => refreshWall();
    window.addEventListener("focus", onFocus);
    window.addEventListener(WALL_CHANGED, onFocus);
    // ⌘N fires while a menu may be open (that case is required, D29), so the rail's popovers
    // close on it the way they close on a click outside.
    const onNewTask = () => {
      setAppMenuOpen(false);
    };
    window.addEventListener(NEW_TASK, onNewTask);
    return () => {
      window.removeEventListener("focus", onFocus);
      window.removeEventListener(WALL_CHANGED, onFocus);
      window.removeEventListener(NEW_TASK, onNewTask);
    };
  }, []);
  // UX-023: automations feed the nav row's badge + the Scheduled band. WS-incremental
  // (perf §9.8): automations mutations announce AUTOMATIONS_CHANGED (mark-seen must
  // clear the badge the moment the detail opens; cross-window writes broadcast too).
  const [automations, setAutomations] = useState<Automation[]>([]);
  useEffect(() => {
    const load = () => getAutomations().then(setAutomations).catch(() => {});
    load();
    window.addEventListener(AUTOMATIONS_CHANGED, load);
    return () => window.removeEventListener(AUTOMATIONS_CHANGED, load);
  }, []);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editValue, setEditValue] = useState("");
  // Clicking Delete inside the row's ⋮ menu closes the menu and opens an explicit
  // confirmation dialog (matching project deletion) so users never wonder whether the click registered.
  // Archive stays one-click and reversible.
  const [deleteTarget, setDeleteTarget] = useState<{ session: SessionInfo; title: string } | null>(null);
  // The open row-actions ⋮ menu (one at a time). Fixed-position, not absolute: the expanded
  // accordion group clips overflow (its rounded fill), so an absolute popover on its lower rows
  // would be cut off — same constraint as SlackDetail's person picker.
  const [rowMenu, setRowMenu] = useState<{
    id: string;
    top: number;
    left: number;
    anchor: HTMLElement;
  } | null>(null);
  const closeRowMenu = () => {
    setRowMenu(null);
  };
  const openRowMenu = (id: string, anchor: HTMLElement) => {
    setRowMenu({ ...rowMenuFromAnchor(id, anchor), anchor });
  };
  useEffect(() => {
    if (!deleteTarget) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setDeleteTarget(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [deleteTarget]);
  useEffect(() => {
    if (!rowMenu) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && closeRowMenu();
    // Scrolling an ANCESTOR of the anchor row detaches the fixed menu from it — dismiss.
    // Filter by containment: unrelated scrollers (the transcript auto-follow during a
    // streaming turn fires constantly) must not close the menu.
    const onScroll = (e: Event) => {
      const t = e.target;
      if (t === document || (t instanceof Node && t.contains(rowMenu.anchor))) closeRowMenu();
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("scroll", onScroll, true);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("scroll", onScroll, true);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rowMenu]);
  const [showArchived, setShowArchived] = useState(false);
  // Surfaced + enabled personas drive the surface list + family-aware behavior.
  // Refetched on the personas-changed event so an enable/install/delete in Settings
  // shows up here immediately (no page refresh).
  const [personas, setPersonas] = useState<Persona[] | null>(null);
  useEffect(() => {
    const load = () =>
      getPersonas()
        .then(setPersonas)
        .catch(() => setPersonas(null));
    load();
    window.addEventListener(PERSONAS_CHANGED, load);
    return () => window.removeEventListener(PERSONAS_CHANGED, load);
  }, []);
  const personaOf = (id: string) => personas?.find((p) => p.id === id);

  // Sidebar layout (§7): "grouped" = the per-persona accordion; "flat" = a single ungrouped list
  // (Pinned + Recent). Read the persisted preference on load; ABSENT falls back by the
  // Personas flag — with personas hidden for launch, a per-persona accordion groups by
  // a concept the user can't see, so the default is the flat chronological list
  // (owner call 2026-07-20). An explicit stored choice always wins.
  const defaultLayout: "flat" | "grouped" = showPersonas() ? "grouped" : "flat";
  const [layout, setLayout] = useState<"flat" | "grouped">(defaultLayout);
  // Sessions shown per group before "Show more" — Settings ▸ Appearance ▸ Sidebar.
  const [peek, setPeek] = useState(5);
  useEffect(() => {
    getSettings()
      .then((s) => {
        setLayout(
          s.nav_layout === "flat" ? "flat" : s.nav_layout === "grouped" ? "grouped" : defaultLayout,
        );
        if (s.sessions_peek) setPeek(s.sessions_peek);
      })
      .catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const setGroupBy = (next: "flat" | "grouped") => {
    setLayout(next);
    setNavLayout(next).catch(() => {});
  };
  // Chronological RECENT list: cap at RECENT_PEEK with a Show more/less toggle so the sidebar
  // doesn't grow unbounded.
  const RECENT_PEEK = 4;
  const [recentExpanded, setRecentExpanded] = useState(false);
  // Step 8 (D19): the 「最近」 group header folds its list away (WorkBuddy's `Tasks (1) ⌄`).
  // Presentation state only — it never touches which sessions exist or which one is open.
  const [recentCollapsed, setRecentCollapsed] = useState(false);
  // The RECENT-header group/filter popover (§20). Filter = show only these personas (empty = all).
  const [groupMenuOpen, setGroupMenuOpen] = useState(false);
  const [filterPersonas, setFilterPersonas] = useState<Set<string>>(new Set());
  const toggleFilterPersona = (id: string) =>
    setFilterPersonas((prev) => {
      const next = new Set(prev);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });
  const personaVisible = (agent: string) =>
    filterPersonas.size === 0 || filterPersonas.has(agent);

  // Sessions of a DISABLED persona are orphans: the app's fallback bounces back to Cowork when
  // they're selected (the surface is hidden), and disabling a persona archives its sessions in
  // the product flow. Show them in neither Recent nor the grouped layout — dead rows that
  // flash-and-revert on click are exactly the confusion this prevents. An agent absent from the
  // loaded persona list is NOT treated as disabled (can't confirm it) — it stays visible so no
  // reachable session gets orphaned by a sparse fixture. Before personas load, fall back to the
  // legacy surface flags (cowork always visible).
  const personaEnabled = (agent: string): boolean => {
    if (personas) {
      const p = personas.find((x) => x.id === agent);
      return p ? Boolean(p.enabled) : true;
    }
    return agent === "cowork" || Boolean(props.surfaces[agent as keyof SurfaceVisibility]);
  };

  // Which accordion body is expanded. Decoupled from the active session (props.agent): expanding
  // a persona BROWSES its sessions without switching the chat area. Selecting a session or "New
  // session" is what switches (and re-opens that persona). Falls back to the active persona.
  const [openKey, setOpenKey] = useState<string | null>(props.agent);
  useEffect(() => setOpenKey(props.agent), [props.agent]);
  const browseKey = openKey ?? props.agent; // the persona whose sessions the body shows

  // Per-project collapse + "Show more". The active workspace's folder is open by default; toggling
  // any folder flips it (XOR). `projShowAll` lifts the peek cap for a given folder;
  // `personaShowAll` does the same for a (non-project) persona's flat session list.
  const [projToggled, setProjToggled] = useState<Set<string>>(new Set());
  const [projShowAll, setProjShowAll] = useState<Set<string>>(new Set());
  const [personaShowAll, setPersonaShowAll] = useState<Set<string>>(new Set());
  const toggleSet = (set: Set<string>, key: string) => {
    const next = new Set(set);
    next.has(key) ? next.delete(key) : next.add(key);
    return next;
  };

  // The assistant has its own fixed doorway. Keep the full collection for global
  // attention and search; exclude it only from ordinary navigation projections.
  const navigationSessions = props.sessions.filter(
    row => !row.assistant_id && !isAssistantSession(row.session_id),
  );

  // Pinned sessions across ALL personas — the cross-persona band at the top (manual pins only).
  const pinnedSessions = navigationSessions.filter(
    (s) => s.pinned && !s.session_id.startsWith("__") && !s.archived,
  );
  // §31 (revised 2026-07-21): mention-spawned sessions list chronologically in Recent like any
  // other session — the OriginIcon in the row's indicator cluster marks where they came from.
  // The separate collapsed "From Slack" band hid fresh mentions below week-old sessions.
  // A row in the account menu (§26): closes the menu, then runs the destination.
  const appMenuItem = (
    icon: IconName,
    label: string,
    onClick: () => void,
    active?: boolean,
    trailing?: ReactNode,
    testId?: string,
  ) => (
    <button
      className={
        "w-full flex items-center gap-2.5 px-3 py-1.5 text-body text-left " +
        (active ? "text-ink bg-paper" : "hover:bg-paper")
      }
      data-testid={testId}
      onClick={() => {
        setAppMenuOpen(false);
        onClick();
      }}
    >
      <Icon name={icon} size={15} className="shrink-0 text-muted" />
      <span className="flex-1 truncate">{label}</span>
      {/* aria-hidden: the badge/shortcut must not leak into the accessible name (the old
          Inbox row's name-includes-the-badge-count nuisance, not repeated). */}
      {trailing != null && <span aria-hidden>{trailing}</span>}
    </button>
  );

  // Display identity for the account row: optional AIKDNA ID session when signed in,
  // otherwise calm local-mode status.
  const wallSignedIn = !!((wall?.auth_available ?? wall?.enabled) && wall?.signed_in);
  const signedIn = wallSignedIn;
  const accountEmail = wallSignedIn ? wall!.email : "";
  const accountName = accountEmail
    ? accountEmail.split("@")[0].replace(/^./, (c) => c.toUpperCase())
    : "";

  // Roll the per-session attention/liveness up to the persona header and the footer Inbox: the
  // accent count bubbles (sum), the liveness dot aggregates (working wins over sleeping).
  const attnByPersona = new Map<string, number>();
  const liveByPersona = new Map<string, "working" | "sleeping">();
  let totalAttention = 0;
  for (const s of props.sessions) {
    if (s.session_id.startsWith("__") || s.archived) continue;
    const a = s.attention || 0;
    if (a > 0) {
      attnByPersona.set(s.agent, (attnByPersona.get(s.agent) || 0) + a);
      totalAttention += a;
    }
    if (s.liveness === "working") liveByPersona.set(s.agent, "working");
    else if (s.liveness === "sleeping" && liveByPersona.get(s.agent) !== "working")
      liveByPersona.set(s.agent, "sleeping");
  }

  // Body data is keyed to the BROWSED persona (only one body renders at a time). Pinned sessions are
  // EXCLUDED here: they live in the cross-persona Pinned band only, so they don't repeat inside the
  // persona group / project list (matching the flat layout's Recent, which also drops pinned).
  const all = navigationSessions.filter((s) => s.agent === browseKey && !s.session_id.startsWith("__"));
  const mine = all.filter((s) => !s.archived && !s.pinned);
  const archived = all.filter((s) => s.archived);
  // Only PROJECT-SCOPED personas group sessions by project (git-bound Code, project-bound Ops).
  // Scratch/deliverable conversations are orphan (each has its own per-conversation scratch dir),
  // so they list flat. Workspace-aware (not id-aware) — any git/project persona gets Projects.
  const workspaceSurface = isProjectScoped(personaOf(browseKey));

  // Search now lives in the SearchModal (command-palette overlay), so the sidebar lists never filter
  // in place — these stay constant and the `.filter(matches)` / `normalizedQuery ? …` call sites
  // below are intentional no-ops kept to avoid churn.
  const normalizedQuery = "";
  const matches = (_s: SessionInfo) => true;

  // Recent = every non-pinned, non-archived, real session of an ENABLED persona
  // (newest first by updated_at; missing timestamps keep store order), search-filtered.
  // Sessions of disabled personas are excluded — they can't be opened (the app falls back
  // to Cowork when a hidden surface's session is selected), so listing them would only
  // produce dead rows that bounce back on click.
  const recentSessions = [...navigationSessions]
    .filter((s) => !s.archived && !s.session_id.startsWith("__") && !s.pinned)
    .filter((s) => personaVisible(s.agent))
    .filter((s) => personaEnabled(s.agent))
    .filter(matches)
    .sort((a, b) => (b.updated_at || "").localeCompare(a.updated_at || ""));

  // Row actions live behind ONE ⋮ kebab per row (FB-011: four hover icons read as clutter) —
  // the menu offers Rename · Pin/Unpin · Archive/Unarchive · Delete, with the two-step delete
  // confirm kept inside it. Shared by BOTH row styles, so the chronological cardRow offers the
  // same actions as the persona accordion's sessionRow (owner ask 2026-07-09).
  const rowActions = (s: SessionInfo, title: string) => {
    const menuOpen = rowMenu?.id === s.session_id;
    const item = (testid: string, icon: IconName, label: string, onClick: () => void) => (
      <button
        className="w-full flex items-center gap-2 px-2.5 py-1.5 text-caption text-left hover:bg-paper"
        data-testid={testid}
        role="menuitem"
        onClick={() => {
          closeRowMenu();
          onClick();
        }}
      >
        <Icon name={icon} size={13} className="shrink-0 text-muted" />
        <span className="flex-1">{label}</span>
      </button>
    );
    return (
      /* **一条共用的行菜单**（W25 前置 · 第 68 回合）：那颗 `⋮` 与那个面板都来自 `./RowMenu`；
         菜单里放哪些项仍由这一行决定（内容原样搬过来，逐字未改）。 */
      <RowKebab
        open={menuOpen}
        label={t("shell.sessionActions")}
        testId="row-menu"
        onToggle={closeRowMenu}
        onOpenAt={(anchor) => openRowMenu(s.session_id, anchor)}
      >
        {menuOpen && (
          <RowMenuPanel top={rowMenu!.top} left={rowMenu!.left} onClose={closeRowMenu}>
              {item("row-menu-rename", "pencil", t("shell.rename"), () => {
                setEditingId(s.session_id);
                setEditValue(title);
              })}
              {item("row-menu-pin", "pin", s.pinned ? t("shell.unpin") : t("shell.pin"), () =>
                props.onTogglePin(s.session_id, !s.pinned),
              )}
              {item("row-menu-archive", "archive", s.archived ? t("shell.unarchive") : t("shell.archive"), () =>
                props.onArchiveSession(s.session_id, !s.archived),
              )}
              <div className="h-px bg-line my-1 mx-2" />
              <button
                type="button"
                className="w-full flex items-center gap-2 px-2.5 py-1.5 text-caption text-left text-danger hover:bg-paper"
                data-testid="row-menu-delete"
                role="menuitem"
                onClick={() => {
                  closeRowMenu();
                  setDeleteTarget({ session: s, title });
                }}
              >
                <Icon name="trash" size={13} className="shrink-0" />
                <span className="flex-1">{t("shell.delete")}</span>
              </button>
          </RowMenuPanel>
        )}
      </RowKebab>
    );
  };

  // A compact session row (mock §141 grouped/recent rows): one-line title + right-side indicators,
  // with the ⋮ actions kebab revealed on hover. Used in accordion bodies + grouped cards.
  const sessionRow = (s: SessionInfo, _opts: { showTime?: boolean } = {}) => {
    const title = displaySessionTitle(s.title, t);
    const editing = editingId === s.session_id;
    const active = props.sessionSelectionActive !== false && s.session_id === props.activeSession;
    const commitRename = () => {
      const next = editValue.trim();
      if (next && next !== title) props.onRenameSession(s.session_id, next);
      setEditingId(null);
    };
    return (
      <div
        key={s.session_id}
        aria-current={active ? "page" : undefined}
        className={
          "group flex items-center gap-2 px-2 py-1.5 rounded-lg text-left cursor-pointer " +
          (active
            ? "bg-ink/[0.055]"
            : "hover:bg-panel")
        }
        onClick={() => {
          if (!editing) props.onSelectSession(s.session_id, s.workspace, s.agent);
        }}
      >
        {editing ? (
          <input
            className="flex-1 min-w-0 px-1.5 py-0.5 rounded-md bg-panel border border-accent text-body text-ink outline-none"
            value={editValue}
            autoFocus
            onClick={(e) => e.stopPropagation()}
            onChange={(e) => setEditValue(e.target.value)}
            onBlur={commitRename}
            onKeyDown={(e) => {
              e.stopPropagation();
              if (e.key === "Enter") commitRename();
              else if (e.key === "Escape") setEditingId(null);
            }}
          />
        ) : (
          <>
            <span
              className={
                "min-w-0 flex-1 flex items-center gap-1.5 truncate text-body " +
                (active ? "font-medium text-ink" : "text-ink")
              }
            >
              {s.pinned && <Icon name="pin" size={11} className="text-faint shrink-0" />}
              <span className="truncate" title={rowMenu?.id === s.session_id ? undefined : title}>{title}</span>
            </span>
            <span
              className={
                "flex items-center gap-1.5 shrink-0 group-hover:hidden" +
                (rowMenu?.id === s.session_id ? " hidden" : "")
              }
            >
              <SidebarActivity running={s.liveness === "working"} unread={props.unreadSessions?.has(s.session_id)} testId={`session-activity-${s.session_id}`} />
            </span>
            {rowActions(s, title)}
          </>
        )}
      </div>
    );
  };

  // A single-line card row (mock §141 list-flat, subtitle dropped 2026-07-21): title +
  // right-side indicators, with the ⋮ actions kebab revealed on hover. Shared by the flat
  // layout's Pinned and Recent sections. Personas are disabled for the first release; when
  // they return, surface the persona on hover (e.g. in the row tooltip) — not as a subtitle.
  const cardRow = (s: SessionInfo) => {
    const active = props.sessionSelectionActive !== false && s.session_id === props.activeSession;
    const title = displaySessionTitle(s.title, t);
    const editing = editingId === s.session_id;
    const commitRename = () => {
      const next = editValue.trim();
      if (next && next !== title) props.onRenameSession(s.session_id, next);
      setEditingId(null);
    };
    return (
      <div
        key={s.session_id}
        aria-current={active ? "page" : undefined}
        className={
          "group w-full flex items-center gap-2.5 px-2 py-2 rounded-lg cursor-pointer text-left " +
          (active
            ? "bg-ink/[0.055]"
            : "hover:bg-paper")
        }
        onClick={() => {
          if (!editing) props.onSelectSession(s.session_id, s.workspace, s.agent);
        }}
      >
        {/* No leading glyph on session rows (Rohit's call 2026-07-07: the per-session icon
            read as noise in both grouped and chronological). */}
        {editing ? (
          <input
            className="flex-1 min-w-0 px-1.5 py-0.5 rounded-md bg-panel border border-accent text-body text-ink outline-none"
            value={editValue}
            autoFocus
            onClick={(e) => e.stopPropagation()}
            onChange={(e) => setEditValue(e.target.value)}
            onBlur={commitRename}
            onKeyDown={(e) => {
              e.stopPropagation();
              if (e.key === "Enter") commitRename();
              else if (e.key === "Escape") setEditingId(null);
            }}
          />
        ) : (
          <>
            <span
              className="min-w-0 flex-1 block truncate text-body font-medium"
              title={rowMenu?.id === s.session_id ? undefined : title}
            >
              {title}
            </span>
            <span
              className={
                "flex items-center gap-1.5 shrink-0 group-hover:hidden" +
                (rowMenu?.id === s.session_id ? " hidden" : "")
              }
            >
              <SidebarActivity running={s.liveness === "working"} unread={props.unreadSessions?.has(s.session_id)} testId={`session-activity-${s.session_id}`} />
            </span>
            {rowActions(s, title)}
          </>
        )}
      </div>
    );
  };

  // The cross-persona Pinned band (manual pins only) — icon-free rows. Appears in BOTH layouts
  // (flat list AND accordion), so it's factored here for reuse.
  const pinnedBand = () =>
    pinnedSessions.length > 0 ? (
      <div>
        <div className="px-1.5 text-caption uppercase tracking-[0.07em] text-faint font-semibold mb-1">
          {t("shell.pinnedSection")}
        </div>
        <div className="space-y-0.5">
          {pinnedSessions.map((s) => cardRow(s))}
        </div>
      </div>
    ) : null;

  // UX-023: the Scheduled band — ONE entry per automation (never per run): name +
  // cadence, with the unseen-runs badge. Runs themselves never enter Recent (run
  // sessions are __run__-prefixed and hidden from the sessions list).
  const scheduledBand = () =>
    automations.length > 0 ? (
      <div data-testid="scheduled-band">
        <div className="px-1.5 text-caption uppercase tracking-[0.07em] text-faint font-semibold mb-1">
          {t("shell.scheduledSection")}
        </div>
        <div className="space-y-0.5">
          {automations.map((a) => (
            <button
              key={a.id}
              className="w-full flex items-center gap-2 px-1.5 py-1 rounded-lg text-left hover:bg-paper"
              data-testid={`scheduled-${a.id}`}
              title={a.title}
              onClick={() => props.onOpenAutomation(a.id)}
            >
              <div className="flex-1 min-w-0">
                <div className="text-body text-ink truncate">{a.title}</div>
                <div className="text-caption text-faint truncate">{a.schedule}</div>
              </div>
              <UnseenBadge n={a.unseen_runs || 0} failed={a.unseen_failed} />
            </button>
          ))}
        </div>
      </div>
    ) : null;

  // RECENT header with the group/filter control (§20) — the group toggle moved off the brand bar.
  // "Group by" flips the persona accordion ↔ chronological list; "Filter by coworker" narrows to
  // the checked personas (none checked = all shown).
  // 左栏第二区：会话（spec §1.1）。**代码里按"会话区"命名**；屏幕上的字面也已是「会话」
  // ——`shell.recent` 的**值**已改（英文同一处改 "Conversations"）；键名保持不动（改名属另一件事）。
  const sessionsHeader = () => {
    const filterPersonaList = (personas || []).filter(
      (p) => (p.enabled && p.surfaced) || agentsWithSessions.has(p.id),
    );
    return (
    <div className="relative flex items-center justify-between px-1.5 mb-1" data-testid="recent-header">
      {/* Step 8 (D19): the group header now says how many conversations it heads and folds
          itself away — WorkBuddy's `Tasks (1) ⌄`. The count is the list's own length (the same
          list the rows below come from), never a second tally. */}
      <button
        className="recent-title group flex items-center gap-1 rounded-md px-1 py-0.5 -ml-1 hover:text-ink"
        data-testid="recent-toggle"
        aria-expanded={!recentCollapsed}
        title={recentCollapsed ? t("shell.recentExpand") : t("shell.recentCollapse")}
        onClick={() => setRecentCollapsed((v) => !v)}
      >
        <span className="text-caption uppercase tracking-[0.07em] font-semibold">
          {t("shell.recent")}
        </span>
        <span className="text-caption text-faint tabular-nums" data-testid="recent-count">
          ({recentSessions.length})
        </span>
        <Icon
          name={recentCollapsed ? "chevronRight" : "chevronDown"}
          size={13}
          className="text-faint shrink-0"
        />
      </button>
      <div className="flex items-center gap-0.5">
        {/* Search is in the account menu; this control filters the recent list. */}
        <button
          className="w-6 h-6 grid place-items-center rounded-md text-faint hover:text-ink hover:bg-paper -mr-1"
          title={t("shell.groupFilter")}
          aria-label={t("shell.groupFilter")}
          onClick={() => setGroupMenuOpen((v) => !v)}
        >
          <Icon name="sliders" size={14} />
        </button>
      </div>
      {groupMenuOpen && (
        <>
          <div className="fixed inset-0 z-40" onClick={() => setGroupMenuOpen(false)} />
          <div
            className="absolute right-0 top-7 z-50 w-56 rounded-xl border border-line bg-panel shadow-xl p-1.5"
            role="menu"
            data-testid="group-filter-menu"
          >
            {/* Step 9: `role="menu"` may only own menuitem/menuitemcheckbox/menuitemradio/group/
                separator. The labels and the plain buttons that used to sit directly inside it
                made axe fail `aria-required-children` (impact: critical) the moment the menu was
                open — a state none of the three gates had ever looked at. The labels now live in
                a named `group` and are hidden from the tree (the group already says the name),
                and every clickable row carries the role it actually behaves like. */}
            <div role="group" aria-label={t("shell.groupBy")}>
              <div aria-hidden="true" className="px-2 pt-1 pb-1 text-caption uppercase tracking-[0.06em] text-faint font-semibold">
                {t("shell.groupBy")}
              </div>
              {([["grouped", t("shell.groupPersona")], ["flat", t("shell.groupChronological")]] as ["flat" | "grouped", string][]).map(
                ([key, label]) => (
                  <button
                    key={key}
                    role="menuitemradio"
                    aria-checked={layout === key}
                    className="w-full flex items-center gap-2 px-2 py-1.5 rounded-lg text-body text-left hover:bg-paper"
                    onClick={() => setGroupBy(key)}
                  >
                    <span className="flex-1">{label}</span>
                    {layout === key && <span className="text-accent text-caption" aria-hidden="true">✓</span>}
                  </button>
                ),
              )}
            </div>
            {filterPersonaList.length > 1 && (
              <>
                <div role="separator" className="my-1 border-t border-line" />
                <div role="group" aria-label={t("shell.filterByCoworker")}>
                  <div className="px-2 pt-1 pb-1 flex items-center justify-between">
                    <span aria-hidden="true" className="text-caption uppercase tracking-[0.06em] text-faint font-semibold">
                      {t("shell.filterByCoworker")}
                    </span>
                    {filterPersonas.size > 0 && (
                      <button
                        role="menuitem"
                        className="text-caption text-accent"
                        onClick={() => setFilterPersonas(new Set())}
                      >
                        {t("shell.clearFilter")}
                      </button>
                    )}
                  </div>
                  <div className="max-h-52 overflow-y-auto">
                    {filterPersonaList.map((p) => {
                      const checked = filterPersonas.has(p.id);
                      return (
                        <button
                          key={p.id}
                          // Step 9: this row IS a checkbox visually (a tick in a box) but said so
                          // to nobody — a screen reader heard a plain button. `menu` is its real
                          // container, so the honest roles are menuitemcheckbox + aria-checked,
                          // which is also what the e2e now asserts on.
                          role="menuitemcheckbox"
                          aria-checked={checked}
                          data-testid={`persona-filter-${p.id}`}
                          className="w-full flex items-center gap-2 px-2 py-1.5 rounded-lg text-body text-left hover:bg-paper"
                          onClick={() => toggleFilterPersona(p.id)}
                        >
                          <span
                            aria-hidden="true"
                            className={
                              "w-3.5 h-3.5 rounded border grid place-items-center shrink-0 text-white " +
                              (checked ? "bg-accent border-accent" : "border-line")
                            }
                          >
                            {checked && <span className="text-caption leading-none">✓</span>}
                          </span>
                          <span className="flex-1 truncate">{p.name}</span>
                        </button>
                      );
                    })}
                  </div>
                  <div aria-hidden="true" className="px-2 pt-1 pb-0.5 text-caption text-faint leading-snug">
                    {t("shell.noneCheckedShowsAll")}
                  </div>
                </div>
              </>
            )}
          </div>
        </>
      )}
    </div>
    );
  };

  // Code/Cowork group by project; Chat is a flat recents list.
  const byProject = useMemo(() => {
    const grouped = new Map<string, SessionInfo[]>();
    for (const s of mine) {
      if (!grouped.has(s.workspace)) grouped.set(s.workspace, []);
      grouped.get(s.workspace)!.push(s);
    }
    return grouped;
  }, [mine]);

  const filteredByProject = useMemo(() => {
    const grouped = new Map<string, SessionInfo[]>();
    for (const [proj, list] of byProject) grouped.set(proj, list.filter(matches));
    return grouped;
  }, [byProject, normalizedQuery]);

  // Projects are tracked PER SURFACE: a folder appears under Code only if it has Code sessions,
  // under Cowork only if it has Cowork sessions (+ the currently-open folder). No cross-bleed.
  const projectOrder: string[] = [];
  const seen = new Set<string>();
  // Pin the active folder at top only when browsing the active persona (else it belongs elsewhere).
  if (props.workspace && browseKey === props.agent) {
    projectOrder.push(props.workspace);
    seen.add(props.workspace);
  }
  for (const s of mine) {
    if (s.workspace && !seen.has(s.workspace)) {
      seen.add(s.workspace);
      projectOrder.push(s.workspace);
    }
  }

  // Surfaced + enabled personas drive the surface list (default persona first); fall back to the
  // static set until loaded. A persona that has live sessions ALWAYS gets a section, surfaced or
  // not — every session must have a home in the grouped layout (a picker preference can hide the
  // persona from New Session, never orphan its conversations). Disabled personas are excluded
  // entirely: their sessions can't be opened (the app bounces to Cowork), so a section of dead
  // rows would only mislead.
  const agentsWithSessions = new Set(
    navigationSessions
      .filter(
        (s) =>
          !s.archived && !s.session_id.startsWith("__") && personaEnabled(s.agent),
      )
      .map((s) => s.agent),
  );
  const visibleSurfaces = (
    personas
      ? personas
          .filter((p) => (p.enabled && p.surfaced) || agentsWithSessions.has(p.id))
          .sort((a, b) => Number(b.default) - Number(a.default)) // default leads
          .map(surfaceFromPersona)
      : SURFACES.filter(
          (s) => s.key === "cowork" || props.surfaces[s.key as keyof SurfaceVisibility],
        ).map((s) => ({ ...s, label: s.label ?? t(s.labelKey!) }))
  ).filter((s) => personaVisible(s.key));

  const isCurrent = (key: string) => props.agent === key; // the active session's persona
  const isExpanded = (key: string) => openKey === key; // its body is open
  // Expand ≠ switch: clicking a header only browses (toggles the accordion). The chat area
  // changes only when a session is selected or "New session" is clicked.
  const onHeaderClick = (key: string) => setOpenKey((k) => (k === key ? null : key));

  // The expanded body for the active surface: a "New session" action, then the project-grouped
  // (or flat) session list, then the archived disclosure.
  const surfaceBody = () => {
    return (
      <div className="space-y-1 px-1.5 pb-2 pt-0.5">
        {/* Body is flush inside the expanded group's fill (provided by the wrapper) so the header +
            its sessions read as one connected block — clear where a group ends and the next begins. */}
        {/* No per-persona "New session" here — the top split button's ▾ already starts a session
            in any persona (it was redundant + the mock's grouped cards don't have it). */}
        {workspaceSurface ? (
          <>
            {/* Codex-style Projects: a "+" header affordance, then collapsible folders whose
                rows carry a right-aligned compact age and truncate to PROJECT_PEEK + "Show more". */}
            <div className="flex items-center justify-between px-1.5 pt-1">
              <span className="text-caption uppercase tracking-[0.07em] text-faint font-semibold">
                {t("shell.projects")}
              </span>
              <button
                className="w-5 h-5 grid place-items-center rounded text-faint hover:text-ink hover:bg-panel"
                title={t("shell.newProject")}
                aria-label={t("shell.newProject")}
                onClick={() => props.onNewProject(browseKey)}
              >
                <Icon name="folderPlus" size={14} />
              </button>
            </div>
            <div className="space-y-0.5">
              {projectOrder.length === 0 && (
                <div className="px-2 py-1.5 text-caption text-faint leading-snug">
                  {t("shell.noProjects")}
                </div>
              )}
              {projectOrder.map((proj) => {
                const list = filteredByProject.get(proj) || [];
                if (normalizedQuery && list.length === 0) return null; // hide non-matching folders while searching
                const isActive = proj === props.workspace;
                // Open the active project by default; if none is active (browsing from another
                // persona), open the most-recent folder so the accordion isn't all-collapsed.
                const activeInOrder = !!props.workspace && projectOrder.includes(props.workspace);
                const defaultOpen = isActive || (!activeInOrder && proj === projectOrder[0]);
                const open = !!normalizedQuery || defaultOpen !== projToggled.has(proj);
                const showAll = !!normalizedQuery || projShowAll.has(proj);
                const shown = showAll ? list : list.slice(0, peek);
                return (
                  <div key={proj}>
                    <div
                      className={
                        "flex items-center gap-1.5 px-1.5 py-1 rounded-lg cursor-pointer select-none hover:bg-panel " +
                        (isActive ? "text-ink" : "text-muted hover:text-ink")
                      }
                      onClick={() => setProjToggled((s) => toggleSet(s, proj))}
                      title={proj}
                    >
                      <Icon name="folder" size={15} className="shrink-0" />
                      <span
                        className={
                          "truncate min-w-0 text-caption " + (isActive ? "font-semibold" : "font-medium")
                        }
                      >
                        {baseName(proj)}
                      </span>
                      {/* Disclosure chevron sits AFTER the name (Codex parity), not leading the row. */}
                      <Icon
                        name={open ? "chevronDown" : "chevronRight"}
                        size={12}
                        className="text-faint shrink-0"
                      />
                    </div>
                    {open &&
                      (list.length > 0 ? (
                        // pl-[19px] aligns each session's name under the folder NAME (folder icon
                        // 15 + gap 6 + row px 6 − session px 8 = 19), per Rohit's clean-column ask.
                        <div className="space-y-0.5 pl-[19px]">
                          {shown.map((s) => sessionRow(s, { showTime: true }))}
                          {!showAll && list.length > peek && (
                            <button
                              className="px-2 py-1 text-caption text-faint hover:text-muted"
                              onClick={() => setProjShowAll((s) => toggleSet(s, proj))}
                            >
                              {t("shell.showMoreCount", { count: list.length - peek })}
                            </button>
                          )}
                        </div>
                      ) : (
                        <div className="px-2 py-1.5 pl-[19px] text-caption text-faint leading-snug">
                          {t("shell.noProjectConversations")}
                        </div>
                      ))}
                  </div>
                );
              })}
            </div>
          </>
        ) : (
          <div className="space-y-0.5">
            {mine.filter(matches).length === 0 ? (
              normalizedQuery ? (
                <div className="px-2 py-1.5 text-caption text-faint leading-snug">
                  {t("shell.noMatching")}
                </div>
              ) : (
                // Actionable empty state (owner direction 2026-09-16): "还没有会话。" told the
                // user nothing they could do. It now names the two moves that are actually on
                // screen — the 新任务 row above, or the composer to the right.
                <div
                  className="px-2 py-1.5 text-caption text-faint leading-snug"
                  data-testid="rail-empty-hint"
                >
                  {t("shell.noConversationsHint")}
                </div>
              )
            ) : (
              <>
                {(personaShowAll.has(browseKey)
                  ? mine.filter(matches)
                  : mine.filter(matches).slice(0, peek)
                ).map((s) => sessionRow(s))}
                {!personaShowAll.has(browseKey) && mine.filter(matches).length > peek && (
                  <button
                    className="px-2 py-1 text-caption text-faint hover:text-muted"
                    onClick={() => setPersonaShowAll((s) => toggleSet(s, browseKey))}
                  >
                    {t("shell.showMoreCount", { count: mine.filter(matches).length - peek })}
                  </button>
                )}
              </>
            )}
          </div>
        )}

        {archived.length > 0 && (
          <div className="mt-2 pt-1.5 border-t border-line">
            <button
              className="w-full flex items-center gap-1.5 px-1.5 py-1 rounded text-caption text-faint hover:text-muted"
              onClick={() => setShowArchived((v) => !v)}
            >
              <Icon name={showArchived ? "chevronDown" : "chevronRight"} size={13} className="shrink-0" />
              {t("shell.archivedCount", { count: archived.length })}
            </button>
            {showArchived && (
              <div className="space-y-0.5 mt-0.5">{archived.filter(matches).map((s) => sessionRow(s))}</div>
            )}
          </div>
        )}
      </div>
    );
  };

  const moreToolsActive = Boolean(
    props.goalsActive ||
    props.scheduledActive ||
    props.integrationsActive ||
    props.employeesActive ||
    props.auditActive,
  );

  return (
    <nav
      className="sidebar flex flex-col min-h-0 bg-panel border-r border-line"
      onMouseLeave={props.onPeekLeave}
    >
      {/* Identity block. Owner direction 2026-09-16 (rail top) put the wordmark and the rail's
          two global tools on ONE row; step 8 (D19) split that row in two, because on desktop the
          single row had to clear the traffic lights (84px) AND carry the pin + wordmark + two
          buttons — wider than the rail, so the last button landed past the divider and was cut in
          half (measured: 276 > 263, reported by the owner against a live screenshot).
          Row 1 = pin (left) + Search / Notifications (right), and it is the row that takes the
          traffic-light inset. The pin keeps the exact position of the collapsed reveal button
          (.nav-pin-btn / .nav-reveal-btn), so peeking the nav still lands it under the cursor.
          Row 2 = the wordmark on the rail's natural left edge, wearing the SAME mark as the boot
          splash (one symbol, one source) with the disc dropped (variant="ink").
          Both tools drive state the rail already had — the one `SearchModal` and the one Inbox;
          no second search, no second inbox. data-tauri-drag-region drags the window. */}
      <div className="brand px-3.5 pb-2 flex flex-col gap-1.5" data-tauri-drag-region>
        {/* Row 1 (step 8 / D19): the collapse control on the left, the rail's two global tools
            on the right. This row — and only this row — carries the desktop traffic-light
            inset, so the tools end inside the rail instead of over the divider. */}
        <div className="brand-tools-row" data-tauri-drag-region>
          {/* Collapse (dock) / pin the sidebar. ⌘B mirrors this. */}
          {props.onCollapse && (
            <button
              className="nav-pin-btn w-7 h-7 grid place-items-center rounded-md text-faint hover:text-ink hover:bg-paper shrink-0"
              title={props.collapsed ? t("shell.dockSidebar") : t("shell.collapseSidebar")}
              aria-label={props.collapsed ? t("shell.dockSidebarAria") : t("shell.collapseSidebarAria")}
              onClick={props.onCollapse}
            >
              {/* Step 14 (D25), owner direction 2026-09-17: "左侧 红绿灯右侧的图标太小了，大小
                  应该和右侧我们刚才确定的图标大小一致". Step 13 settled the conversation header's
                  three action icons at 18px, and row 1 here is the same kind of corner control, so
                  it wears the same size. The hit area stays 28×28 — it is the GLYPH that grows, and
                  the axis contract (row centre == `--overlay-top-axis`, ±1px) does not move because
                  the row was already 28px tall (the pin set that). */}
              <Icon name="sidebar" size={18} />
            </button>
          )}
          <span className="flex-1" />
          <div className="flex items-center gap-0.5 shrink-0" data-testid="rail-top-tools">
          {/* Notifications (step 16, D30) — shared viewport-clamped bell menu for Inbox & Update Center. */}
          <NotificationBellMenu
            totalAttention={totalAttention}
            onOpenInbox={props.onOpenInbox}
            onOpenUpdateCenter={props.onOpenUpdateCenter}
            buttonClassName="rail-tool-btn relative w-7 h-7 grid place-items-center rounded-md text-faint hover:text-ink hover:bg-paper"
            iconSize={18}
            align="right"
            testId="rail-top-notify"
          />
          {(props.companionEdge ?? DEFAULT_PRODUCT_CAPABILITIES.companion_edge).show_sidebar_entry && (
            <button
              className="rail-tool-btn w-7 h-7 grid place-items-center rounded-md text-faint hover:text-ink hover:bg-paper focus-visible:ring-2 focus-visible:ring-ink"
              title={t("tasks.title")}
              aria-label={t("tasks.title")}
              aria-pressed={props.tasksActive}
              data-testid="rail-top-phone"
              onClick={props.onOpenTasks}
            >
              <Icon name="phone" size={18} />
            </button>
          )}
        </div>
        </div>
      </div>

      {/* The mode switch (owner direction 2026-09-17, D20): KDNA | WORK, directly under the
          wordmark and ABOVE the navigation rows. It is rendered from the header block, not from
          the scrolling navigation, so a long 「最近」 list can never push it out of view.
          KDNA is on the left and WORK on the right (owner's order) and WORK is what a cold start
          shows. Its two segments are the rail's ONE door to each mode — see D12 rev, which retired
          the 「KDNA 资产」 nav row it replaced. */}
      <RailModeSwitch mode={props.mode} onChange={props.onModeChange} />

      {/* Work actions belong strictly to Work Mode. */}
      {props.mode === "work" && (
        <>
          {props.onOpenAssistant && (
            <button
              type="button"
              data-testid="nav-super-assistant"
              className={"assistant-nav" + (props.assistantActive ? " is-active" : "")}
              aria-current={props.assistantActive ? "page" : undefined}
              onClick={props.onOpenAssistant}
            >
              <span className="assistant-nav-icon" aria-hidden="true">
                <BrandMark size={20} mode="static" variant="ink" cropped accentCore />
              </span>
              <span className="assistant-nav-label">
                <strong>{props.assistantName || t("superAssistant.role")}</strong>
                {props.assistantName && <small>{t("superAssistant.role")}</small>}
              </span>
            </button>
          )}
          <NewTaskRow
            personas={personas}
            current={props.agent}
            active={props.newTaskActive}
            onNew={props.onNewSession}
            onManage={props.onManagePersonas}
          />
        </>
      )}

      {/* KDNA Mode: 3 clean primary items — Judgment Asset Library, + Creation Studio, Fragmented Notes */}
      {props.mode === "kdna" && (
        <div className="px-2.5 mt-2 space-y-1">
          <button
            type="button"
            className={
              "w-full flex items-center gap-2.5 px-2.5 py-2 rounded-lg text-body text-left hover:bg-paper hover:text-ink focus-visible:ring-2 focus-visible:ring-accent " +
              (props.kdnaActiveView === "manage" ? "text-ink bg-ink/[0.055] font-medium" : "text-muted")
            }
            data-testid="nav-kdna-library"
            aria-current={props.kdnaActiveView === "manage" ? "page" : undefined}
            onClick={() => props.onNavigateKdna?.("manage")}
          >
            <Icon name="file" size={15} className="shrink-0" />
            <span className="flex-1 truncate">{t("kdnaSpace.pillarLibrary")}</span>
          </button>
          <button
            type="button"
            className={
              "w-full flex items-center gap-2.5 px-2.5 py-2 rounded-lg text-body text-left hover:bg-paper hover:text-ink focus-visible:ring-2 focus-visible:ring-accent " +
              (props.kdnaActiveView === "create" ? "text-ink bg-ink/[0.055] font-medium" : "text-muted")
            }
            onClick={() => (props.onCreateKdna ? props.onCreateKdna() : props.onNavigateKdna?.("create"))}
            data-testid="nav-kdna-create"
            aria-current={props.kdnaActiveView === "create" ? "page" : undefined}
          >
            <Icon name="plus" size={15} className="shrink-0" />
            <span className="flex-1 truncate">{t("kdnaSpace.pillarStudio")}</span>
          </button>
          <button
            type="button"
            className={
              "w-full flex items-center gap-2.5 px-2.5 py-2 rounded-lg text-body text-left hover:bg-paper hover:text-ink focus-visible:ring-2 focus-visible:ring-accent " +
              (props.kdnaActiveView === "notes" ? "text-ink bg-ink/[0.055] font-medium" : "text-muted")
            }
            data-testid="nav-kdna-notes"
            aria-current={props.kdnaActiveView === "notes" ? "page" : undefined}
            onClick={() => props.onNavigateKdna?.("notes")}
          >
            <Icon name="sparkle" size={15} className="shrink-0" />
            <span className="flex-1 truncate">{t("kdnaSpace.pillarNotes")}</span>
          </button>
          <button type="button"
            className={"w-full flex items-center gap-2.5 px-2.5 py-2 rounded-lg text-body text-left hover:bg-paper hover:text-ink focus-visible:ring-2 focus-visible:ring-accent " +
              (props.kdnaActiveView === "insights" ? "text-ink bg-ink/[0.055] font-medium" : "text-muted")}
            data-testid="nav-kdna-insights"
            aria-current={props.kdnaActiveView === "insights" ? "page" : undefined}
            onClick={() => props.onNavigateKdna?.("insights")}>
            <Icon name="sparkle" size={15} className="shrink-0" />
            <span className="flex-1 truncate">{t("kdnaSpace.pillarInsights")}</span>
            {!!props.kdnaPendingInsights && <span className="text-caption" aria-label={t("kdnaLibrary.real.soulAssetCandidates",{count:props.kdnaPendingInsights})}>{props.kdnaPendingInsights}</span>}
          </button>
        </div>
      )}

      {props.mode === "kdna" && (
        <div className="flex-1 min-h-0 overflow-y-auto px-2.5 mt-4 pb-2" data-testid="kdna-navigation">
          <div className="border-t border-line/60 pt-3">
            <div className="px-2.5 mb-2 text-caption text-faint font-medium">{t("kdnaSpace.recent")}</div>
            {!visibleKdnaRecent.length && (
              <p className="px-2.5 text-caption text-muted leading-relaxed">{t("kdnaSpace.noRecent")}</p>
            )}
            <div className="space-y-0.5">
              {visibleKdnaRecent.map((asset, idx) => {
                const displayTitle = humanizeKdnaAssetTitle(asset.name, asset.path, isZh);
                const isActiveReaderAsset =
                  props.kdnaActiveView === "reader" &&
                  (kdnaReaderState.activePath ? kdnaReaderState.activePath === asset.path : idx === 0);
                return (
                  <div
                    key={asset.path}
                    className={
                      "group flex items-center gap-1 rounded-lg " +
                      (isActiveReaderAsset
                        ? "bg-ink/[0.055] text-ink font-medium"
                        : "text-muted hover:bg-paper hover:text-ink")
                    }
                    data-testid="kdna-recent-row"
                    data-active={isActiveReaderAsset ? "true" : "false"}
                  >
                    <button
                      type="button"
                      className="flex-1 min-w-0 flex items-center gap-2 px-2.5 py-2 text-left text-body rounded-lg focus-visible:ring-2 focus-visible:ring-accent"
                      aria-current={isActiveReaderAsset ? "page" : undefined}
                      onClick={() => props.onOpenKdnaAsset?.(asset.path)}
                      title={displayTitle}
                    >
                      <Icon name="file" size={14} className="shrink-0" />
                      <span className="truncate">{displayTitle}</span>
                    </button>
                    <button
                      type="button"
                      className="shrink-0 w-6 h-6 mr-1 grid place-items-center rounded-md text-faint hover:text-ink hover:bg-panel opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 transition-opacity"
                      aria-label={t("kdnaReader.recentShelfRemove")}
                      title={t("kdnaReader.recentShelfRemove")}
                      data-testid="kdna-recent-remove"
                      onClick={(event) => {
                        event.stopPropagation();
                        setDismissedKdnaRecent((prev) => new Set(prev).add(asset.path));
                        window.dispatchEvent(
                          new CustomEvent(KDNA_CLOSE_RECENT_EVENT, { detail: { path: asset.path } }),
                        );
                      }}
                    >
                      <Icon name="x" size={12} />
                    </button>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      )}

      {props.mode === "work" && (
      <div className="flex-1 overflow-y-auto px-2.5 mt-3 pb-2">
        <div className="space-y-4">
          {pinnedBand()}
          <ProjectNavigation state={projects.state} view={projectView} onRefresh={projects.reload}
            onCreateProject={props.onCreateProject}
            onDetails={props.onOpenProjectDetails}
            onProjectDeleted={props.onProjectDeleted}
            onProjectRenamed={props.onProjectRenamed}
            selected={props.projectSelection || null}
            onOpen={(id, taskId, memberId) => {
              // 点**员工行** ⇒ 进"员工界面"（Owner 20:5x 定稿）。会话绑定留待下一步，
              // 现在如实进那一屏（那个人 ＋ 他手上的活），不用假会话顶替。
              if (memberId) { props.onOpenProject?.(id, undefined, memberId); return; }
              const task = projectView?.projects.find(p => p.id === id)?.taskItems?.find(t => t.id === taskId);
              const session = props.sessions.find(s => s.session_id === task?.session_id);
              if (session) props.onSelectSession(session.session_id, session.workspace, session.agent);
              else props.onOpenProject?.(id, taskId);
            }} />
          {scheduledBand()}
          <div>
            {sessionsHeader()}
            {props.sessionOperationError && <div ref={sessionOperationErrorRef} role="alert" tabIndex={-1} data-testid="session-operation-error"
              className="mx-2 mb-2 rounded-lg border border-line px-2.5 py-2 text-caption text-ink break-words">
              <div className="flex items-start gap-2">
                <span className="min-w-0 flex-1 font-medium">{props.sessionOperationError.title}</span>
                {props.onDismissSessionOperationError && <button type="button" aria-label={t("common.dismiss")}
                  className="shrink-0 text-muted hover:text-ink" onClick={props.onDismissSessionOperationError}>
                  <Icon name="x" size={13} />
                </button>}
              </div>
              <p className="mt-1 leading-relaxed">{props.sessionOperationError.text}</p>
            </div>}
            {!recentCollapsed && (layout === "grouped" ? (
            <div className="space-y-1.5">
              {visibleSurfaces.map((s) => {
                const expanded = isExpanded(s.key);
                return (
                  // When expanded, the wrapper carries the recessed fill so the header sits INSIDE
                  // the block with its sessions (one connected group). Collapsed = a plain row.
                  <div
                    key={s.key}
                    className={expanded ? "rounded-xl bg-paper/70 overflow-hidden" : ""}
                  >
                    <div
                      className={
                        "flex items-center gap-2.5 px-2 py-2 cursor-pointer select-none " +
                        (expanded
                          ? ""
                          : isCurrent(s.key)
                            ? "rounded-lg bg-paper"
                            : "rounded-lg hover:bg-paper")
                      }
                      onClick={() => onHeaderClick(s.key)}
                    >
                      <span
                        className={
                          "min-w-0 flex-1 truncate text-body " +
                          (isCurrent(s.key) ? "font-semibold text-ink" : "font-medium text-ink")
                        }
                      >
                        {s.label}
                      </span>
                      <LiveDot state={liveByPersona.get(s.key)} />
                      <AttnBadge n={attnByPersona.get(s.key) || 0} />
                      {/* Persona configuration moved to Settings ▸ Personas (Rohit's call
                          2026-07-07) — the per-group gear read as clutter here. */}
                      <Icon
                        name={expanded ? "chevronDown" : "chevronRight"}
                        size={15}
                        className="text-faint shrink-0"
                      />
                    </div>
                    {expanded && surfaceBody()}
                  </div>
                );
              })}
            </div>
            ) : (
            <div className="space-y-0.5">
              {recentSessions.length === 0 ? (
                normalizedQuery ? (
                  <div className="px-2 py-1.5 text-caption text-faint leading-snug">
                    {t("shell.noMatching")}
                  </div>
                ) : (
                  <div
                    className="px-2 py-1.5 text-caption text-faint leading-snug"
                    data-testid="rail-empty-hint"
                  >
                    {t("shell.noConversationsHint")}
                  </div>
                )
              ) : (
                <>
                  {(recentExpanded
                    ? recentSessions
                    : recentSessions.slice(0, RECENT_PEEK)
                  ).map((s) => cardRow(s))}
                  {recentSessions.length > RECENT_PEEK && (
                    <button
                      className="w-full text-left px-2 py-1.5 text-caption text-muted hover:text-ink"
                      onClick={() => setRecentExpanded((v) => !v)}
                    >
                      {recentExpanded
                        ? t("shell.showLess")
                        : t("shell.showMore", { count: recentSessions.length - RECENT_PEEK })}
                    </button>
                  )}
                </>
              )}
            </div>
            ))}
          </div>
          <details
            className="mt-2 pt-2 border-t border-line/60"
            data-testid="nav-more-tools"
            open={moreToolsActive ? true : undefined}
          >
            <summary
              className="list-none cursor-pointer select-none flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-caption font-medium text-muted hover:bg-paper hover:text-ink"
              data-testid="nav-more-tools-summary"
              aria-label={moreToolsActive ? t("shell.moreToolsActive") : t("shell.moreTools")}
            >
              <Icon name="moreHorizontal" size={14} className="shrink-0" />
              <span className="flex-1 truncate">{t("shell.moreTools")}</span>
              {moreToolsActive && (
                <span
                  className="w-1.5 h-1.5 rounded-full bg-accent shrink-0"
                  data-testid="nav-more-tools-dot"
                  aria-hidden="true"
                />
              )}
            </summary>
            <div className="mt-1 space-y-0.5">
              <button
                type="button"
                className={
                  "w-full flex items-center gap-2.5 px-2.5 py-2 rounded-lg text-body text-left hover:bg-paper hover:text-ink " +
                  (props.goalsActive ? "text-ink bg-paper" : "text-muted")
                }
                data-testid="nav-goals"
                onClick={props.onOpenGoals}
              >
                <Icon name="branch" size={15} className="shrink-0" />
                <span className="flex-1">{t("shell.goals")}</span>
              </button>
              <button
                type="button"
                className={
                  "w-full flex items-center gap-2.5 px-2.5 py-2 rounded-lg text-body text-left hover:bg-paper hover:text-ink " +
                  (props.scheduledActive ? "text-ink bg-paper" : "text-muted")
                }
                data-testid="nav-automations"
                onClick={props.onOpenScheduled}
              >
                <Icon name="clock" size={15} className="shrink-0" />
                <span className="flex-1">{t("shell.automations")}</span>
              </button>
              <button
                type="button"
                className={
                  "w-full flex items-center gap-2.5 px-2.5 py-2 rounded-lg text-body text-left hover:bg-paper hover:text-ink " +
                  (props.integrationsActive ? "text-ink bg-paper" : "text-muted")
                }
                data-testid="nav-connectors"
                onClick={props.onOpenIntegrations}
              >
                <Icon name="plug" size={15} className="shrink-0" />
                <span className="flex-1">{t("shell.connectors")}</span>
              </button>
              <div data-testid="employees-zone" role="group" aria-label={t("shell.employees")}>
                <button
                  type="button"
                  className={
                    "w-full flex items-center gap-2.5 px-2.5 py-2 rounded-lg text-body text-left hover:bg-paper hover:text-ink " +
                    (props.employeesActive ? "text-ink bg-paper" : "text-muted")
                  }
                  data-testid="nav-employees"
                  onClick={props.onOpenEmployees}
                >
                  <Icon name="person" size={15} className="shrink-0" />
                  <span className="flex-1">{t("shell.employees")}</span>
                </button>
              </div>
              <button
                type="button"
                className={
                  "w-full flex items-center gap-2.5 px-2.5 py-2 rounded-lg text-body text-left hover:bg-paper hover:text-ink " +
                  (props.auditActive ? "text-ink bg-paper" : "text-muted")
                }
                data-testid="nav-audit"
                onClick={props.onOpenAudit}
              >
                <Icon name="audit" size={15} className="shrink-0" />
                <span className="flex-1">{t("shell.activity")}</span>
              </button>
            </div>
          </details>
        </div>
      </div>
      )}

      {/* Account identity and settings live here; Inbox is reached through the top bell. */}
      <div className="px-2.5 py-2 border-t border-line">
        <div className="relative">
          {appMenuOpen && (
            <>
              <div className="fixed inset-0 z-30" onClick={() => setAppMenuOpen(false)} />
              <div
                className="absolute z-40 bottom-full left-0 right-0 mb-1 rounded-xl border border-line bg-panel shadow-2xl py-1"
                data-testid="account-menu"
                role="menu"
              >
                {signedIn ? (
                  <div
                    className="px-3 py-1.5 mb-1 text-caption text-faint truncate border-b border-line"
                    title={accountEmail}
                  >
                    {accountEmail}
                  </div>
                ) : (
                  <div className="px-3 py-1.5 text-caption text-faint border-b border-line">
                    {t("shell.localMode")}
                  </div>
                )}
                {appMenuItem("search", t("shell.search"), () => setSearchModalOpen(true), false)}
                {appMenuItem(
                  "shield",
                  signedIn ? t("shell.settingsAccount") : t("shell.signInOptional"),
                  props.onOpenAccount ?? props.onManage,
                  false,
                )}
                <div className="h-px bg-line my-1 mx-2" />
                {appMenuItem(
                  "gear",
                  t("shell.settings"),
                  props.onManage,
                  false,
                  <span className="text-caption text-faint">⌘ ,</span>,
                )}
                {props.onOpenMemory && appMenuItem("sparkle", t("shell.settingsMemory"), props.onOpenMemory, false)}
                <div className="h-px bg-line my-1 mx-2" />
                {appMenuItem(
                  "download",
                  appVersion ? t("shell.appVersion", { version: appVersion }) : t("shell.updateCenter"),
                  props.onOpenUpdateCenter,
                  props.updateCenterActive,
                  hasPendingUpdate ? (
                    <span
                      className="inline-flex items-center gap-1.5 text-caption text-danger font-medium shrink-0"
                      data-testid="account-menu-update-badge"
                    >
                      <span className="w-1.5 h-1.5 rounded-full bg-danger shrink-0" aria-hidden />
                      <span>{t("shell.updateAvailableShort", { version: availableUpdate!.version })}</span>
                    </span>
                  ) : undefined,
                  "account-menu-version",
                )}
                {wallSignedIn && (
                  <>
                    <div className="h-px bg-line my-1 mx-2" />
                    {appMenuItem("signOut", t("shell.signOut"), async () => {
                      if (signingOut) return;
                      setSigningOut(true); setAccountActionError("");
                      const result = await wallLogout().catch(() => null);
                      setSigningOut(false);
                      if (result?.ok && !result.vault_unavailable) announceWallChanged(true);
                      else setAccountActionError(t("account.signOutFailed"));
                    })}
                  </>
                )}
              </div>
            </>
          )}

          <button
            className={
              "w-full flex items-center gap-2 px-2.5 py-2 rounded-lg text-body text-left " +
              (appMenuOpen ? "bg-paper text-ink" : "hover:bg-paper")
            }
            data-testid="account-row"
            onClick={() => {
              if (!appMenuOpen) refreshWall();
              setAppMenuOpen((v) => !v);
            }}
            aria-haspopup="menu"
            aria-expanded={appMenuOpen}
            aria-label={signedIn ? t("shell.accountAria", { email: accountEmail }) : t("shell.accountAriaLocal")}
          >
            <span
              className={
                "w-6 h-6 rounded-full grid place-items-center text-caption font-semibold shrink-0 " +
                (signedIn
                  ? "bg-accentSoft text-accent"
                  : "bg-paper text-muted border border-line")
              }
              aria-hidden
            >
              {signedIn ? accountName.slice(0, 1).toUpperCase() : <Icon name="shield" size={12} />}
            </span>
            <span className={"truncate " + (signedIn ? "" : "text-muted")}>
              {signedIn ? accountName : t("shell.localMode")}
            </span>
            {signedIn && (
              <span
                className="w-[7px] h-[7px] rounded-full bg-ok shrink-0"
                title={t("shell.signedIn")}
                aria-hidden
              />
            )}
            <span className="flex-1" />
            {hasPendingUpdate && (
              <span
                className="w-2 h-2 rounded-full bg-danger shrink-0"
                data-testid="account-update-dot"
                title={t("shell.updateAvailableBadge", { version: availableUpdate!.version })}
                aria-label={t("shell.updateAvailableBadge", { version: availableUpdate!.version })}
              />
            )}
            <Icon
              name="chevronDown"
              size={14}
              className={"text-faint shrink-0 transition-transform " + (appMenuOpen ? "" : "rotate-180")}
            />
          </button>
          {accountActionError && <p className="px-2.5 pt-1.5 text-caption text-danger" role="alert">{accountActionError}</p>}
        </div>
      </div>

      {searchModalOpen && (
        <SearchModal
          sessions={props.sessions}
          personas={personas ?? undefined}
          onSelect={(id, ws, ag) => {
            setSearchModalOpen(false);
            props.onSelectSession(id, ws, ag);
          }}
          onClose={() => setSearchModalOpen(false)}
        />
      )}
      {deleteTarget &&
        typeof document !== "undefined" &&
        createPortal(
          <div
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
            onClick={() => setDeleteTarget(null)}
          >
            <div
              role="dialog"
              aria-modal="true"
              aria-labelledby="session-delete-modal-title"
              data-testid="session-delete-modal"
              className="w-full max-w-md rounded-2xl border border-line bg-panel p-5 shadow-2xl space-y-4 text-ink"
              onClick={(event) => event.stopPropagation()}
            >
              <div className="flex items-start justify-between gap-3">
                <h3 id="session-delete-modal-title" className="text-body font-semibold text-ink">
                  {t("shell.deleteSessionModalTitle")}
                </h3>
                <button
                  type="button"
                  aria-label={t("common.close")}
                  className="w-6 h-6 grid place-items-center rounded text-faint hover:text-ink hover:bg-paper shrink-0"
                  onClick={() => setDeleteTarget(null)}
                >
                  <Icon name="x" size={14} />
                </button>
              </div>

              <p className="text-caption text-muted leading-relaxed">
                {t("shell.deleteSessionModalBody", { title: deleteTarget.title })}
              </p>

              <div className="rounded-xl border border-line bg-paper p-3 flex items-start gap-2 text-caption text-muted">
                <Icon name="shield" size={14} className="shrink-0 text-ok mt-0.5" />
                <span>{t("shell.deleteSessionModalFilesSafe")}</span>
              </div>

              <div className="flex items-center justify-end gap-2 pt-1">
                <button
                  type="button"
                  data-testid="session-delete-cancel"
                  className="px-3 py-1.5 rounded-lg border border-line bg-paper text-caption text-ink hover:bg-panel"
                  onClick={() => setDeleteTarget(null)}
                >
                  {t("common.cancel")}
                </button>
                {!deleteTarget.session.archived && (
                  <button
                    type="button"
                    data-testid="session-delete-archive-instead"
                    className="px-3 py-1.5 rounded-lg border border-line bg-paper text-caption text-ink hover:bg-panel"
                    onClick={() => {
                      const targetId = deleteTarget.session.session_id;
                      setDeleteTarget(null);
                      props.onArchiveSession(targetId, true);
                    }}
                  >
                    {t("shell.deleteSessionArchiveInstead")}
                  </button>
                )}
                <button
                  type="button"
                  data-testid="session-delete-confirm"
                  className="px-3 py-1.5 rounded-lg bg-danger text-white text-caption font-medium hover:opacity-90"
                  onClick={() => {
                    const targetId = deleteTarget.session.session_id;
                    setDeleteTarget(null);
                    props.onDeleteSession(targetId);
                  }}
                >
                  {t("shell.deleteSessionConfirm")}
                </button>
              </div>
            </div>
          </div>,
          document.body,
        )}
    </nav>
  );
}

// New task (owner direction 2026-09-16): a NAV ROW, not a solid accent button. Same row grammar
// as KDNA / Goals / Automations (icon + label + rounded pill), with a quiet resting pill so it
// still reads as the primary move — without being the rail's only color mass. The primary click
// starts a session with the last-used persona (`current`); the trailing ▾ opens the unchanged
// persona menu (enabled personas from /v1/personas + "Manage personas…").
//
// The ⌘N chip (step 16, D29) is shown only because the accelerator is real: the window-level
// handler in App starts a session from ANY focus — inside the composer, inside an open popover,
// anywhere — and ⌘N was unused (the handler owned ⌘B / ⌘⇧B / ⌘, before it). Until this step the
// row carried no chip on purpose: a key that does nothing is worse than no key.
function NewTaskRow({
  personas,
  current,
  active = false,
  onNew,
  onManage,
}: {
  personas: Persona[] | null;
  current: string;
  active?: boolean;
  onNew: (agent: string) => void;
  onManage: () => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const enabled = (personas || []).filter((p) => p.enabled);
  // ⌘N (D29) is a "new task" too: the persona menu is a popover, and the accelerator has to work
  // from inside it, so it closes on the same announcement every other rail popover honours.
  useEffect(() => {
    const close = () => setOpen(false);
    window.addEventListener(NEW_TASK, close);
    return () => window.removeEventListener(NEW_TASK, close);
  }, []);
  // With a single enabled persona there is nothing to pick — the row collapses to a plain button
  // (owner ask 2026-07-09). `personas === null` (still loading) keeps the affordance so the
  // control doesn't visibly change shape once the list arrives with 2+.
  const solo = personas !== null && enabled.length <= 1;
  // Resting navigation is transparent; only the visible new-task page owns selection.
  return (
    <div className="rail-primary-action">
      <div className="flex">
        <button
          className={
            "rail-new-task rail-primary-button flex-1 " + (active ? "is-active " : "") +
            (solo ? "rounded-lg" : "rounded-l-lg")
          }
          data-testid="rail-new-task"
          aria-current={active ? "page" : undefined}
          onClick={() => onNew(solo && enabled.length === 1 ? enabled[0].id : current)}
        >
          <Icon name="plus" size={15} className="shrink-0" />
          <span className="flex-1 truncate">{t("shell.newSession")}</span>
          {/* Step 16 (D29): ⌘N is a REAL accelerator now (App owns the window-level handler and
              starts a session from any focus — the composer, a popover, anywhere), so the row may
              finally advertise it. It was left off until the key existed: "a key that does nothing
              is worse than no key". The chip is aria-hidden-free on purpose — screen readers read
              the row as "新任务 ⌘N", which is exactly the affordance.
              `text-muted`, NOT the quieter `text-faint`: this chip sits on the row's tinted pill
              (ink 5.5%), where faint measures 4.39:1 in light and 3.89:1 in dark — under WCAG AA's
              4.5. The accessibility gate caught exactly that on every screen (the rail is always
              mounted); muted measures 5.58:1 / 5.07:1. Same token family, a legible key hint. */}
          <kbd
            className="shrink-0 text-caption font-medium text-muted"
            title={t("shell.newTaskShortcut")}
            data-testid="rail-new-task-shortcut"
          >
            ⌘N
          </kbd>
        </button>
        {!solo && (
          <button
            className={
              "rail-new-task-personas w-7 rounded-r-lg grid place-items-center text-muted hover:text-ink " +
              (active ? "is-active" : "")
            }
            title={t("shell.pickPersona")}
            aria-label={t("shell.pickPersona")}
            data-testid="rail-new-task-personas"
            onClick={() => setOpen((v) => !v)}
          >
            <Icon name="chevronDown" size={13} />
          </button>
        )}
      </div>
      {open && (
        <>
          <div className="fixed inset-0 z-20" onClick={() => setOpen(false)} />
          <div className="newsplit-menu absolute left-2.5 right-2.5 mt-1 z-30 bg-panel border border-line rounded-tokcard shadow-xl p-1">
            <div className="px-2 py-1 text-caption uppercase tracking-[0.06em] text-faint font-semibold">
              {t("shell.startSessionAs")}
            </div>
            {enabled.map((p) => (
              <button
                key={p.id}
                className="w-full flex items-center gap-2.5 px-2 py-1.5 rounded-lg hover:bg-paper text-left"
                onClick={() => {
                  setOpen(false);
                  onNew(p.id);
                }}
              >
                <span className="w-6 h-6 rounded-md bg-paper border border-line grid place-items-center text-muted shrink-0">
                  <PersonaGlyph icon={p.icon} family={p.family} size={12} />
                </span>
                <span className="min-w-0">
                  <span className="block text-body font-medium truncate">
                    {shortPersonaName(p.name, p.id)}
                  </span>
                  {p.tagline && (
                    <span className="block text-caption text-muted truncate">{p.tagline}</span>
                  )}
                </span>
              </button>
            ))}
            {showPersonas() && (
              <div className="border-t border-line mt-1 pt-1">
                <button
                  className="w-full px-2 py-1.5 rounded-lg hover:bg-paper text-left text-caption text-muted"
                  onClick={() => {
                    setOpen(false);
                    onManage();
                  }}
                >
                  {t("shell.managePersonas")}
                </button>
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
