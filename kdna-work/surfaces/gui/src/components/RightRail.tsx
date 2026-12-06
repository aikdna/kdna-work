import { createPortal } from "react-dom";
import type { RailArtifact } from "../projectArtifacts";
import { RowKebab, RowMenuPanel, rowMenuFromAnchor, rowMenuFromPoint, type RowMenuState } from "./RowMenu";
import { useArtifactStream } from "../useArtifactStream";
import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
  type PointerEvent as ReactPointerEvent,
} from "react";
import {
  getArtifacts,
  handBackBrowser,
  navigateBrowser,
  pauseBrowser,
  readArtifact,
  resumeBrowser,
  revealArtifact,
  prepareArtifactDownload,
  assistantArtifactBlob,
  isAssistantSession,
  isProjectEmployeeSession,
  takeOverBrowser,
  type ArtifactContent,
  type ArtifactInfo,
  type KdnaActivationRecord,
} from "../api";
import type { PlanSnapshot } from "../planHistory";
import { artifactReplyIdOf, type Attachment, type PersonalContextTrace, type ReadTrace } from "../types";
import { useTranslation } from "react-i18next";
// **Owner 22:5x（结构更正）**：这个右栏是**所有面共享的显示区**（预览窗口）——
// 它不再按"是不是员工面"换形；员工自己的任务/产物面板在内容区（见 `EmployeePanel.tsx`）。
import { AccessSection } from "./AccessSection";
import { TurnChangesPanel } from "./TurnChangesPanel";
import type { RestoreMode, TurnCheckpointRewindWithModeResult } from "../api/turnChanges";
import { KdnaRailSection } from "./KdnaRailSection";
import { RailSection } from "./RailSection";
import { SpaceSection } from "./SpaceSection";
import { Icon, type IconName } from "./Icon";
import { Markdown, OPEN_ARTIFACT_EVENT } from "./Markdown";
import { PdfPreview } from "./PdfPreview";
import { CodeSyntaxView, isCodeLanguageDetected } from "./CodeSyntaxView";
import { OfficeDocumentPreview } from "./OfficeDocumentPreview";
import { BrowserPane } from "./BrowserPane";
import {
  decodeTerminalChunk,
  killTerminal,
  resizeTerminal,
  spawnTerminal,
  subscribeTerminal,
  terminalChannel,
  writeTerminal,
} from "../terminal";
// Type-only: erased at build time, so the emulator itself stays a lazy import (see TerminalView).
import type { Terminal } from "@xterm/xterm";
import type { FitAddon } from "@xterm/addon-fit";

// ── The side panel is a WORK SURFACE (owner decisions 2026-09-16 D6 rev, 2026-09-21 17n) ────
// The old rail was a permanent vertical stack of sections (空间/判断/进度/工作文件/权限) that
// repeated state the composer already carried. It is replaced by: a closed-by-default panel,
// a tab strip with `+`, and one subject per tab. The permanent status moved out —
// 空间/权限 under the input box, 判断 to a session-header chip, 进度 inline in the conversation.
//
// 阶段 17n (2026-09-21) finished that sentence for the STATE half of the panel. The three layers
// are now disjoint, and this file owns exactly one of them:
//
//   导航与身份 — the left rail + the conversation header (`session-head` states title · space;
//                the composer chip states the space). Owned by App.tsx.
//   状态概览    — the top-right HUD card: read-only, permanent, folding-free. Owned by HudPanel.
//   工作面      — THIS panel: the faces a person looks at and works in — 产物 / 文件 / 判断 /
//                计划 / 终端 / 浏览器 / 审查 — over the same surfaces the agent reads and acts
//                through (17e builds that half; 17n is its shell).
//
// So there is no overview section and no docked status head in here any more: 待审 / 运行中 /
// 产物 and the 进度 line are STATE, they have one home (the HUD + the conversation's own progress
// line), and a second copy in this panel is the duplication the owner called out. What the panel
// keeps is a tab strip, the active face, and — when no face is open — a set of visible doors.
//
// Two tabs carry real content today (成果 / 文件). 判断 / 计划 / 审查 reuse existing panels that
// already had a home in the rail. 浏览器 (step 17, D31) shows the browser the product really
// runs; 终端 (step 18, D32) is a REAL local shell in the desktop app and says so honestly in a
// window that has none. The placeholder list is empty — every view in `RAIL_VIEWS` renders
// something true.
export type RailViewId =
  | "project"
  | "preview"
  | "artifacts"
  | "files"
  | "kdna"
  | "plan"
  | "terminal"
  | "browser"
  | "review";

// Order = the order of the `+` menu (product language first, infrastructure later).
export const RAIL_VIEWS: RailViewId[] = [
  "project",
  "preview",
  "artifacts",
  "files",
  "kdna",
  "plan",
  "terminal",
  "browser",
  "review",
];

/** 每扇门的字形（Owner 23:1x：最右侧这个**统一显示区**的门＝图标 ＋ 名称，一块一块的小方块）。 */
const RAIL_DOOR_ICON: Record<RailViewId, IconName> = {
  project: "sliders",
  preview: "globe",
  artifacts: "file",
  files: "folder",
  kdna: "diamond",
  plan: "list",
  terminal: "code",
  browser: "globe",
  review: "shield",
};

const RAIL_TABS_KEY = "openwork-rail-tabs";

const isRailView = (v: unknown): v is RailViewId =>
  typeof v === "string" && (RAIL_VIEWS as string[]).includes(v);

// Open faces belong to one reading context. Only panel width/open state is device-wide.
// Tabs are remembered in localStorage, validated on read so a stale key
// from an older build can never render a view that no longer exists.
//
// `chosen` says whether this device has ever answered the question, and the distinction matters:
//   · never answered → the panel opens on the default FACE (see `defaultFace`), because an opened
//     panel has content (D14) and, after 17n, that content is a surface rather than a section
//     stack;
//   · answered "nothing is open" → the panel opens on the empty state. It is a real answer (the
//     person closed the last face) and re-opening a face they just dismissed would be the panel
//     arguing with them — the empty state's doors are the way back, in one click.
function readRailTabs(context: string): { tabs: RailViewId[]; active: RailViewId | null; chosen: boolean } {
  const fallback = { tabs: [] as RailViewId[], active: null, chosen: false };
  try {
    const raw = localStorage.getItem(`${RAIL_TABS_KEY}:${context}`);
    if (!raw) return fallback;
    const parsed = JSON.parse(raw) as { tabs?: unknown; active?: unknown };
    const tabs = Array.isArray(parsed.tabs) ? parsed.tabs.filter(isRailView) : [];
    if (!tabs.length) return { tabs: [], active: null, chosen: true };
    const active = isRailView(parsed.active) && tabs.includes(parsed.active) ? parsed.active : null;
    return { tabs, active: active ?? tabs[0], chosen: true };
  } catch {
    return fallback;
  }
}

function writeRailTabs(context: string, tabs: RailViewId[], active: RailViewId | null) {
  try {
    localStorage.setItem(`${RAIL_TABS_KEY}:${context}`, JSON.stringify({ tabs, active }));
  } catch {
    /* best effort */
  }
}

type RailTabsState = { tabs: RailViewId[]; active: RailViewId | null; previewSessionId?: string };

// A remembered face is a preference, not a project binding. After removing a face whose
// context is unavailable, select a surviving face (or the existing doors when none survive).
// Keep the pair coherent on both startup and same-reader context changes.
function availableRailTabs(state: RailTabsState, available: (id: RailViewId) => boolean, sessionId: string): RailTabsState {
  const tabs = state.tabs.filter(id => available(id) && (id !== "preview" || state.previewSessionId === sessionId));
  const active = state.active && tabs.includes(state.active) ? state.active : tabs[0] ?? null;
  return tabs.length === state.tabs.length && active === state.active ? state : { ...state, tabs, active };
}

// Quiet file-type icons for the artifact list (the colored kind pills read as noisy).
function kindIcon(kind: string): "file" | "fileCode" | "image" | "table" {
  if (kind === "image") return "image";
  if (kind === "html" || kind === "code") return "fileCode";
  if (kind === "csv" || kind === "sheet") return "table";
  return "file"; // markdown, text, pdf, everything else
}

// Fallback kind for an artifact: link whose path isn't in the list (yet) — mirrors the
// server's extension mapping closely enough for the viewer to pick a renderer.
function kindFromPath(path: string): string {
  const ext = (path.split(".").pop() || "").toLowerCase();
  if (["png", "jpg", "jpeg", "gif", "svg", "webp"].includes(ext)) return "image";
  if (["html", "htm"].includes(ext)) return "html";
  if (ext === "md") return "markdown";
  if (ext === "csv") return "csv";
  if (ext === "pdf") return "pdf";
  if (["py", "js", "ts", "tsx", "jsx", "json", "sh", "css"].includes(ext)) return "code";
  return "text";
}

type PreviewReturn = {label:string;open:()=>void};
type PreviewArtifact = RailArtifact & { replyId?: string | null; onRevise?: () => void; protectedSource?: boolean; returnTo?: PreviewReturn };
export type RailArtifactIntent = {sessionId:string;path:string;key:number;registered?:boolean;provenance?:string;onRevise?:()=>void;protectedSource?:boolean;returnTo?:PreviewReturn};

function replyFileTreePath(path: string, workspace?: string): string {
  const windows = /^[a-z]:[\\/]|^\\\\/i.test(workspace || "");
  const target = windows ? path.replace(/\\/g, "/") : path;
  const root = (windows ? workspace?.replace(/\\/g, "/") : workspace)?.replace(/\/+$/, "");
  const absolute = target.startsWith("/") || /^[a-z]:\//i.test(target);
  if (absolute && (root === undefined || !target.startsWith(`${root}/`))) return "";
  const relative = absolute ? target.slice((root?.length ?? 0) + 1) : target;
  return relative.split("/").includes("..") ? "" : relative.replace(/^(?:\.\/)+/, "");
}

interface Props {
  active: boolean;
  // WF-27: `active` mixes two different facts — "the panel is visible right now" and "this
  // conversation has an artifact panel at all". A hidden-but-hosted rail must keep deferring a
  // transcript chip until it is shown (pinned by the "hidden rail becomes visible" test); a
  // conversation that never hosts the rail (assistant conversations) must hand the file to the
  // system instead of dropping the click. Defaults to `true` for callers that only know `active`.
  hostsArtifacts?: boolean;
  // 窗 35 (2026-09-26): a conversation that never hosts this rail cannot show a viewer in place,
  // so the chip click is handed to the system app (WF-27) — and that app may open BEHIND the
  // window, which leaves the click with no trace anywhere in Work (window 35 measured the
  // after-click screenshot byte-identical to the before-click one). Report the hand-off's real
  // outcome back to the app, which lands it in the transcript the person clicked from. Without
  // this, a FAILED hand-off was silent too: this route answers 200 with `{ok:false}` and the old
  // fire-and-forget swallowed both that answer and any thrown error.
  onArtifactOutcome?: (outcome: { tone: "info" | "warn"; text: string; path: string }) => void;
  sessionId: string;
  contextKey?: string;
  /** An untouched task starts with the tool launcher; explicit view intents still win. */
  startOnTools?: boolean;
  sessionAvailable?: boolean;
  sessionStatus?: string;
  projectArtifacts?: RailArtifact[];
  contentOnly?: boolean;
  onRefreshProject?: () => void;
  refreshKey: number;
  toolNames: string[];
  /** **历史计划记录**（F-10 ①）：最右「计划」面读**这一份**，不再与"内容区本轮行"同读一份活的 `todo`。
   *  来源＝本会话转录里历次 `todo_write` 快照（见 `src/planHistory.ts`），只读投影、零新字段。 */
  planHistory?: PlanSnapshot[];
  running: boolean;
  // Fires when a full artifact preview opens/closes, so the app can auto-collapse the left nav
  // to give the preview (PDF/webpage/sheet) more room (#3).
  onPreviewChange?: (open: boolean) => void;
  // §32: the rail is the ONE session panel for every non-chat persona. 成果 stays
  // cowork-only (deliverables); the 审查 tab (the former Session-settings drawer) renders for all.
  showArtifacts?: boolean;
  personaId?: string;
  projectScoped?: boolean;
  workspace?: string;
  // Deep links ("what can this session touch" / "which folder does it work in") open the panel
  // AND land on the tab that answers the question. The panel mounts fresh when it is expanded,
  // so the value present at mount counts too; a later key bump re-focuses it.
  focusTab?: { tab: RailViewId; key: number };
  onFocusTabConsumed?: (key: number) => void;
  /** Keep an explicitly open project page pinned while the conversation changes. */
  projectViewVisible?: boolean;
  /** ③ 输入框的家＝右栏底部时，由 App 把唯一那份输入框作为槽交进来（**仅对象视图**）。 */
  composerSlot?: ReactNode;
  /** 「项目」这一面（Owner 23:2x）：项目详情由 App 交进来，显示在**这个显示区**里。 */
  projectFace?: ReactNode;
  projectTitle?: string;
  onProjectViewChange?: (open:boolean)=>void;
  /** The host supplies only this session's running preview, never a remembered URL. */
  localPreview?: {url:string;onStop:()=>void;onHide:()=>void};
  onLocalPreviewViewChange?: (visible:boolean)=>void;
  artifactIntent?: RailArtifactIntent;
  // The conversation has started (transcript items exist) — Space folders are locked.
  spaceLocked?: boolean;
  onOpenIntegrations?: () => void;
  // 判断 tab: the session's active judgment. The FACT is fetched once by the app (it also feeds
  // the session-header chip, which must be right even with the panel closed), so the section
  // renders it rather than fetching its own copy.
  kdnaLoad: KdnaLoad;
  onRetryKdna?: () => void;
  // Current model (rendering-tier derivation) + the live "injected this turn" pulse.
  model?: string;
  turnNonce?: number;
  onOpenPacks?: () => void;
  onOpenKdnaCreate?: () => void;
  sessionKdna?: { title: string } | null;
  workJudgment?: import("../api").TaskJudgmentDetail;
  onOpenWorkJudgment?: () => void;
  ephemeral?: boolean;
  soulMuted?: boolean;
  onToggleSoulMuted?: () => void;
  personalContextTrace?: PersonalContextTrace | null;
  readTrace?: ReadTrace | null;
  onOpenCitation?: (target: {
    assetId: string;
    version?: string;
    judgmentId?: string | null;
    title?: string;
  }) => void;
  // Per-turn attribution (narrative baseline §7 #4): the last turn_start's kdna
  // payload — the judgment THIS engine actually carried at build time. Overrides
  // the session-level elevation when the backend sends it. `kdnaPerTurnKnown`
  // tells us the backend speaks per-turn (so a null is definitive, not silent).
  turnKdna?: { title: string } | null;
  kdnaPerTurnKnown?: boolean;
  // ── Step 5 (D14/D16, 2026-09-16) ────────────────────────────────────────────────────────
  // The panel's own top strip: which width it is at, the switch for it, and the door out.
  // Every icon in that strip carries an aria-label + a Chinese title (owner ask).
  //
  // Step 12 (D23, 2026-09-17), owner direction: "宽度是用户自由决策" — the two-stop widen/narrow
  // switch is retired. `railWidth` is the number the user dragged (published by the app as
  // `--rail-w`, which is what the panel, the chat column and the top strip all read), the drag
  // handle at the panel's left edge calls `onResizeWidth`, and the strip's one button is the
  // maximize (Codex's shape: the panel takes everything right of the sidebar).
  railWidth?: number;
  onResizeWidth?: (width: number, edge?: "min" | "max") => void;
  // The app owns the measured floor / ceiling / resting width and clamps resize requests.
  // Defaults keep an isolated viewer usable; the shared shell supplies its actual bounds.
  railMinWidth?: number;
  railMaxWidth?: number;
  railDefaultWidth?: number;
  railMaximized?: boolean;
  onToggleMaximized?: () => void;
  onClosePanel?: () => void;
  // 接着做 on an artifact row: hand the product back as the next job's INPUT, through the one
  // prefill channel the app already has (`App.prefillComposer`). Nothing is sent from here.
  onPrefill?: (text: string, attachments?: Attachment[]) => void;
  // Wave E · Pillar E3: explicit checkpoint ID selected from Transcript Compare/Restore action
  // and callback after a restore completes so App can refresh checkpoints or rewound transcript.
  protectedSession?: boolean;
  reviewCheckpointId?: string | null;
  onTurnChangesRestored?: (result: TurnCheckpointRewindWithModeResult, mode: RestoreMode) => void;
}

// The judgment fact lives in the app (one fetch, two readers: this panel and the header chip).
// Declared here so the rail can render it without owning the request.
export type KdnaLoad = {
  state: "loading" | "error" | "ready";
  record: KdnaActivationRecord | null;
};

export function RightRail(props: Props) {
  // State and outstanding work belong to exactly one conversation.
  return <SessionRail key={props.contextKey || props.sessionId} {...props} />;
}

function SessionRail({
  active,
  composerSlot,
  projectFace,
  projectTitle,onProjectViewChange,artifactIntent,localPreview,onLocalPreviewViewChange,
  hostsArtifacts = true,
  onArtifactOutcome,
  sessionId,
  contextKey,
  startOnTools = false,
  sessionAvailable = true,
  sessionStatus,
  projectArtifacts,
  contentOnly = false,
  onRefreshProject,
  refreshKey,
  toolNames,
  planHistory,
  running,
  onPreviewChange,
  showArtifacts = true,
  personaId,
  projectScoped,
  workspace,
  focusTab,
  onFocusTabConsumed,
  projectViewVisible = false,
  spaceLocked = false,
  onOpenIntegrations,
  model = "",
  turnNonce = 0,
  onOpenPacks,
  onOpenKdnaCreate,
  kdnaLoad,
  onRetryKdna,
  sessionKdna = null,
  workJudgment,
  onOpenWorkJudgment,
  ephemeral = false,
  soulMuted = false,
  onToggleSoulMuted,
  personalContextTrace = null,
  readTrace = null,
  onOpenCitation,
  turnKdna = null,
  kdnaPerTurnKnown = false,
  railWidth = 332,
  onResizeWidth,
  railMinWidth = 280,
  railMaxWidth = 800,
  railDefaultWidth = 332,
  railMaximized = false,
  onToggleMaximized,
  onClosePanel,
  onPrefill,
  protectedSession = false,
  reviewCheckpointId = null,
  onTurnChangesRestored,
}: Props) {
  const { t } = useTranslation();
  const [selected, setSelected] = useState<PreviewArtifact | null>(null);
  const [previewActionsTarget, setPreviewActionsTarget] = useState<HTMLDivElement | null>(null);
  // 17n: what the panel opens on when this device has never chosen. 产物 is the surface a person
  // comes back to (the deliverables this conversation produced); a session with no deliverables
  // list (the code-family personas) opens on 文件 instead, so the first thing on screen is never a
  // face that would only say "not available here".
  const defaultFace: RailViewId | null = startOnTools ? null : showArtifacts ? "artifacts" : "files";
  const tabContext = contextKey || sessionId;
  // Open tabs + the active one. Every open tab stays MOUNTED (hidden, not unmounted): switching
  // tabs must not refetch, and a half-written list or an expanded folder must not be lost.
  /** 手里没有项目 ⇒ **「项目」这一面不存在**（连上次留下的那个标签也收掉，不让它挂着一句空话）。 */
  const hasLocalPreview = !!localPreview?.url;
  const available = (id: RailViewId) => contentOnly ? id === "artifacts" || id === "files"
    : (id !== "project" || !!projectFace) && (id !== "preview" || hasLocalPreview);
  const [tabState, setTabState] = useState<RailTabsState>(() => {
    const stored = readRailTabs(tabContext);
    const tabs = stored.tabs.length || stored.chosen ? stored.tabs : defaultFace ? [defaultFace] : [];
    const active = stored.tabs.length || stored.chosen ? stored.active : defaultFace;
    // Global tab preferences never authorize reopening a session's local URL. A fresh host
    // must supply an explicit preview intent; otherwise retain a surviving ordinary view.
    const initial = availableRailTabs({ tabs, active }, available, sessionId);
    if (projectViewVisible && available("project") && !focusTab) {
      return { tabs: initial.tabs.includes("project") ? initial.tabs : [...initial.tabs, "project"], active: "project" };
    }
    if (!focusTab || !available(focusTab.tab)) return initial;
    return {
      tabs: initial.tabs.includes(focusTab.tab) ? initial.tabs : [...initial.tabs, focusTab.tab],
      active: focusTab.tab,
      previewSessionId: focusTab.tab === "preview" ? sessionId : undefined,
    };
  });
  const currentTabs = availableRailTabs(tabState, available, sessionId);
  const { tabs, active: activeTab } = currentTabs;
  useEffect(() => {
    if (currentTabs !== tabState) setTabState(currentTabs);
  }, [currentTabs, tabState]);
  const [addOpen, setAddOpen] = useState(false);
  // The strip scrolls horizontally once the open faces no longer fit (a narrow panel, several
  // tabs). An ACTIVE tab that is scrolled out of sight is a defect, not a preference: the person
  // asked for that face and the strip has to show them where they are. So whenever the active face
  // changes, bring its tab into view — "nearest", so an already-visible tab does not jump.
  const tabsRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const strip = tabsRef.current;
    if (!active || (!activeTab && !selected) || !strip || strip.closest("[hidden]")) return;
    const el = strip.querySelector<HTMLElement>(`[data-testid="rail-tab-${selected ? "file" : activeTab}"]`);
    if (!el) return;
    const viewport = strip.getBoundingClientRect(), tab = (el.closest(".rail-tab") || el).getBoundingClientRect();
    if (!viewport.width || !tab.width) return;
    // Only the strip may move. scrollIntoView also scrolls the rail/page ancestors,
    // which can push the file header out of view when a retained tab is hidden.
    strip.scrollLeft += tab.left < viewport.left ? Math.floor(tab.left - viewport.left) - 1
      : tab.right > viewport.right ? Math.ceil(tab.right - viewport.right) + 1 : 0;
  }, [active, activeTab, tabs, selected?.sourceSessionId, selected?.path, railWidth, railMaximized]);
  // Step 5 (D14): the panel's own top strip. `listOpen` is the ☰ view list (which of the open
  // views to switch to / close).
  const [listOpen, setListOpen] = useState(false);
  const [filesEpoch, setFilesEpoch] = useState(0);
  // Tab bookkeeping: opening an already-open view switches to it (never a duplicate); closing
  // the active view falls back to the tab on its left, or to "nothing open" (which offers `+`).
  const commitTabs = (next: RailViewId[], active: RailViewId | null) => {
    setTabState(availableRailTabs({ tabs: next, active, previewSessionId: sessionId }, available, sessionId));
  };
  const openTab = (id: RailViewId) => {
    setAddOpen(false);
    if (!available(id)) return;
    // A named workspace view supersedes the file preview without changing its source.
    if(selected) { selectArtifact(null); returnFocusPath.current = null; }
    commitTabs(tabs.includes(id) ? tabs : [...tabs, id], id);
    focusTabAfterRender.current = id;
  };
  // 在文件中查看 (D16): the artifact row and the file-tree row are the SAME file — the path IS
  // the identity. Jumping opens 文件 and hands it the path to expand down to; nothing here
  // matches by name.
  const revealInFiles = (path: string) => {
    setRevealPath(path);
    openTab("files");
  };
  const selectTab = (id: RailViewId) => {
    if (selected) { selectArtifact(null); returnFocusPath.current = null; }
    commitTabs(tabs, id); focusTabAfterRender.current = id;
  };
  const closeTab = (id: RailViewId) => {
    const next = tabs.filter((v) => v !== id);
    const fallback = next[Math.min(next.length - 1, Math.max(0, tabs.indexOf(id) - 1))] ?? null;
    commitTabs(next, activeTab === id ? fallback : activeTab);
    focusTabAfterRender.current = activeTab === id ? fallback || "add" : activeTab || "add";
    if (id === "preview") localPreview?.onHide();
  };
  // Remember the open/active tabs (per device). One writer for every path that changes them.
  useEffect(() => {
    writeRailTabs(tabContext, tabs, activeTab);
  }, [tabContext, tabs, activeTab]);
  // A later deep-link bump re-focuses its tab; the mount-time value was already applied above.
  const seenFocus = useRef(focusTab?.key);
  useEffect(() => {
    if (!focusTab || focusTab.key === seenFocus.current) return;
    seenFocus.current = focusTab.key;
    openTab(focusTab.tab);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusTab?.key]);
  // Focus is a navigation command, not a preference to replay when this task remounts.
  useEffect(() => {
    if (focusTab) onFocusTabConsumed?.(focusTab.key);
  }, [focusTab?.key, onFocusTabConsumed]);
  const [artifacts, setArtifacts] = useState<ArtifactInfo[]>([]);
  const listedArtifacts = projectArtifacts ?? artifacts;
  const taskHistory = projectArtifacts === undefined && /^__task__t[0-9a-f]{12}$/.test(sessionId);
  const [content, setContent] = useState<ArtifactContent | null>(null);
  const [listError, setListError] = useState("");
  const [listLoading, setListLoading] = useState(false);
  const [page, setPage] = useState(0);
  // The path 文件 should expand down to (see revealInFiles).
  const [revealPath, setRevealPath] = useState<string | null>(null);
  const rail = useRef<HTMLElement>(null);
  const artifactReturnScroll = useRef<{ tab: RailViewId | null; top: number } | null>(null);
  const hasOpened = useRef(active);
  if (active) hasOpened.current = true;
  const mountedViews = useRef(new Set<RailViewId>());
  for (const id of mountedViews.current) if (!tabs.includes(id)) mountedViews.current.delete(id);
  if (active && activeTab && !selected) mountedViews.current.add(activeTab);
  useLayoutEffect(() => {
    const node = rail.current;
    if (!node) return;
    node.inert = !active;
    if (!active && node.contains(document.activeElement)) (document.activeElement as HTMLElement)?.blur();
  }, [active]);
  const returnFocusPath = useRef<string | null>(null);
  const focusTabAfterRender = useRef<RailViewId | "add" | null>(null);
  useLayoutEffect(() => {
    const target = focusTabAfterRender.current;
    if (!target || !active) return;
    const testId = target === "add" ? "rail-add-view" : `rail-tab-${target}`;
    rail.current?.querySelector<HTMLElement>(`[data-testid="${testId}"]`)?.focus({preventScroll: true});
    focusTabAfterRender.current = null;
  }, [tabs, activeTab, active, !!selected]);
  // ── Step 12 (D23): the panel's left edge is a drag handle ───────────────────────────────────
  // One interaction, two inputs: pointer drags and the arrow keys both call `onResizeWidth`, and
  // the app is the single authority on the clamp, so a keyboard resize and a mouse resize can
  // never disagree about the floor or the ceiling.
  const [resizing, setResizing] = useState(false);
  const endResizeRef = useRef<(() => void) | null>(null);
  const resizeWidthRef = useRef(onResizeWidth);
  resizeWidthRef.current = onResizeWidth;
  // A drag that is still in flight when the panel unmounts must not leave its window listeners
  // resizing a panel nobody is looking at.
  useEffect(() => () => endResizeRef.current?.(), []);
  useEffect(() => { if (!active || railMaximized) endResizeRef.current?.(); }, [active, railMaximized]);
  const beginResize = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (!onResizeWidth || !active || railMaximized || event.button !== 0) return;
    event.preventDefault();
    endResizeRef.current?.();
    const handle = event.currentTarget;
    const pointerId = event.pointerId;
    const startX = event.clientX;
    const startWidth = rail.current?.getBoundingClientRect().width || railWidth;
    // The panel is pinned to the window's right edge, so dragging LEFT grows it. Everything is
    // expressed as a delta from the gesture's start, which keeps the pointer glued to the edge
    // even while the app re-clamps the number underneath it.
    const move = (e: PointerEvent) => {
      if (e.pointerId === pointerId) resizeWidthRef.current?.(startWidth + (startX - e.clientX));
    };
    let ended = false;
    const finishPointer = (e: PointerEvent) => { if (e.pointerId === pointerId) end(); };
    const hidden = () => { if (document.hidden) end(); };
    const end = () => {
      if (ended) return;
      ended = true;
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", finishPointer);
      window.removeEventListener("pointercancel", finishPointer);
      window.removeEventListener("blur", end);
      document.removeEventListener("visibilitychange", hidden);
      handle.removeEventListener("lostpointercapture", finishPointer);
      try { if (handle.hasPointerCapture?.(pointerId)) handle.releasePointerCapture(pointerId); } catch { /* The host may already have released it. */ }
      document.body.classList.remove("rail-resizing");
      endResizeRef.current = null;
      setResizing(false);
    };
    // A drag that outlives the component (the panel is closed mid-gesture) must not leave the
    // listeners behind — they would keep resizing a panel nobody is looking at.
    endResizeRef.current = end;
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", finishPointer);
    window.addEventListener("pointercancel", finishPointer);
    window.addEventListener("blur", end);
    document.addEventListener("visibilitychange", hidden);
    handle.addEventListener("lostpointercapture", finishPointer);
    try { handle.setPointerCapture?.(pointerId); } catch { /* The drag shield also keeps movement in this document. */ }
    document.body.classList.add("rail-resizing");
    setResizing(true);
  };
  const onHandleKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (!onResizeWidth) return;
    const step = event.shiftKey ? 48 : 16;
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      onResizeWidth(railWidth + step); // the handle moves left ⇒ the panel grows
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      onResizeWidth(railWidth - step);
    } else if (event.key === "Home") {
      event.preventDefault();
      onResizeWidth(railMinWidth, "min");
    } else if (event.key === "End") {
      event.preventDefault();
      onResizeWidth(railMaxWidth, "max");
    }
  };
  const alive = useRef(true);
  const listRequest = useRef(0);
  const readRequest = useRef(0);
  const openRequest = useRef(0);
  const pendingArtifact = useRef<{ path: string; sessionId: string; replyId?: string | null } | null>(null);
  useLayoutEffect(() => {
    alive.current = true;
    return () => { alive.current = false; listRequest.current++; readRequest.current++; openRequest.current++; };
  }, []);

  const refreshArtifacts = async () => {
    if (!sessionAvailable || !sessionId) return null;
    const request = ++listRequest.current;
    setListLoading(true); setListError("");
    try {
      const list = taskHistory ? await getArtifacts(sessionId, true) : await getArtifacts(sessionId);
      if (!alive.current || request !== listRequest.current) return null;
      setArtifacts(list); setPage((p) => Math.min(p, Math.max(0, Math.ceil(list.length / 16) - 1)));
      return list;
    } catch (error) {
      if (alive.current && request === listRequest.current) setListError(errorText(error));
      return null;
    } finally {
      if (alive.current && request === listRequest.current) setListLoading(false);
    }
  };

  useEffect(() => {
    if (!active || !sessionAvailable || projectArtifacts !== undefined) return;
    if (startOnTools && !tabs.includes("artifacts")) return;
    if (showArtifacts) refreshArtifacts();
  }, [active, sessionAvailable, sessionId, refreshKey, showArtifacts, projectArtifacts, startOnTools, tabs.includes("artifacts")]);

  const reloadSelected = async () => {
    if (!selected) return;
    const source = selected.sourceSessionId || (!selected.registered && sessionAvailable ? sessionId : undefined);
    if (!source) return;
    const request = ++readRequest.current;
    setContent(null);
    if (selected.replyId === null) {
      setContent({ ok: false, path: selected.path, kind: selected.kind, code: "task_artifact_version_unknown" });
      return;
    }
    try {
      const next = selected.replyId !== undefined ? await readArtifact(source, selected.path, true, selected.replyId)
        : selected.history_status ? await readArtifact(source, selected.path, true) : await readArtifact(source, selected.path);
      if (alive.current && request === readRequest.current) setContent(next);
    } catch (error) {
      if (alive.current && request === readRequest.current) {
        setContent({ ok: false, kind: selected.kind, path: selected.path, error: errorText(error) });
      }
    }
  };
  useEffect(() => {
    if (selected) void reloadSelected();
    else setContent(null);
    return () => { readRequest.current++; };
  }, [selected?.path, selected?.sourceSessionId, selected?.replyId, !!selected?.history_status]);
  const selectArtifact = (next: PreviewArtifact | null) => {
    if (next && (next.registered ? !next.sourceSessionId : !next.sourceSessionId && !sessionAvailable)) return;
    openRequest.current++; readRequest.current++;
    if (next && next.path === selected?.path && next.sourceSessionId === selected?.sourceSessionId
        && next.replyId === selected?.replyId && !!next.history_status === !!selected?.history_status) {
      // An explicit file intent wins over a tab change queued in the same render.
      setSelected(next); void reloadSelected(); return;
    }
    if (next && !selected) artifactReturnScroll.current = { tab: activeTab, top: rail.current?.scrollTop || 0 };
    if (!next) returnFocusPath.current = selected?.path || null;
    setContent(null); setSelected(next);
  };
  useEffect(() => {
    if (selected || !returnFocusPath.current) return;
    const row = [...(rail.current?.querySelectorAll<HTMLButtonElement>("[data-artifact-path], [data-tree-path]") || [])]
      .find((element) => !element.closest("[hidden]") && (element.dataset.artifactPath || element.dataset.treePath) === returnFocusPath.current);
    const fallback = rail.current?.querySelector<HTMLElement>(`[data-testid="rail-tab-${activeTab}"]`)
      || rail.current?.querySelector<HTMLElement>('[data-testid="rail-add-view"]');
    (row || fallback)?.focus({ preventScroll: true }); returnFocusPath.current = null;
  }, [selected]);

  // Notify only a visibility transition. A new parent callback is not a new preview:
  // replaying `true` would undo a user's manual navigation expansion while reading.
  const seenArtifactIntent=useRef<number>();
  useEffect(()=>{
    if(!active||!artifactIntent||seenArtifactIntent.current===artifactIntent.key)return;
    seenArtifactIntent.current=artifactIntent.key;
    selectArtifact({path:artifactIntent.path,name:artifactIntent.path.split("/").pop()||artifactIntent.path,kind:kindFromPath(artifactIntent.path),size:0,modified_at:0,
      sourceSessionId:artifactIntent.sessionId,registered:artifactIntent.registered,provenance:artifactIntent.provenance,
      onRevise:artifactIntent.onRevise,protectedSource:artifactIntent.protectedSource,returnTo:artifactIntent.returnTo});
    // The explicit intent includes its own read-only source; no session socket is needed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[active,artifactIntent?.key]);
  useLayoutEffect(() => {
    const node = rail.current;
    if (!active || !node) return;
    if (selected) { node.scrollTop = 0; return; }
    const saved = artifactReturnScroll.current;
    artifactReturnScroll.current = null;
    // Project/local preview pages own their inner scroll. Only restore the prior
    // outer list position when Back returns to that same tab.
    if (activeTab === "project" || activeTab === "preview") node.scrollTop = 0;
    else if (saved?.tab === activeTab) node.scrollTop = saved.top;
  }, [active, activeTab, !!selected]);
  const projectViewRef=useRef(onProjectViewChange);projectViewRef.current=onProjectViewChange;
  useEffect(()=>{projectViewRef.current?.(active&&activeTab==="project"&&!selected);},[active,activeTab,!!selected]);
  const localPreviewViewRef=useRef(onLocalPreviewViewChange);localPreviewViewRef.current=onLocalPreviewViewChange;
  useEffect(()=>{localPreviewViewRef.current?.(active&&activeTab==="preview"&&!selected);},[active,activeTab,!!selected]);
  const previewChangeRef = useRef(onPreviewChange);
  previewChangeRef.current = onPreviewChange;
  useEffect(() => {
    previewChangeRef.current?.(active && !!selected);
  }, [active, !!selected]);

  // §34 (UX-016): [Title](artifact:path) chips in the transcript open the viewer directly.
  // The reporter is read through a ref, not a dependency: the app passes a fresh closure each
  // render and this effect must not tear down and re-add its window listener every time.
  const outcomeRef = useRef(onArtifactOutcome);
  outcomeRef.current = onArtifactOutcome;
  // Reply history goes straight to the checked reader. Workspace and dispatched links
  // may use their existing list to resolve the path shown by the corresponding surface.
  useEffect(() => {
    const minimal = (path: string, replyId?: string | null): PreviewArtifact => ({
      path,
      name: path.split("/").pop() || path,
      kind: kindFromPath(path),
      size: taskHistory || replyId !== undefined ? null : 0,
      modified_at: taskHistory || replyId !== undefined ? null : 0,
      history_status: taskHistory || replyId !== undefined ? "unknown" : undefined,
      replyId,
    });
    const match = (list: ArtifactInfo[], path: string) => {
      const exact = list.find((a) => a.path === path || a.abs_path === path);
      if (exact || taskHistory) return exact;
      const matches = list.filter((a) => a.path.endsWith("/" + path) || a.name === path);
      return matches.length === 1 ? matches[0] : undefined;
    };
    const consumeIntent = () => {
      const intent = pendingArtifact.current;
      if (!sessionAvailable || !sessionId || !intent || (hostsArtifacts && !active)) return;
      pendingArtifact.current = null;
      if (intent.sessionId !== sessionId) return;
      const {path, replyId} = intent;
      if (replyId !== undefined) {
        if (hostsArtifacts) selectArtifact(minimal(path, replyId));
        else outcomeRef.current?.({tone:"warn", text:t("rail.replyArtifactVersionUnknown"), path});
        return;
      }
      if (!hostsArtifacts) {
        if (taskHistory) {
          outcomeRef.current?.({tone:"warn", text:t("rail.taskArtifactVersionUnknown"), path});
          return;
        }
        // WF-27 (2026-09-25, found in the live WF-08 journey): a transcript chip is reachable in
        // conversations that never host this rail — an assistant conversation keeps `active` false
        // for its whole life (see App's `active` prop), so the old `if (!active …) return` dropped
        // the intent and 打开 › did nothing at all: no viewer, no error, no system app, no request.
        // Hand the file to the system instead, exactly like the rail's own open action does, so a
        // click always has a visible outcome. A merely hidden rail still defers (see `active`).
        // 窗 35 (2026-09-26): the hand-off stays exactly as WF-27 verified it, but it is no longer
        // fire-and-forget — the person gets the outcome (sentence + the path) in the transcript
        // they clicked from, so "the OS app opened behind the window" and "the open failed" are
        // both visible here instead of both looking like nothing happened.
        const name = path.split("/").pop() || path;
        const report = (tone: "info" | "warn", text: string) => { if (alive.current) outcomeRef.current?.({ tone, text, path }); };
        void revealArtifact(sessionId, path, "open")
          .then((result) => {
            if (result?.ok) report("info", t("notice.artifactHandedToSystem", { name, path }));
            else report("warn", t("notice.artifactOpenFailed", { name, path, error: result?.error || t("notice.unknownError") }));
          })
          .catch((error) =>
            report("warn", t("notice.artifactOpenFailed", {
              name,
              path,
              error: error instanceof Error ? error.message : t("notice.unknownError"),
            })),
          );
        return;
      }
      const request = ++openRequest.current;
      const found = match(artifacts, path);
      if (found) {
        selectArtifact(found);
        return;
      }
      refreshArtifacts()
        .then((list) => {
          if (!alive.current || request !== openRequest.current) return;
          selectArtifact(match(list || [], path) ?? minimal(path));
        });
    };
    const onOpen = (e: Event) => {
      const detail = (e as CustomEvent).detail;
      const path = detail?.path;
      const owner = detail?.sessionId;
      if (!sessionAvailable || !sessionId || (owner && owner !== sessionId) || typeof path !== "string" || !path) return;
      const replyId = detail.replyId === undefined ? undefined : artifactReplyIdOf(detail.replyId) ?? null;
      if (replyId !== undefined && owner !== sessionId) return;
      // The first click also makes the panel active in App. Keep the intent in
      // this session's retained rail until that render; never ask for a second click.
      pendingArtifact.current = {path, sessionId, replyId};
      consumeIntent();
    };
    window.addEventListener(OPEN_ARTIFACT_EVENT, onOpen);
    consumeIntent();
    return () => window.removeEventListener(OPEN_ARTIFACT_EVENT, onOpen);
    // `t` is a real dependency of the sentence this listener builds — a language switch must not
    // leave the next report in the previous language.
  }, [active, sessionAvailable, sessionId, artifacts, selected?.path, selected?.history_status, selected?.replyId, taskHistory, hostsArtifacts, t]);

  if (!hasOpened.current) return null;

  const viewLabel = (id: RailViewId) => id === "preview" ? t("shell.preview") : id === "project" && projectTitle ? `${t("projectHome.title")} · ${projectTitle}` : id === "artifacts" && projectArtifacts === undefined ? t("rail.taskFiles") : t(`rail.tab_${id}`);
  // Step 4 (D13): the topbar's "产出 (N)" chip is gone — the count rides the tab it belongs to
  // ("成果 10"). It is the SAME number the tab's own list renders (this component's one
  // `artifacts` state), never a second source, and it is only shown when there is something to
  // count, so an empty conversation reads "成果" and not "成果 0".
  // One tab's body. Every open tab is MOUNTED (see the strip below); only the active one is
  // shown, so a switch is a visibility change — no request, no lost scroll, no lost expansion.
  const viewBody = (id: RailViewId) => {
    if (!sessionAvailable && id !== "project" && id !== "browser" && id !== "preview" && !(id === "artifacts" && projectArtifacts !== undefined))
      return <p className="rail-context-state" role="status">{sessionStatus || t("employeeView.sessionUnavailable")}</p>;
    switch (id) {
      /* **项目**这一面（Owner 23:2x）：项目详情**显示在最右边这个显示区里**，
         不再另开一整页。内容由 App 作为槽交进来（与 `composerSlot` 同一手法）。 */
      case "project":
        return projectFace ?? <p className="rail-muted" data-testid="rail-project-empty">{t("rail.projectEmpty")}</p>;
      case "preview":
        return localPreview ? <div className="session-local-preview" data-testid="session-preview-panel">
          <div className="rail-muted session-preview-url">{localPreview.url}</div>
          <iframe className="artifact-frame" data-testid="session-preview-frame" title={t("shell.preview")}
            src={localPreview.url} sandbox="allow-scripts allow-forms" referrerPolicy="no-referrer" />
          <div className="artifact-toolbar session-preview-toolbar">
            <button className="artifact-control" data-testid="session-preview-stop" onClick={localPreview.onStop}>{t("shell.previewStop")}</button>
            <button className="artifact-control" data-testid="session-preview-hide" onClick={()=>closeTab("preview")}>{t("shell.previewHide")}</button>
          </div>
        </div> : null;
      case "artifacts":
        return (
          <ArtifactsView
            artifacts={listedArtifacts}
            registered={projectArtifacts !== undefined}
            listError={listError}
            listLoading={listLoading}
            page={page}
            showArtifacts={showArtifacts}
            refreshArtifacts={projectArtifacts !== undefined ? async () => { onRefreshProject?.(); return null; } : refreshArtifacts}
            selectArtifact={selectArtifact}
            setPage={setPage}
            sessionId={sessionId}
            turnKdna={turnKdna}
            sessionKdna={sessionKdna}
            kdnaPerTurnKnown={kdnaPerTurnKnown}
            onRevealInFiles={sessionAvailable ? revealInFiles : undefined}
            onPrefill={sessionAvailable ? onPrefill : undefined}
          />
        );
      case "files":
        return (
          <>
            {/* The space's own scope: which folders this session works in (the former rail
                Space section). It lives in the files view now — 空间 is no longer standing
                rail status, and the composer's chip is the one place that answers "which
                space am I in". */}
            <SpaceSection
              sessionId={sessionId}
              projectScoped={projectScoped}
              workspace={workspace}
              openKey={focusTab?.tab === "files" ? focusTab.key : 0}
              locked={spaceLocked}
            />
            <FilesView key={`${sessionId}:${filesEpoch}`} sessionId={sessionId} onOpen={selectArtifact} revealPath={revealPath} />
          </>
        );
      case "kdna":
        return (
          <KdnaRailSection
            load={kdnaLoad}
            onRetry={onRetryKdna}
            model={model}
            turnNonce={turnNonce}
            turnKdna={turnKdna}
            kdnaPerTurnKnown={kdnaPerTurnKnown}
            onOpenPacks={onOpenPacks}
            onCreate={onOpenKdnaCreate}
            workJudgment={workJudgment}
            onOpenWorkJudgment={onOpenWorkJudgment}
            ephemeral={ephemeral}
            soulMuted={soulMuted}
            onToggleSoulMuted={onToggleSoulMuted}
            personalContextTrace={personalContextTrace}
            readTrace={readTrace}
            onOpenCitation={onOpenCitation}
          />
        );
      case "plan":
        return (
          <RailSection title={t("rail.progress")}>
            {/* **F-10 ①（Owner 口径 #3）**：这一面＝**历史计划记录**——读 `planHistory`（转录里历次
                `todo_write` 的快照），**不再读那份活的 `todo`**（那一件事的家是内容区的那一行）。 */}
            <ProgressSummary running={running} toolNames={toolNames} planHistory={planHistory || []} />
          </RailSection>
        );
      case "review": {
        const hideTurnChanges =
          protectedSession ||
          !sessionId ||
          sessionId.startsWith("__") ||
          isAssistantSession(sessionId) ||
          isProjectEmployeeSession(sessionId);
        return (
          <div className="space-y-4" data-testid="rail-review-content">
            {!hideTurnChanges && (
              <TurnChangesPanel
                key={`${sessionId}:${reviewCheckpointId || "latest"}`}
                sessionId={sessionId}
                checkpointId={reviewCheckpointId}
                sessionRunning={running}
                onRestored={onTurnChangesRestored}
              />
            )}
            <AccessSection
              key={sessionId}
              sessionId={sessionId}
              personaId={personaId}
              openKey={focusTab?.tab === "review" ? focusTab.key : 0}
              onOpenIntegrations={onOpenIntegrations}
            />
          </div>
        );
      }
      case "browser":
        return (
          <BrowserPane
            visible={active && !selected && activeTab === "browser"}
            onTakeOver={takeOverBrowser}
            onHandBack={handBackBrowser}
            onPause={pauseBrowser}
            onResume={resumeBrowser}
            onNavigate={navigateBrowser}
          />
        );
      case "terminal":
        // Step 18 (D32): a REAL pty shell in the desktop app (Owner decision A: full local
        // authority), and an honest "this window has no terminal" where there is no pty — see
        // TerminalView for both halves and the boundaries the panel states on screen.
        return <TerminalView workspace={workspace} />;
    }
  };

  const panelControls = <div className="rail-tabbar-end">
    {selected?.replyId !== undefined && <div ref={setPreviewActionsTarget} />}
    {onToggleMaximized && <button className="rail-tab-addbtn"
      aria-label={t(railMaximized ? "rail.restorePanel" : "rail.maximizePanel")}
      title={t(railMaximized ? "rail.restorePanel" : "rail.maximizePanel")}
      aria-pressed={railMaximized} data-testid="rail-maximize-toggle" onClick={onToggleMaximized}>
      <Icon name={railMaximized ? "restore" : "maximize"} size={14}/>
    </button>}
    {onClosePanel && <button className="rail-tab-addbtn" aria-label={t("rail.closePanel")}
      title={t("rail.closePanel")} data-testid="rail-close-panel" onClick={onClosePanel}>
      <Icon name="x" size={14}/>
    </button>}
  </div>;

  return (
    <>
      {/* Step 12 (D23): the drag handle is a SIBLING of the panel, not a child of it. The panel
          scrolls (`overflow-y: auto`), and an absolutely-positioned child of a scroller scrolls
          with its content — the handle would slide away the moment the user scrolled the panel.
          Hiding it while maximized is honest: there is nothing to resize when the panel has
          everything, and the restore button is the way back. */}
      {resizing && createPortal(<div data-testid="rail-resize-shield" aria-hidden="true"
        style={{ position: "fixed", inset: 0, zIndex: 2147483647, cursor: "col-resize", touchAction: "none" }} />, document.body)}
      {onResizeWidth && active && !railMaximized && (
        <div
          className={"rail-resize-handle" + (resizing ? " dragging" : "")}
          role="separator"
          tabIndex={0}
          aria-orientation="vertical"
          aria-label={t("rail.resizePanel")}
          aria-valuenow={Math.round(railWidth)}
          aria-valuemin={railMinWidth}
          aria-valuemax={railMaxWidth}
          data-testid="rail-resize-handle"
          onPointerDown={beginResize}
          onDoubleClick={() => onResizeWidth(railDefaultWidth)}
          onKeyDown={onHandleKeyDown}
          style={{ touchAction: "none" }}
        />
      )}
      <aside onKeyDownCapture={event => {
        if (event.key !== "Escape" || (!addOpen && !listOpen)) return;
        event.preventDefault(); event.stopPropagation();
        const trigger = rail.current?.querySelector<HTMLElement>(`[data-testid="${addOpen ? "rail-add-view" : "rail-view-list"}"]`);
        setAddOpen(false); setListOpen(false); trigger?.focus();
      }} ref={rail} hidden={!active} tabIndex={-1} aria-label={t("rail.viewer")} className={"right-rail" + (selected ? " artifact-mode" : activeTab==="project" ? " project-mode" : activeTab==="preview" ? " preview-mode" : "")}>
      {selected && (
        <ArtifactViewer
          key={JSON.stringify([selected.sourceSessionId || sessionId, selected.path, selected.history_status, selected.replyId])}
          sessionId={selected.sourceSessionId || sessionId}
          artifact={selected}
          content={content}
          onReload={reloadSelected}
          onBack={() => {selectArtifact(null);selected.returnTo?.open();}}
          compact
          compactActionsTarget={selected.replyId !== undefined ? previewActionsTarget : undefined}
          protectedSession={selected.protectedSource}
          backLabel={selected.returnTo?.label ?? (selected.registered ? t("rail.backToRegisteredFiles") : undefined)}
          onRevealCurrent={selected.history_status && sessionAvailable && (selected.replyId !== undefined || !selected.path.startsWith("/"))
            ? () => revealInFiles(selected.replyId !== undefined ? replyFileTreePath(selected.path, workspace) : selected.path) : undefined}
          onOpenEntry={(path) =>
            selectArtifact({
              sourceSessionId: selected.sourceSessionId, registered: selected.registered, protectedSource:selected.protectedSource,returnTo:selected.returnTo,
              history_status: selected.history_status ? "unknown" : undefined,
              replyId: selected.replyId !== undefined ? null : undefined,
              path,
              name: path.split("/").pop() || path,
              kind: kindFromPath(path),
              size: 0,
              modified_at: 0,
            })
          }
        />
      )}
          {/* View strip + `+`. The `+` menu lists every view this panel can open; a view already
              open is marked, and clicking it switches instead of adding a duplicate.
              ARIA shape: a NAV of toggle buttons (aria-pressed). Deliberately NOT role="tablist":
              each stop also carries a close button, and a tablist may only own tabs — the honest
              choice is a pressed-button switcher (axe: no aria-required-children violation)
              rather than invalid tab semantics. */}
          <nav className="rail-tabbar" aria-label={t("rail.tabsLabel")} data-testid="rail-tabbar">
            {/* ☰ — which views are OPEN, as a list: switch to one, or close it. WorkBuddy's panel
                leads with this control and the `+` beside it adds a view. Every button in this
                strip carries an aria-label AND a Chinese title (owner ask for this step): an
                icon nobody can name is not a control, it is a decoration. */}
            <div className="rail-tab-add rail-tab-list">
              <button
                className="rail-tab-addbtn"
                aria-label={t("rail.viewList")}
                title={t("rail.viewList")}
                aria-haspopup="menu"
                aria-expanded={listOpen}
                data-testid="rail-view-list"
                onClick={() => { setAddOpen(false); setListOpen((v) => !v); }}
              >
                <Icon name="list" size={14} />
              </button>
              {listOpen && (
                <>
                  <div className="fixed inset-0 z-30" onClick={() => setListOpen(false)} />
                  <div className="rail-add-menu" role="menu" data-testid="rail-view-list-menu">
                    {!selected && (activeTab === "artifacts" || activeTab === "files") && <button role="menuitem" className="artifact-menu-action"
                      data-testid={activeTab === "artifacts" ? "artifacts-refresh" : "files-reload"}
                      onClick={() => {
                        setListOpen(false);
                        rail.current?.querySelector<HTMLElement>('[data-testid="rail-view-list"]')?.focus({preventScroll:true});
                        if (activeTab === "files") setFilesEpoch(value => value + 1);
                        else if (projectArtifacts !== undefined) onRefreshProject?.();
                        else void refreshArtifacts();
                      }}>{t("rail.reload")}</button>}
                    {tabs.length === 0 ? (
                      <div className="px-2.5 py-1.5 text-caption text-faint">{t("rail.viewListEmpty")}</div>
                    ) : (
                      tabs.map((id) => (
                        <button
                          key={id}
                          role="menuitem"
                          className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-left text-caption text-ink hover:bg-paper"
                          data-testid={`rail-list-${id}`}
                          onClick={() => { setListOpen(false); selectTab(id); }}
                        >
                          {viewLabel(id)}
                          {id === activeTab && (
                            <span className="ml-auto text-caption text-faint">{t("rail.viewOpen")}</span>
                          )}
                        </button>
                      ))
                    )}
                  </div>
                </>
              )}
            </div>
            <div className="rail-tabs" ref={tabsRef}>
              {tabs.length === 0 && !selected && <span className="rail-new-tab">{t("rail.newTab")}</span>}
              {tabs.map((id) => (
                <span key={id} className={"rail-tab" + (!selected && id === activeTab ? " active" : "")}>
                  <button
                    aria-pressed={!selected && id === activeTab}
                    className="rail-tab-btn"
                    data-testid={`rail-tab-${id}`}
                    onClick={() => selectTab(id)}
                  >
                    <Icon name={RAIL_DOOR_ICON[id]} size={13} />
                    <span className="rail-tab-label">{viewLabel(id)}</span>

                  </button>
                  <button
                    className="rail-tab-close"
                    aria-label={t("rail.closeView", { view: viewLabel(id) })}
                    data-testid={`rail-tab-close-${id}`}
                    onClick={() => closeTab(id)}
                  >
                    <Icon name="x" size={11} />
                  </button>
                </span>
              ))}
              {selected && <span className="rail-tab active rail-file-tab">
                <button className="rail-tab-btn" aria-pressed="true" title={selected.path} data-testid="rail-tab-file">
                  <Icon name={kindIcon(selected.kind)} size={13} /><span className="rail-tab-label">{selected.name}</span>
                </button>
                <button className="rail-tab-close" aria-label={t("rail.closeView", {view: selected.name})} onClick={() => selectArtifact(null)}>
                  <Icon name="x" size={11} />
                </button>
              </span>}
            </div>
            <div className="rail-tab-add">
              <button
                className="rail-tab-addbtn"
                aria-label={t("rail.addView")}
                title={t("rail.addView")}
                aria-haspopup="menu"
                aria-expanded={addOpen}
                data-testid="rail-add-view"
                onClick={() => { setListOpen(false); setAddOpen((v) => !v); }}
              >
                <Icon name="plus" size={14} />
              </button>
              {addOpen && (
                <>
                  <div className="fixed inset-0 z-30" onClick={() => setAddOpen(false)} />
                  <div className="rail-add-menu" role="menu" data-testid="rail-add-menu">
                    {RAIL_VIEWS.filter(available).map((id) => (
                      <button
                        key={id}
                        role="menuitem"
                        className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-left text-caption text-ink hover:bg-paper"
                        data-testid={`rail-add-${id}`}
                        onClick={() => openTab(id)}
                      >
                        <Icon name={RAIL_DOOR_ICON[id]} size={14} />{viewLabel(id)}
                        {tabs.includes(id) && (
                          <span className="ml-auto text-caption text-faint">{t("rail.viewOpen")}</span>
                        )}
                      </button>
                    ))}
                  </div>
                </>
              )}
            </div>
            {panelControls}
          </nav>

          {/* 阶段 17n: NO docked status head lives here any more (see the file header). What the
              panel shows is either the face the person picked, or — when nothing is open — the
              set of doors below. */}
          {tabs.length === 0 ? (
            <div hidden={!!selected}><RailDoors
              count={listedArtifacts.length}
              showArtifacts={showArtifacts}
              showProject={!!projectFace}
              contentOnly={contentOnly}
              showPreview={hasLocalPreview}
              onOpen={openTab}
              label={viewLabel}
            /></div>
          ) : (
            // Mount a view only after it is visited. Keep visited views mounted while hidden,
            // including behind a file preview: no lost scroll, terminal or tree expansion.
            tabs.map((id) => (
              <section
                key={id}
                className="rail-view"
                hidden={!!selected || id !== activeTab}
                aria-label={viewLabel(id)}
                data-testid={`rail-view-${id}`}
              >
                {mountedViews.current.has(id) ? viewBody(id) : null}
              </section>
            ))
          )}
      {composerSlot}
      </aside>
    </>
  );
}

// 成果 — what this conversation actually produced (the artifacts data source the old 工作文件
// section used). Every row carries BOTH honest affordances: preview in-app, and the two native
// ones (打开 / 在访达显示). A type with no in-app renderer says so instead of pretending.

// ── 面板空态：一组门（阶段 17n，Owner 2026-09-21）─────────────────────────────────────────
//
// Owner direction, verbatim: "既然已经有独立的概览面板了（可展开和折叠），那么侧边栏里就应该更
// 纯净，移除这些重复的内容"，并追问"侧栏的本质是不是一个显示器/展示窗口——用户打开产物、使用
// 终端、访问文件、浏览器……"
//
// Both halves of that land here. The state half left this panel entirely: 待审 / 运行中 / 产物 and
// the 进度 line have ONE home each (the top-right HUD, and the conversation's own progress line),
// and a second copy inside the panel was the duplication the owner called out — `RailDockHead`
// (17m) is deleted, not hidden. What is left is the working half: the faces.
//
// A work surface with nothing on it still has to offer something TO PUT on it. This is that set of
// doors, and it exists because the alternative — a panel that renders nothing until you find the
// `+` in the strip — is exactly the "0 visible entrances" finding the 17m audit filed against the
// first screen. Every door is one FACE, wearing the same word its tab wears (`rail.tab_<id>`), so
// there is one vocabulary: what a door says is what the surface it opens says.
//
// Tool navigation stays quiet; the opened view owns its contents.
export function RailDoors({
  showArtifacts,
  showProject,
  contentOnly = false,
  showPreview,
  onOpen,
  label,
}: {
  count: number;
  showArtifacts: boolean;
  /** 手里真有项目 ⇒ 那扇「项目」门才出现（没有项目就不摆一扇点了没用的门）。 */
  showProject?: boolean;
  contentOnly?: boolean;
  showPreview?: boolean;
  onOpen: (id: RailViewId) => void;
  label: (id: RailViewId) => string;
}) {
  const { t } = useTranslation();
  const doorOf = (id: RailViewId) => (
    <button
      key={id}
      className="rail-door"
      data-testid={`rail-door-${id}`}
      onClick={() => onOpen(id)}
    >
      <Icon name={RAIL_DOOR_ICON[id] ?? "file"} size={15} className="rail-door-icon" />
      <span className="rail-door-name">{label(id)}</span>
    </button>
  );
  // 产物 is the cowork personas' deliverables list; the code-family sessions have no such list, so
  // that door is not drawn for them — the same rule the tab and the view itself follow.
  const doors = RAIL_VIEWS.filter((id) => (!contentOnly || id === "artifacts" || id === "files")
    && (id === "artifacts" ? showArtifacts : id === "project" ? !!showProject : id === "preview" ? !!showPreview : true));
  const secondary = new Set<RailViewId>(["kdna", "plan", "review"]);
  // **Owner 22:5x（结构更正）**：右栏是**所有面共享的显示区**（预览窗口：成果／文件／判断／计划／终端／
  // 浏览器／审查），它**不随"这是员工面"而换形**。员工自己的任务/产物面板搬去**内容区的面板**
  // （`EmployeePanel.tsx`），不再占用这里。⇒ 这里恒为**基线形状**：一句说明 ＋ 一列门。
  return (
    <div className="rail-doors" data-testid="rail-doors">
      <h2 className="rail-launcher-title">{t("rail.tools")}</h2>
      {/* Owner 23:1x：这一列改成**一块一块的小方块**（图标 ＋ 名称），与面板里那张"更多"同一形状。 */}
      <div className="rail-door-tiles" data-testid="rail-door-list">
        {doors.filter(id => !secondary.has(id)).map(doorOf)}
      </div>
      {!contentOnly && <details className="rail-more-tools">
        <summary>{t("rail.moreTools")}</summary>
        <div className="rail-door-list">{doors.filter(id => secondary.has(id)).map(doorOf)}</div>
      </details>}
    </div>
  );
}

function ArtifactsView({
  artifacts,
  registered = false,
  listError,
  listLoading,
  page,
  showArtifacts,
  refreshArtifacts,
  selectArtifact,
  setPage,
  sessionId,
  turnKdna,
  sessionKdna,
  kdnaPerTurnKnown,
  onRevealInFiles,
  onPrefill,
}: {
  artifacts: RailArtifact[];
  registered?: boolean;
  listError: string;
  listLoading: boolean;
  page: number;
  showArtifacts: boolean;
  refreshArtifacts: () => Promise<ArtifactInfo[] | null>;
  selectArtifact: (a: RailArtifact | null) => void;
  setPage: (update: (p: number) => number) => void;
  sessionId: string;
  turnKdna?: { title: string } | null;
  sessionKdna?: { title: string } | null;
  kdnaPerTurnKnown: boolean;
  // Step 5 (D16): the two doors a product row needs — "which file is this in the space" and
  // "what do I do next with it".
  onRevealInFiles?: (path: string) => void;
  onPrefill?: (text: string, attachments?: Attachment[]) => void;
}) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState<string>("");
  const [menu, setMenu] = useState<RowMenuState | null>(null);
  const [actionError, setActionError] = useState("");
  const alive = useRef(true);
  useLayoutEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const native = async (a: RailArtifact, mode: "open" | "reveal") => {
    const source = a.registered ? a.sourceSessionId : sessionId;
    if (!source) return;
    setBusy(`${mode}:${a.path}`); setActionError("");
    try {
      const result = await revealArtifact(source, a.path, mode);
      if (alive.current && !result.ok) setActionError(result.error || t("rail.actionFailed"));
    } catch (error) { if (alive.current) setActionError(errorText(error)); }
    finally { if (alive.current) setBusy(""); }
  };
  if (!showArtifacts) {
    // Code-family sessions ARE their space: there is no separate "deliverables" list here, so
    // the view states that and points at 文件 rather than inventing an empty list.
    return (
      <div className="rail-muted" data-testid="artifacts-not-available">
        {t("rail.artifactsNotAvailable")}
      </div>
    );
  }
  return (
    <>
      {listError && (
        <div className="rail-error" role="status" aria-live="polite">
          {listError}{" "}
          <button className="artifact-control" onClick={() => void refreshArtifacts()}>
            {t("rail.retry")}
          </button>
        </div>
      )}
      {listLoading && <p className="rail-muted" role="status">{t("common.loading")}</p>}
      {actionError && <p role="alert" className="rail-muted">{actionError}</p>}
      {artifacts.length === 0 ? !listLoading && !listError && (
        <div className="rail-files-empty">
          <Icon name="file" size={25} />
          <p>{t(registered ? "rail.noRegisteredFiles" : "rail.noTaskFiles")}</p>
        </div>
      ) : (
        <div className="artifact-list">
          {artifacts.slice(page * 16, (page + 1) * 16).map((a, index) => {
            const historical = !!a.history_status;
            const details = [a.size === null ? undefined : formatBytes(a.size),
              a.modified_at === null ? undefined : formatTime(a.modified_at)].filter(Boolean).join(" · ");
            const pdfSibling = siblingPdf(a, artifacts);
            const rowId = `${a.sourceSessionId || ""}:${a.path}:${index}`;
            const available = !a.registered || !!a.sourceSessionId;
            const currentSource = !a.registered || a.sourceSessionId === sessionId;
            const duplicateName = artifacts.filter(other => other.name === a.name).length > 1;
            return (
              <div className="artifact-item group" key={rowId}
                onKeyDownCapture={event => { if (event.key === "Escape" && menu) { event.preventDefault(); event.stopPropagation(); setMenu(null); } }}
                onContextMenu={event => { event.preventDefault(); setMenu(rowMenuFromPoint(rowId, event.clientX, event.clientY)); }}>
                <button
                  className="artifact-row"
                  data-artifact-path={a.path}
                  data-testid="artifact-row"
                  disabled={!available}
                  title={[a.path, details, a.provenance].filter(Boolean).join("\n")}
                  onClick={() => { setMenu(null); selectArtifact(a); }}
                >
                  <span className="artifact-ico" title={a.kind}>
                    <Icon name={kindIcon(a.kind)} size={17} />
                  </span>
                  <span className="artifact-name">
                    {a.name}
                    {/* The row states where the file IS, relative to the space the session works
                        in (D16). `a.path` is the same identifier the 文件 tree is keyed by, which
                        is what makes 在文件中查看 land on THIS file rather than a same-named one;
                        a file at the space root has no directory part and adds no line. */}
                    {duplicateName && artifactDir(a.path) && (
                      <span className="artifact-row-path" data-testid={`artifact-dir-${a.path}`}>
                        {artifactDir(a.path)}
                      </span>
                    )}
                    {duplicateName && a.registered && <span className="artifact-row-meta">{a.provenance || a.sourceSessionId}</span>}
                    {!available && <span className="artifact-row-meta">{t("rail.sourceUnavailable")}</span>}
                    {a.history_status === "unknown" && <span className="artifact-row-meta">{t("rail.taskArtifactUnknownLabel")}</span>}

                  </span>
                </button>
                <RowKebab open={menu?.id === rowId} label={`${t("rail.fileActions")} ${a.name}`}
                  testId={`artifact-menu-${a.path}`} onToggle={() => setMenu(null)}
                  onOpenAt={anchor => setMenu(rowMenuFromAnchor(rowId, anchor))}>
                  {menu?.id === rowId && <RowMenuPanel top={menu.top} left={menu.left} testId={`artifact-menu-panel-${a.path}`} onClose={() => setMenu(null)}>
                    <div className="artifact-menu-details" role="presentation">
                      <div>{a.path}</div>
                      {details && <div>{details}</div>}
                      {historical && <div>{t(a.history_status === "recorded" ? "rail.taskArtifactVersion" : "rail.taskArtifactUnknownLabel")}</div>}
                      {a.registered && <div>{t(a.report ? "rail.executionReport" : "rail.registeredFile")}{a.provenance ? ` · ${a.provenance}` : ""}</div>}
                      {(turnKdna?.title || (!kdnaPerTurnKnown && sessionKdna?.title)) && <div data-testid="rail-artifact-trace">
                        {t("railKdna.artifactTrace", {title: turnKdna?.title || sessionKdna?.title || ""})}
                      </div>}
                      {!historical && isOfficeBinary(a) && <div data-testid={`artifact-ppt-${a.path}`}>
                        {pdfSibling ? t("rail.pptPdfSibling", {kind: officeKind(a.name)}) : t("rail.pptNoPreview", {kind: officeKind(a.name)})}
                      </div>}
                    </div>
                    {!historical && onPrefill && <button type="button" role="menuitem" className="artifact-menu-action"
                      disabled={!available || !currentSource} title={t(currentSource ? "rail.artifactContinueHint" : "rail.continueSourceRequired")}
                      data-testid={`artifact-continue-${a.path}`} onClick={() => { setMenu(null); onPrefill(t("rail.artifactContinuePrompt", { name: a.name, path: a.path })); }}>
                      {t("rail.artifactContinue")}</button>}
                    {onRevealInFiles && (!historical || !a.path.startsWith("/")) && <button type="button" role="menuitem" className="artifact-menu-action"
                      disabled={!available || !currentSource} data-testid={`artifact-in-files-${a.path}`}
                      onClick={() => { setMenu(null); onRevealInFiles(a.path); }}>{t(historical ? "rail.taskArtifactCurrentFile" : "rail.artifactRevealInFiles")}</button>}
                    <button type="button" role="menuitem" className="artifact-menu-action" disabled={!available || !!busy}
                      data-testid={`artifact-open-${a.path}`} onClick={() => {
                        setMenu(null); if (historical) selectArtifact(a); else void native(a, "open");
                      }}>{t(historical ? "rail.taskArtifactOpen" : "rail.open")}</button>
                    {!historical && <button type="button" role="menuitem" className="artifact-menu-action" disabled={!available || !!busy}
                      data-testid={`artifact-reveal-${a.path}`} onClick={() => { setMenu(null); void native(a, "reveal"); }}>{t("rail.showInFinder")}</button>}
                  </RowMenuPanel>}
                </RowKebab>
              </div>
            );
          })}
        </div>
      )}
      {artifacts.length > 16 && (
        <nav className="artifact-toolbar" aria-label={t("rail.filePages")}>
          <button className="artifact-control" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>
            {t("rail.previousFiles")}
          </button>
          <span>{page + 1} / {Math.ceil(artifacts.length / 16)}</span>
          <button
            className="artifact-control"
            disabled={(page + 1) * 16 >= artifacts.length}
            onClick={() => setPage((p) => p + 1)}
          >
            {t("rail.nextFiles")}
          </button>
        </nav>
      )}
    </>
  );
}

// PowerPoint/Word binaries: the honest set (read_artifact kind:"office").
const officeKind = (name: string) => /\.ppt[xm]?$/i.test(name) ? "PowerPoint" : "Word";
const isOfficeBinary = (a: ArtifactInfo) => /\.(pptx?|pptm|docx?|docm)$/i.test(a.name);

// Where a product sits, relative to the space (D16). `ArtifactInfo.path` is already
// workspace-relative — this just splits off the file name and leaves the folder trail
// ("" when the file sits at the space root).
const artifactDir = (path: string): string => {
  const cut = path.lastIndexOf("/");
  return cut > 0 ? path.slice(0, cut) : "";
};

// A same-stem PDF in the same folder — the page-preview carrier this product actually has.
const siblingPdf = (a: ArtifactInfo, all: ArtifactInfo[]): ArtifactInfo | null => {
  const stem = a.path.replace(/\.[^./]+$/, "");
  return all.find((o) => o.path === `${stem}.pdf`) ?? null;
};

type TreeEntry = { name: string; dir: boolean; size: number };

// 文件 — the current space's own tree (not just what the conversation produced). Reads through
// the SAME guarded artifact endpoint the viewer uses (path resolution + escape refusal live on
// the server), one directory at a time: nothing is walked until the user expands it.
function FilesView({
  sessionId,
  onOpen,
  revealPath,
}: {
  sessionId: string;
  onOpen: (a: ArtifactInfo) => void;
  // 在文件中查看 (D16): the workspace-relative path whose ancestors must be expanded and whose
  // row must be marked. It is the SAME identifier the 成果 row carries, which is the whole
  // point — path identity, never a name match.
  revealPath?: string | null;
}) {
  const { t } = useTranslation();
  const [tree, setTree] = useState<Record<string, { state: "loading" | "error" | "ready"; entries: TreeEntry[]; error?: string }>>({});
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [highlight, setHighlight] = useState<string>("");
  const [busy, setBusy] = useState<string>("");
  const [menu, setMenu] = useState<RowMenuState | null>(null);
  const [actionError, setActionError] = useState("");
  const rootRef = useRef<HTMLDivElement>(null);
  const alive = useRef(true);
  useLayoutEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  const load = (path: string) => {
    setTree((prev) => ({ ...prev, [path]: { state: "loading", entries: prev[path]?.entries ?? [] } }));
    readArtifact(sessionId, path)
      .then((res) => {
        if (!alive.current) return;
        setTree((prev) => ({
          ...prev,
          [path]: res.entries
            ? { state: "ready", entries: res.entries }
            : { state: "error", entries: [], error: res.error || t("rail.treeFailed") },
        }));
      })
      .catch((error) => {
        if (!alive.current) return;
        setTree((prev) => ({ ...prev, [path]: { state: "error", entries: [], error: errorText(error) } }));
      });
  };

  // The root listing IS the space (its folders are the Space section directly above).
  useEffect(() => {
    load("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId]);

  // 在文件中查看 (D16): open the trail down to the file the 成果 row pointed at. Every ancestor
  // directory is expanded and fetched (the tree is lazy, one directory per expansion), then the
  // row is marked and scrolled to. Nothing is matched by name — a same-named file elsewhere in
  // the space would stay untouched.
  useEffect(() => {
    if (!revealPath) return;
    const parts = revealPath.split("/").filter(Boolean);
    const dirs = parts.slice(0, -1).map((_, index) => parts.slice(0, index + 1).join("/"));
    setExpanded((prev) => {
      const next = { ...prev };
      dirs.forEach((dir) => { next[dir] = true; });
      return next;
    });
    ["", ...dirs].forEach((dir) => load(dir));
    setHighlight(revealPath);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [revealPath]);

  // Bring the marked row into view once its directory has actually rendered.
  useEffect(() => {
    if (!highlight || !rootRef.current) return;
    const row = [...rootRef.current.querySelectorAll<HTMLElement>("[data-tree-path]")]
      .find((el) => el.dataset.treePath === highlight);
    row?.scrollIntoView?.({ block: "center" });
  }, [highlight, tree]);

  const native = async (path: string, mode: "open" | "reveal") => {
    setBusy(`${mode}:${path}`); setActionError("");
    try {
      const result = await revealArtifact(sessionId, path, mode);
      if (alive.current && !result.ok) setActionError(result.error || t("rail.actionFailed"));
    } catch (error) {
      if (alive.current) setActionError(errorText(error));
    } finally {
      if (alive.current) setBusy("");
    }
  };

  const rowsFor = (path: string, depth: number) => {
    const node = tree[path];
    if (!node) return null;
    if (node.state === "loading") {
      return <div className="rail-muted" role="status">{t("common.loading")}</div>;
    }
    if (node.state === "error") {
      return (
        <div className="rail-error" role="status">
          {node.error}{" "}
          <button className="artifact-control" onClick={() => load(path)}>{t("rail.retry")}</button>
        </div>
      );
    }
    if (!node.entries.length) return <div className="rail-muted">{t("rail.folderEmpty")}</div>;
    return node.entries.map((entry) => {
      const child = path ? `${path}/${entry.name}` : entry.name;
      const isOpen = !!expanded[child];
      return (
        <div key={child} className="tree-node">
          <div className="tree-row group" style={{ paddingLeft: `${depth * 12}px` }}>
            <button
              className={"tree-main" + (highlight === child ? " tree-main-revealed" : "")}
              data-testid="tree-row"
              data-tree-path={child}
              data-revealed={highlight === child ? "true" : undefined}
              onClick={() => {
                if (entry.dir) {
                  setExpanded((prev) => ({ ...prev, [child]: !isOpen }));
                  if (!tree[child]) load(child);
                } else {
                  onOpen(fileRecord(child, entry.name, entry.size));
                }
              }}
            >
              {entry.dir ? (
                <Icon name={isOpen ? "chevronDown" : "chevronRight"} size={12} className="rail-chev" />
              ) : (
                <span className="tree-spacer" />
              )}
              <Icon name={entry.dir ? "folder" : "file"} size={14} className="artifact-ico" />
              <span className="truncate">{entry.name}</span>
            </button>
            <RowKebab open={menu?.id === child} label={`${t("rail.fileActions")} ${entry.name}`} testId={`tree-menu-${child}`}
              onToggle={() => setMenu(null)} onOpenAt={anchor => setMenu(rowMenuFromAnchor(child, anchor))}>
              {menu?.id === child && <RowMenuPanel top={menu.top} left={menu.left} onClose={() => setMenu(null)} testId={`tree-menu-panel-${child}`}>
                <div className="artifact-menu-details" role="presentation"><div>{child}</div>{!entry.dir && <div>{formatBytes(entry.size)}</div>}</div>
                <button className="artifact-menu-action" role="menuitem" disabled={!!busy} data-testid={`tree-open-${child}`}
                  onClick={() => {setMenu(null);void native(child,"open");}}>{t("rail.openOriginal")}</button>
                <button className="artifact-menu-action" role="menuitem" disabled={!!busy} data-testid={`tree-reveal-${child}`}
                  onClick={() => {setMenu(null);void native(child,"reveal");}}>{t("rail.showInFinder")}</button>
              </RowMenuPanel>}
            </RowKebab>
          </div>
          {entry.dir && isOpen && <div>{rowsFor(child, depth + 1)}</div>}
        </div>
      );
    });
  };

  const root = tree[""];
  return (
    <div className="file-tree" data-testid="file-tree" ref={rootRef}>
      {actionError && <p role="alert" className="rail-error">{actionError}</p>}
      {root ? rowsFor("", 0) : <div className="rail-muted" role="status">{t("common.loading")}</div>}
    </div>
  );
}

// A tree row opens the SAME viewer as 成果: the artifact record is the viewer's currency.
function fileRecord(path: string, name: string, size: number): ArtifactInfo {
  return { path, name, kind: kindFromPath(path), size, modified_at: 0 };
}

// ── 终端 (step 18, D32) ─────────────────────────────────────────────────────────────────────
//
// RECON FIRST, because "put a terminal in the side panel" has exactly one honest shape now that
// the Owner picked option A (2026-09-18): a REAL pty shell, or an honest admission that this
// window has none.
//
//   · A browser window (the vite dev shell, every gate harness) has no local shell, so the tab
//     says exactly that. A console drawn here could not run a single command — that would be the
//     fake control §5 forbids, and this product's whole voice is "不假装".
//   · The desktop shell runs `terminal_spawn` (a `portable-pty` session: the user's OWN login
//     shell, started in the current space root) and streams its output over `terminal:data`.
//     That is what this view draws, with xterm as the emulator.
//
// What the panel is careful about, because this is the largest capability in the app:
//   · the status line prints the shell, the cwd and the run state the SESSION reported — never a
//     hard-coded "zsh", never a path we made up;
//   · the notice states the authority (runs as you, no sandbox, no command allow-list, no model
//     approval) and the boundaries that hold (it dies with the app; its output goes to this
//     buffer and nowhere else) — a panel that looked tamer than it is would be a lie;
//   · xterm is imported on demand. It is the heaviest dependency in the app and only this tab
//     needs it, so a user who never opens the terminal never downloads it.

// The emulator follows the app's own palette instead of xterm's default, read from the same CSS
// variables every other surface uses (xterm needs concrete colours, not `var(...)`). Nothing is
// invented here: when a variable is absent the field is left `undefined` so xterm falls back to
// its own default — a hard-coded colour in this file would be a second palette.
function terminalTheme() {
  const css = getComputedStyle(document.documentElement);
  const read = (name: string) => css.getPropertyValue(name).trim() || undefined;
  return {
    background: read("--panel"),
    foreground: read("--ink"),
    cursor: read("--ink"),
    selectionBackground: read("--paper"),
  };
}

type TerminalRunState = "starting" | "running" | "exited" | "failed";

function TerminalView({ workspace }: { workspace?: string }) {
  const { t } = useTranslation();
  if (terminalChannel() === "none") {
    // No pty in this window. Say it plainly; do not draw a console that cannot run anything.
    return (
      <div className="rail-muted" data-testid="terminal-unavailable">
        {t("rail.terminalUnavailable")}
      </div>
    );
  }
  return <TerminalPanel workspace={workspace} />;
}

function TerminalPanel({ workspace }: { workspace?: string }) {
  const { t } = useTranslation();
  const host = useRef<HTMLDivElement | null>(null);
  const term = useRef<Terminal | null>(null);
  const session = useRef("");
  const workspaceRef = useRef(workspace);
  workspaceRef.current = workspace;
  const [boot, setBoot] = useState(0);
  const [run, setRun] = useState<{
    state: TerminalRunState;
    shell: string;
    cwd: string;
    exitCode?: number | null;
    message?: string;
  }>({ state: "starting", shell: "", cwd: "" });

  useEffect(() => {
    let disposed = false;
    let unsubscribe: (() => void) | undefined;
    let observer: ResizeObserver | undefined;
    // Output can arrive before `terminal_spawn` has answered with the session id (the shell
    // prints its prompt the moment it starts). Those chunks belong to this panel — it owns
    // exactly one session — so they wait here instead of being dropped.
    const early: string[] = [];
    let emulator: Terminal | undefined;
    let fitAddon: FitAddon | undefined;

    const resize = () => {
      if (disposed || !emulator) return;
      try {
        fitAddon?.fit();
      } catch {
        return; // the host can be zero-sized for a frame; the next observation will fit
      }
      if (session.current) void resizeTerminal(session.current, emulator.cols, emulator.rows);
    };

    const start = async () => {
      try {
        // Loaded on demand (see the note above): the emulator only exists once this tab is open.
        const [{ Terminal }, { FitAddon }] = await Promise.all([
          import("@xterm/xterm"),
          import("@xterm/addon-fit"),
          import("@xterm/xterm/css/xterm.css"),
        ]);
        if (disposed || !host.current) return;
        emulator = new Terminal({
          fontSize: 12,
          fontFamily:
            'ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace',
          theme: terminalTheme(),
          cursorBlink: true,
          scrollback: 5000,
        });
        fitAddon = new FitAddon();
        emulator.loadAddon(fitAddon);
        emulator.open(host.current);
        term.current = emulator;
        // Keystrokes go straight to the shell. Nothing inspects them: the user already has this
        // authority, and a filter here would be theatre.
        emulator.onData((data: string) => {
          if (session.current) void writeTerminal(session.current, data);
        });
        // Subscribe BEFORE spawning so the first prompt cannot be lost.
        unsubscribe = subscribeTerminal({
          onData: (chunk) => {
            if (!session.current) {
              early.push(chunk.data);
              return;
            }
            if (chunk.session_id !== session.current) return;
            emulator?.write(decodeTerminalChunk(chunk.data));
          },
          onExit: (exit) => {
            if (session.current && exit.session_id !== session.current) return;
            setRun((current) => ({ ...current, state: "exited", exitCode: exit.exit_code }));
          },
        });
        try {
          fitAddon.fit();
        } catch {
          /* the panel can be measured before it has a width; the observer below will fit it */
        }
        const started = await spawnTerminal({
          cols: emulator.cols,
          rows: emulator.rows,
          cwd: workspaceRef.current,
        });
        if (disposed) {
          // The tab was closed while this session was still starting (the emulator import and the
          // spawn are both async). Cleanup already ran — it found no session to kill — so the one
          // that has just arrived is ended here. Without this, closing a starting tab leaves a
          // shell running that nothing in the panel can reach any more.
          if (started) void killTerminal(started.session_id);
          return;
        }
        if (!started) {
          // The invoke reports nothing when it fails (the bridge swallows the error), so this is
          // what "it did not start" honestly looks like to the UI: a state, not an invented reason.
          setRun({ state: "failed", shell: "", cwd: "" });
          return;
        }
        session.current = started.session_id;
        // The shell and the cwd come from the session, so the status line cannot drift from what
        // really started.
        setRun({ state: "running", shell: started.shell, cwd: started.cwd });
        early.splice(0).forEach((data) => emulator?.write(decodeTerminalChunk(data)));
        if (typeof ResizeObserver !== "undefined" && host.current) {
          observer = new ResizeObserver(resize);
          observer.observe(host.current);
        }
      } catch (error) {
        // A real failure with a real reason (the emulator could not load, the webview refused the
        // chunk, …) — shown verbatim rather than collapsed into a generic "something went wrong".
        if (!disposed) {
          setRun({
            state: "failed",
            shell: "",
            cwd: "",
            message: error instanceof Error ? error.message : String(error),
          });
        }
      }
    };

    void start();
    return () => {
      disposed = true;
      observer?.disconnect();
      unsubscribe?.();
      const id = session.current;
      session.current = "";
      // Closing the tab ends the shell (and the jobs it started). Nothing is left running.
      if (id) void killTerminal(id);
      term.current?.dispose();
      term.current = null;
    };
  }, [boot]);

  const stateLabel =
    run.state === "running"
      ? t("rail.terminalRunning")
      : run.state === "exited"
        ? typeof run.exitCode === "number"
          ? t("rail.terminalExitedCode", { code: run.exitCode })
          : t("rail.terminalExited")
        : run.state === "failed"
          ? t("rail.terminalFailed")
          : t("rail.terminalStarting");

  return (
    <div data-testid="terminal-view">
      <div className="rail-muted mb-t2" data-testid="terminal-notice">
        {t("rail.terminalAuthority")}
      </div>
      <div className="flex items-center gap-t2 mb-t2">
        <span
          className="text-caption px-2 py-[2px] rounded-pill border border-line text-muted"
          data-testid="terminal-state"
        >
          {stateLabel}
        </span>
        <button
          className="rail-action ml-auto"
          onClick={() => {
            if (session.current) void killTerminal(session.current);
          }}
          disabled={run.state !== "running"}
          data-testid="terminal-kill"
        >
          {t("rail.terminalKill")}
        </button>
      </div>
      <div
        className="rail-terminal-host"
        aria-label={t("rail.terminalHostLabel")}
        data-testid="terminal-host"
        ref={host}
      />
      {/* The two facts a terminal must not lie about, taken from the session itself. */}
      <div className="rail-terminal-fact mt-t2">
        <span className="rail-terminal-label">{t("rail.terminalShellLabel")}</span>
        <span className="rail-terminal-path" data-testid="terminal-shell">
          {run.shell || t("rail.terminalNotStarted")}
        </span>
      </div>
      <div className="rail-terminal-fact">
        <span className="rail-terminal-label">{t("rail.terminalCwdLabel")}</span>
        <span className="rail-terminal-path" data-testid="terminal-cwd">
          {run.cwd || t("rail.terminalNotStarted")}
        </span>
      </div>
      <div className="rail-muted mt-t2" data-testid="terminal-boundary">
        {t("rail.terminalBoundary")}
      </div>
      {run.state === "failed" && (
        <div className="rail-error mt-t2" data-testid="terminal-error">
          {t("rail.terminalStartFailed", { error: run.message || t("rail.terminalNoReason") })}
        </div>
      )}
      {(run.state === "exited" || run.state === "failed") && (
        <button
          className="rail-action mt-t2"
          onClick={() => setBoot((n) => n + 1)}
          data-testid="terminal-restart"
        >
          {t("rail.terminalRestart")}
        </button>
      )}
    </div>
  );
}

/** **「计划」面＝历史计划记录**（F-10 ①）：逐份列出这一会话里**历次** `todo_write` 的快照
 *  （每份一行「计划 d/t」（既有词条）＋它自己的待办），**不读活的 `todo`** ⇒ 与内容区那一行
 *  **不再展示同一件事**。没有历史 ⇒ 沿用既有那句提示（`rail.progressEmpty`），零新文案。 */
function ProgressSummary({ running, toolNames, planHistory }: {
  running: boolean; toolNames: string[]; planHistory: PlanSnapshot[];
}) {
  const { t } = useTranslation();
  if (planHistory.length) {
    return (
      <div className="rail-todo-list" data-testid="rail-plan-history">
        {planHistory.map((snapshot, snap) => (
          <div key={snap} data-testid={`rail-plan-snapshot-${snap}`}>
            <div className="rail-muted">
              {t(snapshot.done === snapshot.total ? "progress.planDone" : "progress.plan",
                { done: snapshot.done, total: snapshot.total })}
            </div>
            {snapshot.todos.map((item, index) => (
              <div className={"rail-todo " + item.status} key={index}>
                <span className="rail-todo-mark" />
                <span>{item.content}</span>
              </div>
            ))}
          </div>
        ))}
        {running && (
          <div className="rail-muted">
            {toolNames.length ? t("rail.toolCallsSoFar", { count: toolNames.length }) : t("rail.working")}
          </div>
        )}
      </div>
    );
  }
  if (running) {
    return (
      <div className="rail-muted">
        {toolNames.length ? t("rail.workingWithCalls", { count: toolNames.length }) : t("rail.workingOnTask")}
      </div>
    );
  }
  return (
    <div className="rail-muted">
      {t("rail.progressEmpty")}
    </div>
  );
}

const errorText = (error: unknown) => error instanceof Error ? error.message : String(error);

// Static preview, not a trusted browser: parse into an inert template, then remove
// active/navigation elements before the fragment ever receives a browsing context.
function staticHtml(source: string): string {
  const template = document.createElement("template");
  template.innerHTML = source;
  template.content.querySelectorAll("script,noscript,template,math,meta,base,link,iframe,frame,frameset,object,embed,form,foreignObject,animate,animateMotion,animateTransform,set").forEach((node) => node.remove());
  template.content.querySelectorAll("*").forEach((node) => {
    for (const attr of Array.from(node.attributes)) {
      const name = attr.name.toLowerCase();
      if (name.startsWith("on") || ["href", "xlink:href", "srcdoc", "srcset", "action", "formaction", "ping", "target", "background"].includes(name) ||
          (name === "src" && !/^(data:image\/|blob:)/i.test(attr.value))) node.removeAttribute(attr.name);
    }
  });
  const policy = "default-src 'none'; script-src 'none'; connect-src 'none'; frame-src 'none'; child-src 'none'; object-src 'none'; form-action 'none'; base-uri 'none'; img-src data: blob:; style-src 'unsafe-inline'; font-src 'none'; media-src 'none'";
  return `<!doctype html><html><head><meta http-equiv="Content-Security-Policy" content="${policy}"><meta name="referrer" content="no-referrer"></head><body>${template.innerHTML}</body></html>`;
}

export function ArtifactViewer({
  sessionId,
  artifact,
  content,
  onReload,
  onBack,
  onOpenEntry,
  headerActions,
  collectionLabel,
  backLabel,
  onRevealCurrent,
  protectedSession = false,
  pageOwned = false,
  compact = false,
  compactActionsTarget,
}: {
  sessionId: string;
  artifact: PreviewArtifact;
  content: ArtifactContent | null;
  onReload: () => Promise<void>;
  onBack: () => void;
  // Folder listings: open a child entry in the viewer (files and subfolders alike).
  onOpenEntry?: (path: string) => void;
  headerActions?: ReactNode;
  collectionLabel?: string;
  backLabel?: string;
  onRevealCurrent?: () => void;
  protectedSession?: boolean;
  pageOwned?: boolean;
  compact?: boolean;
  compactActionsTarget?: HTMLElement | null;
}) {
  const { t } = useTranslation();
  const [reloadKey, setReloadKey] = useState(0);
  const historical = !!artifact.history_status;
  const fromReply = artifact.replyId !== undefined;
  const actionsInTabBar = compact && compactActionsTarget !== undefined;
  const versionUnknown = fromReply ? "rail.replyArtifactVersionUnknown" : "rail.taskArtifactVersionUnknown";
  const mediaPath = content?.kind === "video" || content?.kind === "audio" ? artifact.path : "";
  const mediaUrl = useArtifactStream(sessionId, mediaPath, reloadKey, protectedSession, historical, artifact.replyId ?? undefined);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [actionError, setActionError] = useState("");
  const [actionMenu, setActionMenu] = useState<RowMenuState | null>(null);
  const alive = useRef(true);
  useLayoutEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);
  const html = useMemo(() => content?.kind === "html" ? staticHtml(content.content || "") : "", [content]);
  type FileAction = "open" | "reveal" | "copy" | "download";
  const actions: FileAction[] = historical ? (content?.historical === true ? ["download"] : []) : [
    ...(protectedSession ? [] as FileAction[] : ["open", "reveal"] as const),
    ...(content?.kind === "folder" ? [] as FileAction[] : ["download"] as const),
    "copy",
  ];
  const actionLabels: Record<FileAction, string> = {
    open: "rail.openOriginal", reveal: "rail.showInFolder", copy: "rail.copyPath",
    download: fromReply ? "rail.replyArtifactDownload" : historical ? "rail.taskArtifactDownload" : "rail.downloadOriginal",
  };
  const perform = async (action: FileAction) => {
    if (busy || !actions.includes(action)) return;
    if (action === "open" && (content?.kind === "html" || kindFromPath(artifact.path) === "html")
      && !window.confirm(t("rail.openHtmlOriginalConfirm"))) return;
    setBusy(action); setNotice(""); setActionError("");
    try {
      if (action === "download") {
        const url = typeof artifact.replyId === "string" ? await prepareArtifactDownload(sessionId, artifact.path, true, artifact.replyId)
          : historical ? await prepareArtifactDownload(sessionId, artifact.path, true)
          : protectedSession ? await assistantArtifactBlob(sessionId, artifact.path) : await prepareArtifactDownload(sessionId, artifact.path);
        if (!alive.current) return;
        const link = document.createElement("a");
        link.href = url; link.download = artifact.name; link.rel = "noopener noreferrer";
        document.body.appendChild(link); link.click(); link.remove();
        setNotice(t("rail.downloadHandedOff"));
      } else if (action === "copy") {
        if (!navigator.clipboard) throw new Error(t("rail.clipboardUnavailable"));
        await navigator.clipboard.writeText(content?.abs_path || artifact.abs_path || artifact.path);
        if (alive.current) setNotice(t("rail.pathCopied"));
      } else {
        const result = await revealArtifact(sessionId, artifact.path, action);
        if (!alive.current) return;
        if (!result.ok) throw new Error(result.error || t("rail.actionFailed"));
        setNotice(t("rail.openRequested"));
      }
    } catch (error) {
      if (alive.current) setActionError(errorText(error));
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const toolbar = (
      <div className={"artifact-toolbar" + (compact ? " compact" : "")}
        style={actionsInTabBar ? { padding: 0, border: 0 } : undefined}
        role="group" aria-label={t("rail.fileActions")}
        onKeyDownCapture={event => { if (event.key === "Escape" && actionMenu) {event.preventDefault();event.stopPropagation();setActionMenu(null);} }}>
        {compact && !actionsInTabBar && <><button autoFocus className="artifact-icon-btn" onClick={onBack} aria-label={backLabel || t("rail.backToArtifacts")} title={t("common.back")}><Icon name="arrowLeft" size={15}/></button>
          <span className="artifact-location" title={artifact.path}>{historical && !fromReply ? t("rail.taskArtifactVersion") :
            artifact.registered ? [t(artifact.report ? "rail.executionReport" : "rail.registeredFile"), artifact.provenance].filter(Boolean).join(" · ") : ""}</span></>}
        {!pageOwned && !compact && <button className="artifact-control" aria-label={t("rail.refreshPreview")} title={t("rail.refreshPreview")} aria-busy={!content} onClick={() => { setReloadKey((k) => k + 1); void onReload(); }}>{t("rail.refreshPreview")}</button>}
        {compact ? <RowKebab open={!!actionMenu} label={t("rail.fileActions")} testId="preview-file-actions" onToggle={() => setActionMenu(null)} onOpenAt={anchor => setActionMenu(rowMenuFromAnchor("preview",anchor))}>
          {actionMenu && <RowMenuPanel top={actionMenu.top} left={actionMenu.left} onClose={() => setActionMenu(null)} testId="preview-file-menu">
            <div className="artifact-menu-details" role="presentation"><div>{artifact.path}</div>{artifact.provenance && <div>{artifact.provenance}</div>}</div>
            <button className="artifact-menu-action" role="menuitem" onClick={() => {setActionMenu(null);setReloadKey(value => value + 1);void onReload();}}>{t("rail.refreshPreview")}</button>
            {onRevealCurrent && <button className="artifact-menu-action" role="menuitem"
              onClick={() => {setActionMenu(null);onRevealCurrent();}}>{t("rail.taskArtifactCurrentFile")}</button>}
            {artifact.onRevise && <button className="artifact-menu-action" role="menuitem"
              onClick={() => {setActionMenu(null);artifact.onRevise?.();}}>{t("projectHome.modify")}</button>}
            {actions.map(action => <button key={action} className="artifact-menu-action" role="menuitem" disabled={!!busy}
              onClick={() => {setActionMenu(null);void perform(action);}}>
              {t(actionLabels[action])}
            </button>)}
          </RowMenuPanel>}
        </RowKebab> : actions.map(action => <button key={action} className="artifact-control" disabled={!!busy}
          onClick={() => void perform(action)}>{t(actionLabels[action])}</button>)}
      </div>
  );

  return (
    <div className="artifact-viewer">
      {!pageOwned && !compact && <div className="artifact-head">
        <button autoFocus className="artifact-icon-btn" onClick={onBack} aria-label={backLabel || t("rail.backToArtifacts")} title={backLabel || t("common.back")}>
          <Icon name="arrowLeft" size={16} />
        </button>
        <div className="artifact-heading">
          <div className="artifact-title"><span>{collectionLabel || t("rail.workspaceFiles")}</span><span className="artifact-sep">/</span><span>{artifact.name}</span></div>
          <div className="artifact-path">{artifact.path}</div>
        </div>
        {headerActions}
      </div>}
      {actionsInTabBar ? compactActionsTarget && createPortal(toolbar, compactActionsTarget) : toolbar}
      <div role="status" aria-live="polite" className={actionError ? "rail-error artifact-status" : "rail-muted artifact-status"}>
        {busy ? t("rail.actionPending") : actionError || notice}
      </div>
      <div className="artifact-preview">
        {!content ? (
          <div className="rail-muted">{t("common.loading")}</div>
        ) : content.error || content.ok === false ? (
          <div className="rail-error artifact-status" role="status">{content.code === "task_artifact_version_unknown"
            ? t(versionUnknown) : content.error || t("rail.previewUnavailable")}{" "}
            {artifact.replyId !== null && <button className="artifact-control" onClick={() => void onReload()}>{t("rail.retry")}</button>}</div>
        ) : content.kind === "html" ? (
          <iframe
            key={`${artifact.path}-${reloadKey}`} title={t("rail.filePreview")}
            sandbox="" referrerPolicy="no-referrer" className="artifact-frame" srcDoc={html}
          />
        ) : content.kind === "markdown" ? (
          <div className="artifact-md">
            <Markdown text={content.content || ""} onOpenArtifact={onOpenEntry} />
          </div>
        ) : content.kind === "image" ? (
          <img className="artifact-image" src={content.data_url} alt={artifact.name} />
        ) : content.kind === "pdf" ? (
          <PdfPreview key={reloadKey} dataUrl={content.data_url || ""} />
        ) : content.kind === "video" || content.kind === "audio" ? (
          <div className="artifact-media">{content.kind === "video"
            ? <video key={reloadKey} src={mediaUrl} controls preload="metadata" aria-label={artifact.name} onError={() => setActionError(t("rail.mediaFailed"))} />
            : <audio key={reloadKey} src={mediaUrl} controls preload="metadata" aria-label={artifact.name} onError={() => setActionError(t("rail.mediaFailed"))} />}</div>
        ) : content.kind === "csv" ? (
          <CsvTable text={content.content || ""} />
        ) : content.kind === "sheet" ? (
          <SheetViewer dataUrl={content.data_url || ""} />
        ) : content.kind === "folder" ? (
          // A linked directory (e.g. a skill package): render the listing, click through.
          <div className="artifact-folderlist" data-testid="artifact-folder">
            {(content.entries || []).map((e) => (
              <button
                key={e.name}
                className="artifact-folder-row"
                onClick={() => onOpenEntry?.(`${artifact.path.replace(/\/+$/, "")}/${e.name}`)}
              >
                <Icon name={e.dir ? "folder" : "file"} size={14} />
                <span className="artifact-folder-name">{e.name}</span>
              </button>
            ))}
            {!content.entries?.length && <div className="rail-muted">{t("rail.folderEmpty")}</div>}
          </div>
        ) : content.kind === "office" ? (
          <OfficeDocumentPreview
            sessionId={sessionId}
            path={artifact.path}
            name={artifact.name}
            reloadKey={reloadKey}
            historical={historical}
            replyId={artifact.replyId ?? null}
            fromReply={fromReply}
            protectedSession={protectedSession}
            canOpenOriginal={actions.includes("open")}
            onOpenOriginal={() => void perform("open")}
          />
        ) : (
          typeof content.content === "string"
            ? (content.kind === "code" || isCodeLanguageDetected(artifact.name, content.content)
              ? <CodeSyntaxView code={content.content} filename={artifact.name} />
              : <pre className="artifact-code">{content.content}</pre>)
            : <p className="rail-muted artifact-status">{t("rail.previewUnavailable")}</p>
        )}
        {content?.truncated && <p className="rail-muted artifact-status" role="status">{t("rail.previewTruncated")}</p>}
      </div>
    </div>
  );
}

const MAX_TABLE_ROWS = 500;

function GridTable({ rows, note }: { rows: unknown[][]; note?: string }) {
  const { t } = useTranslation();
  const [head, ...body] = rows;
  return (
    <div className="artifact-tablewrap">
      <table className="artifact-table">
        {head && (
          <thead>
            <tr>{head.map((c, i) => <th key={i}>{String(c ?? "")}</th>)}</tr>
          </thead>
        )}
        <tbody>
          {body.slice(0, MAX_TABLE_ROWS).map((r, i) => (
            <tr key={i}>{r.map((c, j) => <td key={j}>{String(c ?? "")}</td>)}</tr>
          ))}
        </tbody>
      </table>
      {(note || body.length > MAX_TABLE_ROWS) && (
        <div className="rail-muted artifact-table-note">
          {note}
          {body.length > MAX_TABLE_ROWS ? t("rail.tableTruncated", { max: MAX_TABLE_ROWS, count: body.length }) : ""}
        </div>
      )}
    </div>
  );
}

// Minimal RFC-4180-ish CSV parsing: quoted fields, escaped quotes, CRLF. TSV via tab sniffing.
function parseCsv(text: string): string[][] {
  const delim = text.includes("\t") && !text.split("\n")[0]?.includes(",") ? "\t" : ",";
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"') {
        if (text[i + 1] === '"') {
          cell += '"';
          i++;
        } else quoted = false;
      } else cell += ch;
    } else if (ch === '"') quoted = true;
    else if (ch === delim) {
      row.push(cell);
      cell = "";
    } else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      row.push(cell);
      cell = "";
      rows.push(row);
      row = [];
    } else cell += ch;
  }
  if (cell !== "" || row.length) {
    row.push(cell);
    rows.push(row);
  }
  return rows.filter((r) => r.some((c) => c !== ""));
}

function CsvTable({ text }: { text: string }) {
  const { t } = useTranslation();
  const rows = parseCsv(text);
  if (!rows.length) return <div className="rail-muted artifact-table-note">{t("rail.emptyFile")}</div>;
  return <GridTable rows={rows} />;
}

// xlsx/xls preview via SheetJS (loaded on demand — it's a heavy module): sheet tabs + a capped
// grid. Real spreadsheet work belongs in Numbers/Excel via "Open in default app".
function SheetViewer({ dataUrl }: { dataUrl: string }) {
  const { t } = useTranslation();
  const [sheets, setSheets] = useState<{ name: string; rows: (string | null)[][]; bodyRowCount: number }[] | null>(null);
  const [error, setError] = useState("");
  const [active, setActive] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setSheets(null);
    setError("");
    setActive(0);
    const base64 = dataUrl.split(",")[1] || "";
    import("xlsx")
      .then((XLSX) => {
        if (cancelled) return;
        const wb = XLSX.read(base64, { type: "base64", sheetStubs: true });
        setSheets(
          wb.SheetNames.map((name) => {
            const sheet = wb.Sheets[name];
            const ref = sheet["!ref"];
            if (!ref) return { name, rows: [], bodyRowCount: 0 };
            const { s: start, e: end } = XLSX.utils.decode_range(ref);
            const rows: (string | null)[][] = [];
            const lastPreviewRow = Math.min(end.r, start.r + MAX_TABLE_ROWS);
            for (let r = start.r; r <= lastPreviewRow; r++) {
              const row: (string | null)[] = [];
              for (let c = start.c; c <= end.c; c++) {
                const cell = sheet[XLSX.utils.encode_cell({ r, c })];
                // SheetJS can store an uncached formula as a stub with a placeholder zero.
                if (!cell || cell.t === "z" || cell.v == null) {
                  row.push(cell?.f ? null : "");
                } else {
                  row.push(XLSX.utils.format_cell(cell));
                }
              }
              rows.push(row);
            }
            return { name, rows, bodyRowCount: end.r - start.r };
          }),
        );
      })
      .catch((e) => !cancelled && setError(String(e?.message || e)));
    return () => {
      cancelled = true;
    };
  }, [dataUrl]);

  if (error) return <div className="rail-error artifact-table-note">{t("rail.parseSheetFailed", { error })}</div>;
  if (!sheets) return <div className="rail-muted artifact-table-note">{t("rail.parsingSheet")}</div>;
  const sheet = sheets[active];
  const pending = t("rail.formulaPendingRecalculation");
  return (
    <div className="sheet-viewer">
      {sheets.length > 1 && (
        <div className="sheet-tabs">
          {sheets.map((s, i) => (
            <button key={s.name} className={"sheet-tab" + (i === active ? " active" : "")} onClick={() => setActive(i)}>
              {s.name}
            </button>
          ))}
        </div>
      )}
      {sheet?.rows.length ? (
        <GridTable
          rows={sheet.rows.map((row) => row.map((cell) => cell ?? pending))}
          note={sheet.bodyRowCount > MAX_TABLE_ROWS
            ? t("rail.tableTruncated", { max: MAX_TABLE_ROWS, count: sheet.bodyRowCount })
            : undefined}
        />
      ) : <div className="rail-muted artifact-table-note">{t("rail.emptySheet")}</div>}
    </div>
  );
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes)) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatTime(epochSeconds: number): string {
  if (!epochSeconds) return "";
  return new Date(epochSeconds * 1000).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
}
