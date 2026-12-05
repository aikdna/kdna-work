import { useMemberConversation } from "./useMemberConversation";
import {useSessionUnread} from "./useSessionUnread";
import { useConversationReading } from "./useConversationReading";
import { useTurnTiming, withTurnEvidence } from "./useTurnTiming";
import { revealResponseError } from "./responseDock";
import { conversationVoiceOwner, voiceConversation, VOICE_TEST_OWNER } from "./dictationDraft";
import {applyToolProposal, applyToolStarted, applyToolCompletion, settleUnfinishedTools, RECONNECT_DELAYS} from "./sessionRecovery";
import { displaySessionTitle, turnInputText } from "./humanize";
import { MODELS_CHANGED } from "./modelEvents";
import {AssistantActivity, type AssistantPending} from "./components/AssistantActivity";
import {AssistantProjectUpdates} from "./components/AssistantProjectUpdates";
import { AssistantEntryState, AssistantSessionPanel } from "./components/AssistantWorkspace";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type PointerEvent,
} from "react";
import { useTranslation } from "react-i18next";
import { planHistoryOf } from "./planHistory";
import { PROJECTS_CHANGED, addProjectMember, applyProjectPlan, confirmProjectPlan, continueProject, getProjectDetail, planProject, removeProjectMember, projectTaskFollowupOf, projectTaskRunWorkspace, runProjectTask, updateProjectMember, type ProjectDetail as ProjectDetailData, type ProjectPlanDraft } from "./api";
import { DEFAULT_PROMOTION_CHOICE, PromotionDialog, promotionRuns, promotionViewOf,
         type PromotionChoice } from "./projectPromotion";
import { objectViewOf, type ComposerSurface } from "./composerDock";
import { ProjectWizard, wizardRuns, type WizardDraft } from "./projectWizard";
import { ProjectCreationWelcome } from "./components/ProjectCreationWelcome";
import { ProjectAssistantCreation } from "./components/ProjectAssistantCreation";
import { useSuperAssistant } from "./useSuperAssistant";
import { ProjectDetailView } from "./components/ProjectNavigation";
import type {ProjectJudgmentIntent,ProjectReadingState} from "./components/ProjectDetailView";
import { PhoneConnections } from "./components/PhoneConnections";
import { useAssistantPhoneRequests } from "./useAssistantPhoneRequests";
import { useAssistantModelSetup } from "./useAssistantModelSetup";
import { isModelUnavailableAssistantTask } from "./components/AssistantTaskDetail";
import { AssistantPreferences, SuperAssistantNaming, SuperAssistantView } from "./components/SuperAssistantView";
import {
  announceInboxUnlock,
  openAssistantConversation, knownAssistantConversation, isAssistantSession, isProjectEmployeeSession,
  finalizeAutomationRun,
  DEFAULT_PRODUCT_CAPABILITIES,
  getCapabilities,
  getHealth,
  type ProductCapabilities,
  getProjects,
  getRecentWorkspaces,
  getSessionMessages,
  getSessions,
  announceAutomationsChanged,
  announceSessionsChanged,
  announceInboxChanged,
  announceProjectsChanged,
  announceNewTask,
  announceGoalsChanged,
  announceTasksChanged,
  announceDevicesChanged,
  announceCloudChanged,
  SESSIONS_CHANGED,
  INBOX_CHANGED,
  ASSISTANT_CONTEXT_CHANGED,
  connectEvents,
  getSettings,
  setDefaultModel,
  getPersonas,
  getInbox,
  isPermissionMode,
  getUnattended,
  openWorkspace,
  PERSONAS_CHANGED,
  resolveInboxItem,
  deleteSession,
  renameSession,
  runAutomation,
  savePersonalMemory,
  setSessionFlags,
  setSurfaces as saveSurfaces,
  setUnattended,
  announceWallChanged,
  setAssistantContext,
  WALL_CHANGED,
  WALL_RECHECK,
  wallRefresh,
  wallStatus,
  type WallStatus,
  Session,
  type PreparedProjectFeedback,
  type InboxItem,
  type DispatchedTask,
  type MessageSource,
  type Persona,
  type RecentWorkspace,
  type SurfaceVisibility,
  type TaskJudgmentDetail,
  type WorkspaceCommandTrust,
  getSessionPreview,
  stopSessionPreview,
  hardStopSession,
  hardStopAll,
  type SessionPreview,
} from "./api";
import type {
  Attachment,
  Item,
  ApprovalDecision,
  PersonalContextTrace,
  PromptIdentity,
  PromptKind,
  ReadTrace,
  SessionInfo,
  SessionUsage,
  TodoItem,
  TurnKdna,
  WsEvent,
  UserSubmission,
} from "./types";
import { artifactReplyIdOf, linkedArtifactWritesOf } from "./types";
import { isProjectScoped } from "./personaScope";
import { baseName } from "./paths";
import { parseSessionTimestamp } from "./timestamps";
import { usableSpaces } from "./recentSpaces";
import {
  appendUserTurn,
  itemsFromMessages,
  modelSwitchText,
  normalizePersonalContextTrace,
  normalizeReadTrace,
  normalizeTurnKdna,
} from "./itemsFromMessages";
import { addTurnUsage, applySessionLimits, applyTurnRouting, emptyUsage, usageFromMessages } from "./usage";
import { streamMode } from "./streamGate";
import { InboxItemCard } from "./components/InboxItemCard";
import { isTauri, platformOS, startWindowDrag, takePendingOpenKdna, type ClaimedKdnaFile } from "./tauri";
import { Icon } from "./components/Icon";
import { BRAND_FINISH_DURATION_MS, BrandMark } from "./components/BrandMark";
import { NotificationBellMenu, Sidebar } from "./components/Sidebar";
import { ConversationProgress, Transcript } from "./components/Transcript";
import { Composer, type ComposerDraft } from "./components/Composer";
import { setComposerTextDraftOwner, WorkTextDraft } from "./composerTextDraft";
import { WorkJudgmentControl } from "./components/WorkJudgmentControl";
import { useKdnaJourneyPreview } from "./components/KdnaJourneyPreview";
import { taskJudgmentErrorKey } from "./components/TaskJudgmentPicker";
import { Markdown,ArtifactOpenContext } from "./components/Markdown";
import { SearchModal } from "./components/SearchModal";
import {
  CommandPalette,
  useCommandPaletteShortcut,
  type CommandPaletteProject,
  type WorkspaceAutonomyMode,
} from "./components/CommandPalette";
import { QuickCaptureModal, useQuickCaptureShortcut } from "./components/QuickCaptureModal";
import { ChatHistoryMemoryDrawer, type ChatDrawerTab } from "./components/ChatHistoryMemoryDrawer";
import { createNote, createUnifiedMemory } from "./api/soulMemoryNotes";
import { FeedbackToJudgmentSheet } from "./components/FeedbackToJudgmentSheet";
import { listTurnCheckpoints, type TurnCheckpoint } from "./api/turnCheckpoints";
import type { AssetTaskRerunPayload } from "./api/kdnaFeedback";
import { SessionIntro } from "./components/SessionIntro";
import { AssistantWelcome } from "./components/AssistantWelcome";
import type { RailMode } from "./components/RailModeSwitch";
import { CreateKdnaModal, type CreateSource } from "./components/CreateKdnaModal";
import { FolderGate } from "./components/FolderGate";
import { Onboarding } from "./components/Onboarding";
import { ScheduledView } from "./components/ScheduledView";
import { RightRail, type RailArtifactIntent, type RailViewId } from "./components/RightRail";
import { HudPanel } from "./components/HudPanel";
import { ResidentHead } from "./components/ResidentHead";
import { HudFactsProvider } from "./hudFacts";
import { TurnHistoryMenu, buildTurnIndex } from "./components/TurnHistoryMenu";
import { SUBAGENT_TOOL } from "./components/TurnProgress";
import { getSessionLimits } from "./api/routingAndLimits";
import { useKdnaFact } from "./useKdnaFact";
import { IntegrationsView } from "./components/IntegrationsView";
import { kdnaNavigationView, type KdnaNavigationView } from "./components/KdnaNavigationModel";
import { KdnaPanel, type CreationStudioSeed } from "./components/KdnaPanel";
import { useReaderViewStyle } from "./components/KdnaEmbeddedReader";
import { SettingsView, type SetTab } from "./components/SettingsView";
import { PersonaView } from "./components/PersonaView";
import { AuditView } from "./components/AuditView";
import { InboxView } from "./components/InboxView";
import { GoalsView } from "./components/GoalsView";
import { EmployeeRosterView } from "./components/EmployeeRosterView";
import { EmployeeView, type EmployeeRecordReading } from "./components/EmployeeView";
import { ProjectMemberComposer } from "./components/ProjectMemberComposer";
import { EmployeePanel } from "./components/EmployeePanel";
import { ProjectHomePanel } from "./components/ProjectHomePanel";
import { projectArtifactsOf } from "./projectArtifacts";
import { DEFAULT_START_STRATEGY, memberOf, startableTasksOf, subjectOfProjectDetail,
         type ProjectTaskLike, type StartStrategy, type RecordTarget } from "./projectBoard";
import { TasksView } from "./components/TasksView";
import { LoginWall } from "./components/LoginWall";

import { UpdateBanner } from "./components/UpdateBanner";
import { UpdateCenter } from "./components/UpdateCenter";
import { isKdnaFileName, listenPendingOpenKdna, readDroppedKdnaFiles } from "./openFile";
import {
  KDNA_CLOSE_RECENT_EVENT,
  type ExternalReaderOpenInput,
  type StartTaskJudgmentOptions,
} from "./components/KdnaEmbeddedReader/kdnaReaderTypes";
import { ApprovalCard, type PlannedJudgmentTarget } from "./components/ApprovalCard";
import { DirectoryRequestCard } from "./components/DirectoryRequestCard";
import { PlanCard } from "./components/PlanCard";
import { WorkspaceTrustPrompt } from "./components/WorkspaceTrustPrompt";

const newId = () =>
  (crypto as any).randomUUID ? crypto.randomUUID().slice(0, 12) : Math.random().toString(36).slice(2, 14);

function workJudgmentErrorKey(code: string) {
  return taskJudgmentErrorKey(code) ?? ({
    KDNA_WORK_SELECTION_UNAVAILABLE: "workJudgment.unavailable",
    KDNA_WORK_SELECTION_LOCKED: "workJudgment.locked",
    KDNA_WORK_SELECTION_INTERRUPTED: "workJudgment.interrupted",
    KDNA_WORK_BINDING_INVALID: "workJudgment.bindingUnavailable",
  } as Record<string, string>)[code] ?? (code?.startsWith("KDNA_TASK_BINDING_") ? "workJudgment.bindingUnavailable" : undefined);
}

const suggestionDefs = (t: (k: string) => string) => [
  { ico: "⚙", text: t("app.sugTests") },
  { ico: "✦", text: t("app.sugOverview") },
  { ico: "↻", text: t("app.sugFixBuild") },
];

// Tools whose success means a new/changed file should show up under Artifacts right away.
const FILE_WRITE_TOOLS = new Set(["write_file", "apply_patch", "apply_unified_diff", "replace_in_file"]);

// Models sometimes pass todo items as bare strings instead of {content, status} objects (the
// backend tool normalizes them the same way; the GUI reads the raw proposal args, so mirror it).
function normalizeTodos(raw: unknown): TodoItem[] {
  if (!Array.isArray(raw)) return [];
  const statuses = new Set(["pending", "in_progress", "done"]);
  return raw.map((entry: any) => {
    if (entry && typeof entry === "object") {
      const status = entry.status === "completed" ? "done" : entry.status; // common model alias
      return {
        content: String(entry.content ?? ""),
        status: statuses.has(status) ? status : "pending",
      };
    }
    return { content: String(entry ?? ""), status: "pending" as const };
  });
}

// Fallbacks used only before the persona list loads (the in-component, family-aware
// needsWorkspace/gatesWorkspace consult the real persona once available).
const needsWorkspaceFallback = (a: string) => a === "code" || a === "cowork";
const gatesWorkspaceFallback = (a: string) => a === "code";
/** Draft slots are scoped by assistant context + workspace. A half-typed message must survive
 *  switching tasks, and must never follow the person into another account or another folder. */
export function draftScopeFor(owner: string, workspace: string | null | undefined): string {
  return `${owner}\u0000${workspace || ""}`;
}
/** The composer is remounted per session. Assistant tasks keep their owner in the key; ordinary
 *  tasks used to share the constant "ordinary-composer", which is why switching away and back
 *  cleared the draft (V′ run `20260925T155752Z-0170eb1b`, `return-restores-work` fail). */
export function composerKey(
  assistantConversation: boolean, owner: string, scope: string, sessionId: string,
): string {
  return assistantConversation ? `${owner}:${sessionId}` : `${scope}:${sessionId}`;
}
const LAST_SESSION_KEY = "coworker:last-session-by-agent:v1";
// Only a navigation preference, never an identity, session id or authorization.
// The assistant entry resolves the current account's canonical conversation.
const LAST_CONVERSATION_KIND_KEY = "kdnawork:last-conversation-kind";
function conversationEntry(): "session" | "super-assistant" {
  try { return localStorage.getItem(LAST_CONVERSATION_KIND_KEY) === "assistant" ? "super-assistant" : "session"; }
  catch { return "session"; }
}
const NAV_COLLAPSED_KEY = "coworker:nav-collapsed:v1";
/** WF-47 (a): the message a person confirmed while something was still waiting on them. It has to
 *  survive a reload — the in-memory queue alone dropped it in silence (V2′ run
 *  `20260925T150240Z-66e1fb00`: the confirmation only worked inside one page load). One entry,
 *  cleared when that message is actually sent. */
const ABANDON_OUTBOX_KEY = "kdnawork:abandon-then-send:v1";
type AbandonOutbox = { sessionId: string; text: string; attachments?: Attachment[]; skill?: string };
export function readAbandonOutbox(): AbandonOutbox | null {
  try {
    const raw = localStorage.getItem(ABANDON_OUTBOX_KEY);
    return raw ? (JSON.parse(raw) as AbandonOutbox) : null;
  } catch { return null; }
}
export function writeAbandonOutbox(value: AbandonOutbox | null): void {
  try {
    if (value) localStorage.setItem(ABANDON_OUTBOX_KEY, JSON.stringify(value));
    else localStorage.removeItem(ABANDON_OUTBOX_KEY);
  } catch { /* a full or disabled store must not break sending */ }
}
// Side panel open/closed (D6 rev, 2026-09-16). Absent = the new default, CLOSED.
const RAIL_OPEN_KEY = "coworker:rail-open:v1";
// The panel's own width (step 5 / D14, 2026-09-16; re-shaped in step 12 / D23, 2026-09-17).
// The same per-device key is kept — the OLD values are migrated in place rather than left behind
// as an orphan key (see readRailWidth): "narrow" → the 332px default, "wide" → 460px, and any
// number is taken as it stands. From step 12 on, the value is the user's own drag.
const RAIL_WIDTH_KEY = "coworker:rail-width:v1";
// The shared workspace owns both limits. Compact columns reflow their controls;
// maximizing is an explicit action, never a side effect of the selected role.
const RAIL_MIN_W = 280;
const RAIL_DEFAULT_W = 332;
const MIN_CHAT_W = 320;
// 引用 (step 5 / D15): how many lines of a quoted answer travel into the input box.
const QUOTE_PREFILL_MAX_LINES = 6;

type LastSession = { sessionId: string; workspace: string; updatedAt: number };

// Step 12 (D23): one reader, one writer, one vocabulary for "how wide is the panel".
// The legacy two-stop strings are understood (and rewritten as numbers on the next drag), so an
// upgrade never silently resets someone's panel.
function readRailWidth(): number {
  try {
    const raw = localStorage.getItem(RAIL_WIDTH_KEY);
    if (raw === null) return RAIL_DEFAULT_W;
    if (raw === "narrow") return RAIL_DEFAULT_W;
    if (raw === "wide") return 460;
    const n = Number.parseFloat(raw);
    return Number.isFinite(n) ? Math.max(RAIL_MIN_W, Math.round(n)) : RAIL_DEFAULT_W;
  } catch {
    return RAIL_DEFAULT_W;
  }
}

function readLastSessions(): Record<string, LastSession> {
  try {
    const raw = localStorage.getItem(LAST_SESSION_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

function rememberLastSession(agent: string, sessionId: string, workspace: string | null) {
  if (!agent || !sessionId) return;
  try {
    const all = readLastSessions();
    all[agent] = { sessionId, workspace: workspace || "", updatedAt: Date.now() };
    localStorage.setItem(LAST_SESSION_KEY, JSON.stringify(all));
  } catch {
    /* localStorage may be unavailable; session restore is best effort. */
  }
}

function sessionTs(s: SessionInfo): number {
  return parseSessionTimestamp(s.updated_at) || Number(s.updated_at) || 0;
}

function resumeTargetForAgent(agent: string, sessions: SessionInfo[]): LastSession | null {
  sessions = sessions.filter((s) => !s.assistant_id);
  const remembered = readLastSessions()[agent];
  if (remembered?.sessionId) {
    const live = sessions.find((s) => s.session_id === remembered.sessionId && s.agent === agent);
    if (live || remembered.workspace) {
      return {
        sessionId: remembered.sessionId,
        workspace: live?.workspace ?? remembered.workspace ?? "",
        updatedAt: live ? sessionTs(live) : remembered.updatedAt,
      };
    }
  }
  const recent = sessions
    .filter((s) => s.agent === agent && s.session_id && !s.session_id.startsWith("__"))
    .sort((a, b) => sessionTs(b) - sessionTs(a))[0];
  return recent ? { sessionId: recent.session_id, workspace: recent.workspace || "", updatedAt: sessionTs(recent) } : null;
}

function fallbackWorkspace(current: string | null, projects: RecentWorkspace[]): string {
  if (current) return current;
  // Only a folder the user can actually open — never a dead path or a swept temp dir
  // (D5, 2026-09-16). With no usable recent the caller opens the picker instead of
  // adopting a folder that would fail on the first turn.
  return usableSpaces(projects)[0]?.path || "";
}

const WELCOME_DISMISSED_KEY = "kdna-work:welcome-dismissed";

function isWelcomeDismissed(): boolean {
  try {
    return localStorage.getItem(WELCOME_DISMISSED_KEY) === "1";
  } catch {
    return false;
  }
}

function dismissWelcome(): void {
  try {
    localStorage.setItem(WELCOME_DISMISSED_KEY, "1");
  } catch {
    /* private mode etc. */
  }
}

function wallAccountSubject(status: WallStatus | null): string | undefined {
  if (!status || status.vault_unavailable) return undefined;
  const authAvailable = status.auth_available ?? status.enabled;
  if (authAvailable && status.signed_in &&
      typeof status.user_id === "string" && status.user_id.trim() &&
      (status.region == null || status.region === "domestic" || status.region === "overseas")) {
    return JSON.stringify([status.region || "overseas", status.user_id]);
  }
  const wallRequired = status.wall_required ?? status.enabled;
  if (status.local_mode === true && !wallRequired) {
    return "local:default";
  }
  if (status.enabled &&
      typeof status.user_id === "string" && status.user_id.trim() &&
      (status.region == null || status.region === "domestic" || status.region === "overseas")) {
    return JSON.stringify([status.region || "overseas", status.user_id]);
  }
}

export function App() {
  const { t } = useTranslation();
  // Keep Reader/workspace View Style (4 Light + 4 Dark presets) synced on app mount.
  useReaderViewStyle();
  const [workspace, setWorkspace] = useState<string | null>(null);
  const [showGate, setShowGate] = useState(false);
  // Health records this value; account admission restores it before connecting a session.
  const [serverDefaultWs, setServerDefaultWs] = useState<string | null>(null);
  // The app's base space (~/.kdnawork), from settings: what the 空间 picker calls the
  // DEFAULT space, and what tells an auto-provisioned scratch dir apart from a folder the
  // user actually chose.
  const [baseSpace, setBaseSpace] = useState("");
  const [scratchBase, setScratchBase] = useState("");
  const [workspaceTrustRequest, setWorkspaceTrustRequest] =
    useState<WorkspaceCommandTrust | null>(null);
  const [agent, setAgent] = useState("cowork");
  // No baked-in model id: until health/settings answer, the composer shows its
  // honest "Loading models…" chip (a hardcoded default presented a model the
  // backend never confirmed — the "preloaded GPT" false claim).
  const [model, setModel] = useState("");
  const modelRef = useRef("");
  modelRef.current = model;
  const [configuredDefaultModel, setConfiguredDefaultModel] = useState("");
  const configuredDefaultModelRef = useRef("");
  const [emptyModelDraft, setEmptyModelDraft] = useState<{ owner: string; sessionId: string }>();
  const [models, setModels] = useState<string[]>([]);
  const [modelLabels, setModelLabels] = useState<Record<string, string>>({});
  // {full model id → context window in tokens} from the curated matrix (verified only);
  // drives the composer usage chip's context-fill meter.
  const [modelContextWindows, setModelContextWindows] = useState<Record<string, number>>({});
  // Settings: show the composer's context-window fill bar. OFF by default (owner ask),
  // so an older backend without the field also shows the session total.
  const [contextBar, setContextBar] = useState(false);
  // Per-session token usage (OPE-42): rebuilt from the transcript on session load,
  // accumulated live from assistant_message events, reset with the transcript.
  const [usage, setUsage] = useState<SessionUsage>(emptyUsage());
  const [surfaces, setSurfaces] = useState<SurfaceVisibility>({ cowork: true, chat: false, code: false });
  const [mode, setMode] = useState("interactive");
  const [modeReady, setModeReady] = useState(false);
  const modeReadyRef = useRef(false);
  const confirmedModeSession = useRef<string | null>(null);
  const [pendingMode, setPendingMode] = useState<string | null>(null);
  const modeRequest = useRef<{ id: string; sessionId: string } | null>(null);
  const [modeError, setModeError] = useState<string | null>(null);
  const [modeCheckingSlow, setModeCheckingSlow] = useState(false);
  const [modeConnectionEpoch, setModeConnectionEpoch] = useState(0);
  const reconnectState=useRef({key:"",attempts:0,seenReady:false});
  const [reconnecting,setReconnecting]=useState(false);
  const clearModeRequest = () => { modeRequest.current = null; setPendingMode(null); };
  const markModeReady = (ready: boolean) => { modeReadyRef.current = ready; setModeReady(ready); };
  const [connected, setConnected] = useState(false);
  const [running, setRunning] = useState(false);
  // Transient "Compacting context…" indicator (OPE-27): set by the `compacting` event,
  // cleared by whatever the engine emits next — the summarizer call is otherwise a
  // multi-second silent stall mid-turn.
  const [compacting, setCompacting] = useState(false);
  const [items, setItems] = useState<Item[]>([]);
  const promptItemsRef = useRef(items);
  promptItemsRef.current = items;
  const [streaming, setStreamingState] = useState("");
  // Ref mirror of `streaming`: the WS handler closure is built once per socket and can't read
  // fresh state — the interrupted/error flush below needs the live buffer at event time.
  const streamingRef = useRef("");
  const setStreaming = (value: string | ((s: string) => string)) => {
    streamingRef.current = typeof value === "function" ? value(streamingRef.current) : value;
    setStreamingState(streamingRef.current);
  };
  // Keep the streamed reasoning for the terminal message without repainting the running transcript.
  const reasoningRef = useRef("");
  const [todo, setTodo] = useState<TodoItem[]>([]);
  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [sessionListOwner, setSessionListOwner] = useState<string | null>(null);
  const [renderedConversation, setRenderedConversation] = useState<{owner:string; sid:string} | null>(null);
  const [openingHistory, setOpeningHistory] = useState<{
    ticket:{account:string;generation:number;sessionId:string};
    workspace:string;agent:string;status:"loading"|"failed";
  } | null>(null);
  const [projects, setProjects] = useState<RecentWorkspace[]>([]);
  const [sessionId, setSessionId] = useState<string>(newId());
  const [booting, setBooting] = useState(true);
  const [bootError, setBootError] = useState<string | null>(null);
  const [bootAttempt, setBootAttempt] = useState(0);
  const [backendReady, setBackendReady] = useState(false);
  const [onboarding, setOnboarding] = useState(false);
  // Resolve account access before session-specific requests or entry dialogs.
  const [wallGate, setWallGate] = useState<boolean | null>(null);
  const [wallStatusSnapshot, setWallStatusSnapshot] = useState<WallStatus | null>(null);
  const [productCapabilities, setProductCapabilities] = useState<ProductCapabilities>(
    DEFAULT_PRODUCT_CAPABILITIES,
  );
  const wallGateRef = useRef<boolean | null>(wallGate);
  wallGateRef.current = wallGate;
  const [wallChecking, setWallChecking] = useState(true);
  const [wallUnavailable, setWallUnavailable] = useState(false);
  const [wallCheckEpoch, setWallCheckEpoch] = useState(0);
  const wallIdentity = useRef<string | undefined>(undefined);
  const draftStoreMarker = useRef<string>();
  const confirmDraftOwner = useCallback((subject: string) => {
    const marker = setComposerTextDraftOwner(subject);
    if (marker && draftStoreMarker.current && marker !== draftStoreMarker.current) {
      // Another window may have signed out and then signed back in as the same person.
      announceWallChanged();
      return false;
    }
    draftStoreMarker.current = marker;
    return true;
  }, []);
  const wallStatusRequest = useRef(0);
  const probeWallOnDisconnect = useRef<(() => void) | null>(null);
  const resumeWallEntry = useRef<{ subject: string; assistantSessionId?: string }>();
  const [sessionRestoring, setSessionRestoring] = useState(true);
  const wallReady = !booting && backendReady && !wallChecking && !wallUnavailable && !wallGate;
  const assistant = useSuperAssistant(wallReady);
  const needsFreshContext = !!resumeWallEntry.current &&
    (!assistant.snapshot?.authenticated || !assistant.snapshot.context || assistant.loading || assistant.error);
  const accountReady = wallReady && !needsFreshContext;
  // Replacing this owner immediately invalidates responses from a closed account gate.
  const accountAccess = useRef({ ready: accountReady });
  if (accountAccess.current.ready !== accountReady) accountAccess.current = { ready: accountReady };
  const initializedSessionEntry = useRef<{ access: typeof accountAccess.current; bootAttempt: number } | null>(null);
  const suspendWallAccess = useCallback(() => {
    const access = accountAccess.current;
    if (!access.ready) return;
    if (wallIdentity.current && initializedSessionEntry.current?.access === access) {
      const sessionId = currentSessionId.current;
      resumeWallEntry.current = {
        subject: wallIdentity.current,
        assistantSessionId: isAssistantSession(sessionId) ? sessionId : undefined,
      };
    }
    accountAccess.current = { ready: false };
  }, []);
  const recheckWall = useCallback(() => {
    suspendWallAccess();
    wallStatusRequest.current += 1;
    setWallUnavailable(false);
    setWallChecking(true);
    setWallCheckEpoch((value) => value + 1);
  }, [suspendWallAccess]);
  // Automation-run context (§ owner ask 2026-07-04): which task an open __run__ session belongs
  // to, driving the banner + "Back to runs". Best-effort — a run session without context still
  // shows a generic banner (detected by its __run__ id).
  const [runContext, setRunContext] = useState<{ id: string; title: string } | null>(null);
  // Which automation the Automations surface opens on (set by the banner's Back link
  // or a sidebar Scheduled-band click). Cleared on leaving the surface: a remembered
  // id going stale (e.g. the automation was deleted) reopened a dead detail —
  // "Loading…" forever (owner-hit 2026-07-20). Nav re-entry should land on the list.
  const [scheduledOpenId, setScheduledOpenId] = useState<string | null>(null);
  const [gateCreate, setGateCreate] = useState(false);
  // Which Settings section the full-page Settings surface opens on (§ Settings-as-page).
  const [settingsTab, setSettingsTab] = useState<SetTab>("appearance");
  const [settingsFromPhone, setSettingsFromPhone] = useState(false);
  const [settingsFocusPhone, setSettingsFocusPhone] = useState(false);
  const [pendingPhoneAccount, setPendingPhoneAccount] = useState<string | null>(null);
  const [modelSettingsDraft, setModelSettingsDraft] = useState<{ owner: string; sessionId: string }>();
  const openSettings = (
    tab: SetTab = "appearance",
    fromPhone = false,
    options?: { focusPhone?: boolean },
  ) => {
    assistantModelSetup.discardReturn();
    setSettingsFromPhone(fromPhone);
    setSettingsFocusPhone(options?.focusPhone === true);
    setModelSettingsDraft(undefined);
    setSettingsTab(tab);
    setSurface("settings");
  };
  // Whether the default model's provider is actually configured (any provider). Drives the
  // composer's "No model connected" chip. Default true so we don't flash the chip before settings
  // load; corrected by loadSettings.
  const [modelReady, setModelReady] = useState(true);
  const [rawSurface, setSurface] = useState<
    | "session"
    | "scheduled"
    | "integrations"
    | "audit"
    | "inbox"
    // Step 16 (D30): the notification entry's second row. A full surface (not a modal) because
    // it is a page about the build — it has a channel, a source and a check result to show.
    | "updates"
    | "persona"
    | "settings"
    | "kdna"
    | "goals"
    // 员工名册 (阶段 1 ②): the roster surface — an app-level row in the rail, WORK mode's
    // "who is working" door. Read-only, so this surface introduces no mutation path.
    | "employees"
    // 员工界面／对象视图：**以员工或项目负责人为对象**的会话面。入口＝"点项目／点一条活"
    // （见本文件 Sidebar/InboxView 的 `onOpenProject`）；它**不是新的渲染**——见下面 `rawSurface`
    // 那一行：面值归一成 `"session"`，内容列复用既有会话流，差别只在右栏形态。
    | "employee"
    | "super-assistant"
    // Remote connections and received-task history.
    | "tasks"
    | "project"
    | "project-create"
    | "project-welcome"
    | "project-assistant"
  >(conversationEntry); // WORK always opens a conversation, never a persisted KDNA/settings view.
  // ⑨ 面归一化（定稿 §十三／规格 §1.15）：**员工界面／负责人界面＝既有会话面的布局调整**。
  // 面值 `"employee"` 只在**门槛输入**（`composerSurface`，读 `rawSurface`）与**入口**里存在；
  // 下游（内容列／右栏／输入框位置）**一律读归一后的 `surface`** ⇒ 复用同一条会话路径，
  // 不复制第二套渲染、也不给共用面加分支（普通会话 `rawSurface === surface`，零差异）。
  const surface = rawSurface === "employee" ? "session" : rawSurface;
  const lastWorkRawSurfaceRef = useRef<typeof rawSurface>("session");
  useEffect(() => {
    if (rawSurface !== "kdna") {
      lastWorkRawSurfaceRef.current = rawSurface;
    }
  }, [rawSurface]);
  const restoreAssistantOnBoot = useRef(surface === "super-assistant");
  // Library deep-link into the KDNA home's library sub-view (owner calibration:
  // the library lives under the KDNA home, not as a parallel surface).
  // `memberId`：点**员工行**时带上 ⇒ 进"员工界面"（Owner 20:5x 定稿：点员工＝一个人＋一条流）。
  const [projectSelection, setProjectSelection] = useState<{id: string; taskId?: string; memberId?: string} | null>(null);
  const [kdnaVisited, setKdnaVisited] = useState(false);
  const kdnaVisitedRef = useRef(false);
  kdnaVisitedRef.current = kdnaVisited;
  const [kdnaStudioSeed, setKdnaStudioSeed] = useState<CreationStudioSeed | null>(null);
  const openCreationStudioWithSeed = useCallback((seed?: CreationStudioSeed | null) => {
    if (!kdnaVisitedRef.current && seed?.startingPath) {
      setKdnaStudioSeed(seed);
    }
    setSurface("kdna");
  }, []);
  useEffect(() => {
    const onOpenStudio = (event: Event) => {
      const detail = (event as CustomEvent<CreationStudioSeed>).detail;
      openCreationStudioWithSeed(detail);
    };
    window.addEventListener("coworker:open-creation-studio", onOpenStudio);
    return () => window.removeEventListener("coworker:open-creation-studio", onOpenStudio);
  }, [openCreationStudioWithSeed]);
  const [kdnaAssetRequest, setKdnaAssetRequest] = useState<{ key: number; path?: string; documentId?: string; view?: KdnaNavigationView; scope?: string }>({ key: 0 });
  const [kdnaCurrentView, setKdnaCurrentView] = useState("manage");
  const [kdnaRecent, setKdnaRecent] = useState<{ scope: string; assets: {path: string; name: string}[] }>({scope: "", assets: []});
  const [kdnaLibraryKey, setKdnaLibraryKey] = useState(0);
  const [kdnaSoulKey, setKdnaSoulKey] = useState(0);
  const [kdnaSoulFocusTopic, setKdnaSoulFocusTopic] = useState<{ key: number; topicId: string | null } | null>(null);
  const [kdnaReaderTabCount, setKdnaReaderTabCount] = useState(0);
  const [soulCandidateCount, setSoulCandidateCount] = useState(0);
  const [chatDrawerOpen, setChatDrawerOpen] = useState(false);
  const [chatDrawerTab, setChatDrawerTab] = useState<ChatDrawerTab>("history");
  const openChatDrawer = useCallback((tab: ChatDrawerTab = "history") => {
    setChatDrawerTab(tab);
    setChatDrawerOpen(true);
  }, []);
  const openSoulScreen = useCallback((topicId?: string | null) => {
    const resolvedTopic = typeof topicId === "string" && topicId.trim() ? topicId.trim() : null;
    setKdnaSoulKey((k) => k + 1);
    setKdnaSoulFocusTopic((prev) => ({ key: (prev?.key ?? 0) + 1, topicId: resolvedTopic }));
    setSurface("kdna");
  }, []);
  const [kdnaReaderJump, setKdnaReaderJump] = useState<{
    key: number;
    assetId: string;
    version?: string;
    judgmentId?: string | null;
    title?: string;
  } | null>(null);
  const kdnaReaderJumpId = useRef(0);
  const openCitationInReader = useCallback(
    (target: { assetId: string; version?: string; judgmentId?: string | null; title?: string }) => {
      setKdnaReaderJump({
        key: ++kdnaReaderJumpId.current,
        ...target,
      });
      setSurface("kdna");
    },
    [],
  );
  // Onboarding「判断生效」时刻: bump → KdnaPanel auto-runs loadSample (the same
  // chain the "Load sample" welcome button drives) after the user clicks the
  // first-session guide card. Activation still needs the explicit confirm gate.
  const [kdnaSampleKey, setKdnaSampleKey] = useState(0);
  // A remembered Scheduled-detail target must not outlive the surface (see the
  // scheduledOpenId comment above): nav re-entry lands on the list, never a
  // possibly-deleted automation's dead detail.
  useEffect(() => {
    if (surface !== "scheduled") setScheduledOpenId(null);
  }, [surface]);
  // 阶段 1 ②: the Inbox item an employee's detail linked to. The roster renders no second queue —
  // it hands the ONE Inbox an item id to open on (highlight + scroll into view). Leaving the
  // Inbox clears it, so a later visit starts from the top like every other entry into the queue.
  const [inboxFocusId, setInboxFocusId] = useState<string | null>(null);
  const [inboxReturnTaskId, setInboxReturnTaskId] = useState<string | null>(null);
  const [assistantTaskId, setAssistantTaskId] = useState<string | null>(null);
  const [assistantLanding, setAssistantLanding] = useState<{tab: string; key: number}>({tab:"conversation",key:0});
  useEffect(() => {
    if (surface !== "inbox") { setInboxFocusId(null); setInboxReturnTaskId(null); }
  }, [surface]);
  // The persona whose detail page is showing (surface === "persona"); empty falls back to the
  // active session's persona. Phase 5 wires the grouped-nav gear + "Manage personas…" entry points.
  const [personaViewId, setPersonaViewId] = useState<string>("");
  // Where the persona page returns on "back": the active session, or Settings ▸ Personas when it
  // was opened from there (persona config now lives in Settings).
  const [personaViewReturn, setPersonaViewReturn] = useState<"session" | "settings">("session");
  const openPersona = (id: string, from: "session" | "settings" = "session") => {
    setPersonaViewReturn(from);
    setPersonaViewId(id);
    setSurface("persona");
  };
  const [browserRefreshKey, setBrowserRefreshKey] = useState(0);
  // D6 rev (owner decision 2026-09-16): the side panel starts CLOSED — the conversation is the
  // product, and the panel is a workspace the user opens when they want it. The choice is
  // remembered per device, so someone who works with it open keeps it open.
  const [railHidden, setRailHidden] = useState<boolean>(() => {
    try {
      const v = localStorage.getItem(RAIL_OPEN_KEY);
      return v === null ? true : v !== "1";
    } catch {
      return true;
    }
  });
  const setRailOpen = useCallback((open: boolean) => {
    setRailHidden(!open);
    try {
      localStorage.setItem(RAIL_OPEN_KEY, open ? "1" : "0");
    } catch {
      /* best effort */
    }
  }, []);
  // 阶段 17m (owner direction 2026-09-21): the HUD is its OWN control, not a mode of the panel.
  // Deliberately NOT persisted and deliberately independent of the rail's state: opening the card
  // must not move, resize, re-tab or scroll the panel, and closing it must not either — that
  // independence is an acceptance criterion, not an implementation detail (spec §5.2). It starts
  // closed, like every other overlay in this shell, and remembers nothing between sessions.
  const [hudOpen, setHudOpen] = useState(false);
  const [judgmentPanelSession, setJudgmentPanelSession] = useState<string | null>(null);
  const judgmentPanelOpen = judgmentPanelSession === sessionId;
  const judgmentPanelToggle = useRef<HTMLButtonElement>(null);
  const judgmentPanelClose = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    if (judgmentPanelOpen) judgmentPanelClose.current?.focus({ preventScroll: true });
  }, [judgmentPanelOpen, rawSurface]);
  const closeJudgmentPanel = () => {
    setJudgmentPanelSession(null);
    judgmentPanelToggle.current?.focus({ preventScroll: true });
  };
  const [assistantActionsTarget, setAssistantActionsTarget] = useState<HTMLDivElement | null>(null);
  const [recordResponseTarget, setRecordResponseTarget] = useState<HTMLDivElement | null>(null);
  useEffect(() => { if (!railHidden) setHudOpen(false); }, [railHidden]);
  // ── Step 12 (D23, 2026-09-17): the panel's width belongs to the user ────────────────────────
  // The old control was a two-stop switch, which the owner called out as the wrong idea: "宽度是
  // 用户自由决策". So the width is a NUMBER now — dragged at the panel's left edge, arrow-keyed
  // from the same handle, remembered per device — and the button that used to toggle it is the
  // panel's maximize instead (Codex's shape: the panel takes everything right of the sidebar).
  const [artifactPreviewOpen, setArtifactPreviewOpen] = useState(false);
  const wideRailView=artifactPreviewOpen;
  const [railPreferredWidth, setRailPreferredWidth] = useState<number>(readRailWidth);
  const [previewPreferredWidth, setPreviewPreferredWidth] = useState<number | null>(() => {
    try {
      const stored = Number(localStorage.getItem("coworker:preview-width"));
      return stored >= RAIL_MIN_W && Number.isFinite(stored) ? stored : null;
    } catch { return null; }
  });
  const [railRoomWidth, setRailRoomWidth] = useState(() => window.innerWidth);
  const railMinimum = Math.min(RAIL_MIN_W, Math.floor(railRoomWidth * .4));
  const chatMinimum = Math.min(MIN_CHAT_W, Math.floor(railRoomWidth * .5));
  const railMaximum = Math.max(railMinimum, Math.round(railRoomWidth - chatMinimum));
  const previewDefaultWidth = Math.max(RAIL_MIN_W, Math.min(960, Math.round(railRoomWidth * .62), railRoomWidth - 640));
  const preferredRailWidth = wideRailView ? previewPreferredWidth ?? previewDefaultWidth : railPreferredWidth;
  const railWidth = Math.max(railMinimum, Math.min(preferredRailWidth, railMaximum));
  const applyRailWidth = useCallback((next: number, edge?: "min" | "max") => {
    // Layout can change before its resize notification updates the rendered bounds.
    // Resolve a boundary command against the workspace at the instant of the input.
    const measured = document.querySelector(".main-workspace")?.getBoundingClientRect().width;
    const room = measured && measured > 0 ? measured : window.innerWidth;
    const minimum = Math.min(RAIL_MIN_W, Math.floor(room * .4));
    const maximum = Math.max(minimum, Math.round(room - Math.min(MIN_CHAT_W, Math.floor(room * .5))));
    const requested = edge === "min" ? minimum : edge === "max" ? maximum : Math.round(next);
    const clamped = Math.max(minimum, Math.min(requested, maximum));
    setRailRoomWidth(room);
    if (wideRailView) setPreviewPreferredWidth(clamped);
    else setRailPreferredWidth(clamped);
    try {
      localStorage.setItem(wideRailView ? "coworker:preview-width" : RAIL_WIDTH_KEY, String(clamped));
    } catch { /* best effort */ }
  }, [wideRailView]);
  // Codex's maximize: the panel takes the whole area right of the left rail and the conversation
  // column steps out of the way (it is hidden, NOT unmounted — see .main.rail-max). The previous
  // width is kept, so restoring is exact.
  const [railMaximized, setRailMaximized] = useState(false);
  const toggleRailMaximized = useCallback(() => setRailMaximized((v) => !v), []);
  // Leaving the session surface (or closing the panel) must drop the maximized state with it,
  // otherwise the next panel would open already covering the column.
  useEffect(() => {
    if (railHidden || surface !== "session") setRailMaximized(false);
  }, [railHidden, surface]);
  // ── Step 12 (D22, 2026-09-17): 历史 — the conversation's own turn index ─────────────────────
  // Built from the transcript's `items` (no new request, no new contract): one row per user
  // message, carrying the index of the node to jump to. `null` while no turn exists, which is
  // what keeps the header from drawing a button that would open an empty shell.
  const turnIndex = useMemo(() => buildTurnIndex(items), [items]);
  const [historyOpen, setHistoryOpen] = useState(false);
  // A short-lived highlight on the bubble that was just jumped to. The scroll alone leaves the
  // reader hunting for what moved; the flash says "here".
  const [flashItem, setFlashItem] = useState<number | null>(null);
  const jumpToTurn = useCallback((itemIndex: number) => {
    const host = scrollRef.current;
    if (!host) return;
    const target = host.querySelector(`[data-item-index="${itemIndex}"]`);
    if (!target) return;
    // Offset from the scroll port's own top, not scrollIntoView: the transcript sits under the
    // 48px top strip, and scrollIntoView would tuck the bubble under it.
    const top =
      host.scrollTop + target.getBoundingClientRect().top - host.getBoundingClientRect().top - 28;
    reading.holdPosition();
    host.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
    setFlashItem(itemIndex);
    window.setTimeout(() => setFlashItem((cur) => (cur === itemIndex ? null : cur)), 1400);
  }, []);
  // The popover belongs to one conversation: leaving it (or losing the header) closes the menu.
  useEffect(() => {
    setHistoryOpen(false);
  }, [sessionId]);
  // Rail judgment section: turn nonce drives the live "injected this turn"
  // pulse; create-key deep-links the KDNA panel into its create view.
  const [kdnaTurnNonce, setKdnaTurnNonce] = useState(0);
  const [kdnaCreateKey, setKdnaCreateKey] = useState(0);
  const [createKdnaOpen, setCreateKdnaOpen] = useState(false);
  // The active judgment fact — ONE fetch for the whole app (src/useKdnaFact.ts): the header
  // chip, the panel's 判断 tab and the first-session guide all read this copy. It used to be a
  // side effect of the rail's own section, which stopped working the moment the panel became
  // closed by default.
  const { fact: kdnaFact, reload: reloadKdnaFact } = useKdnaFact(sessionId, `${browserRefreshKey}|${surface}`, accountReady);
  const sessionKdna = kdnaFact.record
    ? {
        asset_id: kdnaFact.record.asset_id,
        title: kdnaFact.record.name,
        version: kdnaFact.record.version,
      }
    : null;
  // Per-turn attribution (narrative baseline §7 #4): the identity carried by the
  // LAST turn_start event — what THIS engine actually had injected at build time.
  // null = the turn carried no injection; `kdnaPerTurnKnown` distinguishes "old
  // sidecar never sends it" (fall back to the ledger-based sessionKdna) from a
  // definitive "nothing injected this turn".
  const [turnKdna, setTurnKdna] = useState<TurnKdna | null>(null);
  const [kdnaPerTurnKnown, setKdnaPerTurnKnown] = useState(false);
  const turnKdnaRef = useRef<TurnKdna | null>(null);
  const [liveReadTrace, setLiveReadTrace] = useState<ReadTrace | null>(null);
  const [livePersonalContextTrace, setLivePersonalContextTrace] = useState<PersonalContextTrace | null>(null);
  const liveReadTraceRef = useRef<ReadTrace | null>(null);
  const livePersonalContextTraceRef = useRef<PersonalContextTrace | null>(null);
  const setTurnReadTrace = (next: ReadTrace | null) => {
    liveReadTraceRef.current = next;
    setLiveReadTrace(next);
  };
  const setTurnPersonalContextTrace = (next: PersonalContextTrace | null) => {
    livePersonalContextTraceRef.current = next;
    setLivePersonalContextTrace(next);
  };
  const [temporarySession, setTemporarySession] = useState<string | null>(null);
  const ephemeral = temporarySession === sessionId;
  const [mutedSoulSession, setMutedSoulSession] = useState<string | null>(null);
  const soulMuted = mutedSoulSession === sessionId;
  const toggleSoulMuted = () => setMutedSoulSession(current => current === sessionId ? null : sessionId);
  const ephemeralRef = useRef(false);
  ephemeralRef.current = ephemeral;
  const soulMutedRef = useRef(false);
  soulMutedRef.current = soulMuted;
  // Attach the turn's judgment to the answer it belongs to. `turnKdnaRef` is written only by
  // turn_start (never by a fetch), so an item built here can only claim what the engine said.
  const withTurnKdna = <T extends { kind: "assistant" }>(item: T): T =>
    turnKdnaRef.current ? { ...item, kdna: turnKdnaRef.current } : item;
  // Left-nav collapse (⌘B): when collapsed the sidebar leaves the grid so content reclaims the
  // width; hovering the left edge peeks it back as a floating overlay. Persisted per-device.
  const [navCollapsed, setNavCollapsed] = useState<boolean>(() => {
    try { return localStorage.getItem(NAV_COLLAPSED_KEY) === "1"; } catch { return false; }
  });
  const [navPeek, setNavPeek] = useState(false);
  // Navigation has one persisted, user-controlled state, independent of browsing.
  const setNavCollapsedPersist = useCallback((v: boolean) => {
    setNavCollapsed(v);
    try { localStorage.setItem(NAV_COLLAPSED_KEY, v ? "1" : "0"); } catch { /* best effort */ }
  }, []);
  const toggleNav = useCallback(() => {
    setNavPeek(false);
    setNavCollapsedPersist(!navCollapsed);
  }, [navCollapsed, setNavCollapsedPersist]);
  // Opening a viewing surface never changes the user's navigation preference.
  const onArtifactPreview = useCallback((open: boolean) => setArtifactPreviewOpen(open), []);
  // Step 16 (D29): ⌘N starts a new task. The handler below is registered ONCE and lives up here
  // with the other accelerators, but `startNewSession` is defined further down (it reads a dozen
  // pieces of app state). A ref carries it across, so the key never re-registers on every render
  // and there is no use-before-declaration of the function itself.
  const newTaskRef = useRef<() => void>(() => {});
  const interruptRef = useRef<() => void>(() => {});
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!accountAccess.current.ready) return;
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "b") {
        e.preventDefault();
        // Step 12 (D22): the panel's toggle moved out of the topbar into the conversation header,
        // and an EMPTY conversation deliberately has no header — so ⌘⇧B becomes the door that
        // works from every state (before the first message too). ⌘B keeps the left rail.
        if (e.shiftKey) setRailOpen(railHidden);
        else toggleNav();
      }
      // ⌘N — new task (step 16, D29). Deliberately NOT guarded by the event target: the owner
      // asked for it to work while the cursor sits in the input box and inside a popover, which
      // is exactly where a "skip when the focus is an input" guard would have killed it. It is
      // guarded by shift/alt instead, so ⌘⇧N and ⌘⌥N stay free for future use, and `repeat` is
      // ignored so holding the key cannot spin up sessions.
      if (
        (e.metaKey || e.ctrlKey) &&
        !e.shiftKey &&
        !e.altKey &&
        !e.repeat &&
        e.key.toLowerCase() === "n"
      ) {
        e.preventDefault();
        // Close the rail's transient popovers the way a click outside would (step 16, D29). The
        // accelerator fires from INSIDE an open menu — that is a required case, not an accident —
        // so the menu has to be told; leaving it hanging over the fresh screen would read as a key
        // that did nothing.
        announceNewTask();
        newTaskRef.current();
      }
      // ⌘, — the platform Settings shortcut (advertised in the account menu, §26).
      if ((e.metaKey || e.ctrlKey) && e.key === ",") {
        e.preventDefault();
        setSettingsFromPhone(false);
        setSurface("settings");
      }
      // 阶段 17m: ⌘⇧I toggles the overview HUD (I = inspector). Chosen because it is the one
      // neighbouring combination this shell has NOT spent — ⌘B / ⌘⇧B / ⌘N / ⌘, are taken — and
      // because "info" is what the card is. Esc closes it, but only while it is open, so Esc
      // keeps whatever meaning the surface underneath already gave it.
      if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.key.toLowerCase() === "i") {
        e.preventDefault();
        const trigger = Array.from(document.querySelectorAll<HTMLButtonElement>('.main-chat [data-testid="hud-toggle"], .main-chat #assistant-card-toggle, .main-chat #assistant-tab-plans')).find(button => button.getClientRects().length > 0);
        trigger?.click();
      }
      // ⌘. / Ctrl+. — macOS standard out-of-band emergency stop shortcut.
      if ((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey && !e.repeat && e.key === ".") {
        e.preventDefault();
        interruptRef.current();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [toggleNav, setRailOpen, railHidden, hudOpen]);
  // Deep links into the panel (D6 rev): a caller does not just un-hide the rail, it names the
  // TAB that answers its question — "what can this session touch" → 审查, "which folder does it
  // work in" → 文件. The key drives both the tab focus and the view's own expand+scroll.
  const [sourceArtifact,setSourceArtifact]=useState<RailArtifactIntent&{context:string}>();
  const [projectPage,setProjectPage]=useState<{id:string;taskId?:string;recordSessionId?:string;title?:string;openKey?:number;judgmentIntent?:ProjectJudgmentIntent}|null>(null);
  const projectPageSequence=useRef(0);
  const projectPanelOrigin=useRef<HTMLElement|null>(null);
  const [employeeRecordSelection,setEmployeeRecordSelection]=useState<(RecordTarget & {key:number;account:string})|undefined>();
  const employeeRecordSequence=useRef(0);
  const focusTabContext = useRef("");
  const focusTabSequence = useRef(0);
  const [focusTab, setFocusTab] = useState<{ tab: RailViewId; key: number; context: string } | undefined>(undefined);
  const focusRailTab = useCallback(
    (tab: RailViewId) => {
      setRailOpen(true);
      setFocusTab({ tab, key: ++focusTabSequence.current, context: focusTabContext.current });
    },
    [setRailOpen],
  );
  const projectReadings=useRef(new Map<string,{current:ProjectReadingState}>());
  const projectReadingKey=JSON.stringify([assistant.snapshot?.context||"",projectPage?.id||""]);
  if(projectPage&&!projectReadings.current.has(projectReadingKey))projectReadings.current.set(projectReadingKey,{current:{}});
  const openProjectPage=(id:string,taskId?:string,recordSessionId?:string,judgmentIntent?:ProjectJudgmentIntent)=>{
    if (!projectPage) projectPanelOrigin.current=document.activeElement instanceof HTMLElement?document.activeElement:null;
    const openKey=++projectPageSequence.current;
    setProjectPage(current=>({id,taskId,recordSessionId,judgmentIntent,openKey,title:current?.id===id?current.title:undefined}));
    setRailOpen(false);
  };
  const closeProjectPage=()=>{
    setProjectPage(null);
    const origin = projectPanelOrigin.current;
    const fallback = document.querySelector<HTMLButtonElement>(".main-chat [data-testid='hud-toggle']");
    (origin?.isConnected && origin.getClientRects().length ? origin : fallback)?.focus({preventScroll:true});
  };
  const openJudgmentTarget = ({ projectId, taskId, expectedAssignee, expectedAttempt, reference }: PlannedJudgmentTarget) =>
    openProjectPage(projectId, taskId, undefined, { assignee: expectedAssignee, attempt: expectedAttempt, reference });
  useEffect(()=>{setProjectPage(null);},[assistant.snapshot?.context]);
  // The Space scope (folders, 2026-08-08) rides the same link: "Start working" lands on the
  // folder scope — the prerequisite to getting anything done.
  const openSpace = () => focusRailTab("files");
  // §34 (UX-016): clicking an artifact chip in the transcript must land somewhere visible —
  // RightRail opens the viewer; this just makes sure the rail isn't hidden.
  useEffect(() => {
    const show = () => setRailOpen(true);
    window.addEventListener("ocw-open-artifact", show);
    return () => window.removeEventListener("ocw-open-artifact", show);
  }, [setRailOpen]);
  // 窗 35 (2026-09-26): a conversation that has no file panel (the assistant conversations) cannot
  // show the viewer at all, so its chip click leaves Work and is handed to the system app. The
  // outcome of that hand-off belongs back in the conversation the person clicked from — otherwise
  // an app that opened behind the window, and a hand-off that failed outright, both look like
  // nothing happened (window 35: the after-click screenshot was byte-identical to the before one).
  const reportArtifactOutcome = useCallback(
    (outcome: { tone: "info" | "warn"; text: string; path: string }) => {
      setItems((prev) => [...prev, { kind: "notice", tone: outcome.tone, text: outcome.text, copyPath: outcome.path }]);
    },
    [],
  );
  // Search for an existing conversation remains in the session header.
  const [searchOpen, setSearchOpen] = useState(false);
  // Global ⌘K / Ctrl+K command palette + turn checkpoint quick rewind + K14 feedback sheet.
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [quickCaptureOpen, setQuickCaptureOpen] = useState(false);
  const [stoppingSessionId, setStoppingSessionId] = useState<string | null>(null);
  const [stopError, setStopError] = useState("");
  const stopRequestedAt = useRef<number>(0);
  const [paletteProjects, setPaletteProjects] = useState<CommandPaletteProject[]>([]);
  const [latestTurnCheckpoint, setLatestTurnCheckpoint] = useState<TurnCheckpoint | null>(null);
  const [feedbackSheet, setFeedbackSheet] = useState<{
    taskId: string;
    turnId: string;
    feedbackText: string;
    assetId?: string;
    assetVersion?: string;
    judgmentId?: string;
  } | null>(null);
  const shortcutsEnabled = accountReady && !onboarding;
  const toggleCommandPalette = useCallback(() => {
    if (!accountAccess.current.ready) return;
    setPaletteOpen((open) => !open);
  }, []);
  useCommandPaletteShortcut(toggleCommandPalette, shortcutsEnabled);
  const openQuickCapture = useCallback(() => {
    if (!accountAccess.current.ready) return;
    setPaletteOpen(false);
    setQuickCaptureOpen(true);
  }, []);
  useQuickCaptureShortcut(openQuickCapture, shortcutsEnabled);
  useEffect(() => {
    if (wallGate || !accountReady) {
      setPaletteOpen(false);
      setQuickCaptureOpen(false);
      setChatDrawerOpen(false);
    }
  }, [wallGate, accountReady]);
  useEffect(() => {
    if (!paletteOpen) return;
    let live = true;
    getProjects()
      .then((res) => {
        if (!live || !Array.isArray(res?.projects)) return;
        setPaletteProjects(
          res.projects.map((p) => ({ id: p.id, title: p.title, workspace: p.workspace })),
        );
      })
      .catch(() => {});
    if (sessionId) {
      listTurnCheckpoints({ sessionId, limit: 1 })
        .then((res) => {
          if (!live) return;
          setLatestTurnCheckpoint(res?.checkpoints?.[0] ?? null);
        })
        .catch(() => {
          if (live) setLatestTurnCheckpoint(null);
        });
    } else {
      setLatestTurnCheckpoint(null);
    }
    return () => { live = false; };
  }, [paletteOpen, sessionId]);
  // Wave E · Pillar E3: track turn checkpoints for the active ordinary session so Transcript
  // can surface lightweight Compare/Restore links and jump straight to the right-rail Review diff.
  const [sessionCheckpoints, setSessionCheckpoints] = useState<TurnCheckpoint[]>([]);
  const [reviewCheckpointId, setReviewCheckpointId] = useState<string | null>(null);
  const checkpointsFetchSeq = useRef(0);
  const refreshSessionCheckpoints = useCallback((sid: string) => {
    if (!sid || isAssistantSession(sid) || isProjectEmployeeSession(sid)) {
      setSessionCheckpoints([]);
      return;
    }
    const seq = ++checkpointsFetchSeq.current;
    listTurnCheckpoints({ sessionId: sid, limit: 20 })
      .then((res) => {
        if (seq !== checkpointsFetchSeq.current) return;
        setSessionCheckpoints(Array.isArray(res?.checkpoints) ? res.checkpoints : []);
      })
      .catch(() => {
        if (seq === checkpointsFetchSeq.current) setSessionCheckpoints([]);
      });
  }, []);
  const hasTranscriptItems = items.length > 0;
  useEffect(() => {
    setReviewCheckpointId(null);
    if (
      !backendReady ||
      !accountReady ||
      !sessionId ||
      rawSurface === "employee" ||
      isAssistantSession(sessionId) ||
      isProjectEmployeeSession(sessionId) ||
      !hasTranscriptItems
    ) {
      setSessionCheckpoints([]);
      return;
    }
    refreshSessionCheckpoints(sessionId);
  }, [backendReady, accountReady, sessionId, rawSurface, hasTranscriptItems, refreshSessionCheckpoints]);
  // History can return an empty transcript for a missing session. Wait for this
  // session's live snapshot before reading its limits.
  const limitsOwner = assistant.snapshot?.context || "";
  const limitsScopeRef = useRef({ sid: sessionId, owner: limitsOwner, access: accountAccess.current });
  if (limitsScopeRef.current.sid !== sessionId || limitsScopeRef.current.owner !== limitsOwner ||
      limitsScopeRef.current.access !== accountAccess.current) {
    limitsScopeRef.current = { sid: sessionId, owner: limitsOwner, access: accountAccess.current };
  }
  const limitsScope = limitsScopeRef.current;
  const [openedLimitsScope, setOpenedLimitsScope] = useState<typeof limitsScope | null>(null);
  const sessionLimitsCache = useRef<{
    scope: typeof limitsScope;
    max_cost_usd: number;
    session_cost_limit_usd: number;
  } | null>(null);
  const limitsFetchSeq = useRef(0);
  const applyCachedSessionLimits = useCallback((sid: string, next: SessionUsage): SessionUsage => {
    const cached = sessionLimitsCache.current;
    if (!cached || cached.scope.sid !== sid || cached.scope !== limitsScopeRef.current) return next;
    return applySessionLimits(next, cached);
  }, []);
  useEffect(() => {
    if (sessionLimitsCache.current && sessionLimitsCache.current.scope !== limitsScope) {
      sessionLimitsCache.current = null;
    }
    if (
      !backendReady ||
      !accountReady ||
      !sessionId ||
      openedLimitsScope !== limitsScope ||
      rawSurface === "employee" ||
      sessionId.startsWith("__") ||
      isAssistantSession(sessionId) ||
      isProjectEmployeeSession(sessionId)
    ) {
      return;
    }
    let cancelled = false;
    const seq = ++limitsFetchSeq.current;
    void getSessionLimits(sessionId)
      .then((res) => {
        if (cancelled || seq !== limitsFetchSeq.current || limitsScopeRef.current !== limitsScope || !res.ok) return;
        const limits = {
          max_cost_usd: res.max_cost_usd,
          session_cost_limit_usd: res.session_cost_limit_usd,
        };
        sessionLimitsCache.current = { scope: limitsScope, ...limits };
        setUsage((prev) => applySessionLimits(prev, limits));
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [backendReady, accountReady, openedLimitsScope, limitsScope, sessionId, rawSurface]);
  const checkpointsByTurn = useMemo(() => {
    const map: Record<number, { turn_checkpoint_id: string; file_count: number; restorable?: boolean }> = {};
    for (const cp of sessionCheckpoints) {
      if (typeof cp.turn_index === "number" && cp.turn_index > 0 && cp.file_count > 0) {
        if (!map[cp.turn_index]) {
          map[cp.turn_index] = {
            turn_checkpoint_id: cp.turn_checkpoint_id,
            file_count: cp.file_count,
            restorable: cp.restorable,
          };
        }
      }
    }
    return map;
  }, [sessionCheckpoints]);
  // WF-42 后半: the session's host-owned local preview. Work serves the page (the session's own
  // `session_preview_start` binds the one port its profile allows); this shell only reports it,
  // shows it and can stop it — no URL ever arrives from the model, and nothing here can widen
  // the port. Read while the session surface is up, so the door can exist before a click.
  const [previewSnapshot, setPreviewSnapshot] = useState<{
    account:string;context:string;sessionId:string;value:SessionPreview;
  } | null>(null);
  const [previewOpen, setPreviewOpen] = useState(false);
  // The user closing the panel (or stopping the server) is remembered: a preview that comes up
  // later must not take the browsing tab away from them.
  const previewDismissed = useRef(false);
  // A prefill is a one-shot request for one conversation, not a reusable global draft.
  const [composerPrefill, setComposerPrefill] = useState<{ sessionId: string; text: string; attachments?: Attachment[]; nonce: number }>();
  const composerPrefillNonce = useRef(0);
  const consumeComposerPrefill = useCallback((nonce: number) => {
    setComposerPrefill(current => current?.nonce === nonce ? undefined : current);
  }, []);
  // 立项＝一条会话的升格（定稿 §四／§9.2；批次 2）：入口在聊天框"＋"里，弹窗里选 只创建(默认)／创建并运行。
  const [promoteOpen, setPromoteOpen] = useState(false);
  const [promotePlan, setPromotePlan] = useState<ProjectPlanDraft | undefined>(undefined);
  const [promoteChoice, setPromoteChoice] = useState<PromotionChoice>(DEFAULT_PROMOTION_CHOICE);
  const [promoteBusy, setPromoteBusy] = useState(false);
  const [promoteError, setPromoteError] = useState("");
  // ⑪/⑫ 三步向导（项目 → 员工 → 运行方式）：入口＝项目区标题右侧的「＋」。
  // 建的动作**复用同一条** plan→confirm→apply（⇒ 与助手建的项目结构一致，差别只在来源一行）。
  const [wizardBusy, setWizardBusy] = useState(false);
  const [wizardError, setWizardError] = useState("");
  const [wizardDraftVersion, setWizardDraftVersion] = useState(0);
  const wizardReturnSurface = useRef<typeof rawSurface>("session");
  const wizardReturnConversation = useRef<{account:string;id:string;workspace:string;agent:string}|null>(null);
  const wizardEntry = useRef(0);
  const wizardSubmitting = useRef(false);
  const wizardReturnFocus = useRef(false);
  const wizardView = useRef({ surface: rawSurface, account: assistant.snapshot?.context || "" });
  wizardView.current = { surface: rawSurface, account: assistant.snapshot?.context || "" };
  const projectCreationSurface = ["project-welcome", "project-create", "project-assistant"].includes(rawSurface);
  const openProjectCreation = () => {
    if (!projectCreationSurface) {
      wizardReturnSurface.current = rawSurface;
      wizardReturnConversation.current = {account:assistant.snapshot?.context || "",id:sessionId,workspace:workspace || "",agent};
    }
    ++wizardEntry.current;
    setWizardError("");
    setSurface("project-welcome");
  };
  const closeProjectCreation = () => {
    wizardReturnFocus.current = true;
    setSurface(wizardReturnSurface.current);
    const origin=wizardReturnConversation.current;
    if(origin && origin.account===wizardView.current.account && origin.id && origin.id!==sessionId){
      if(!origin.workspace)setWorkspace(null);
      void selectSession(origin.id,origin.workspace,origin.agent,wizardReturnSurface.current==="employee",true);
    }
  };
  useLayoutEffect(() => {
    if (projectCreationSurface || !wizardReturnFocus.current) return;
    wizardReturnFocus.current = false;
    document.querySelector<HTMLButtonElement>('[data-testid="project-new"]')?.focus({ preventScroll: true });
  }, [rawSurface]);
  // ⑭ 第二张卡＝**全局看板**（负责人）：把**当前项目的既有 `ProjectDetail` 载荷**传进右栏
  // （**零后台改动**：只是前端传值，不新增字段/接口）。点看板一行 ⇒ 切到那件活（切左边）。
  const [railBoardDetail, setRailBoardDetail] = useState<ProjectDetailData | undefined>(undefined);
  const [employeeDetailFailed, setEmployeeDetailFailed] = useState(false);
  // Resolve the visible person before using any global conversation state. A
  // project/task doorway must never fall back to the previously open chat.
  const employeeDetail = railBoardDetail?.project.id === projectSelection?.id ? railBoardDetail : undefined;
  const selectedEmployeeTask = employeeDetail?.project.tasks.find(task => task.id === projectSelection?.taskId);
  const selectedEmployeeId = selectedEmployeeTask?.assignee || projectSelection?.memberId
    || employeeDetail?.members.find(member => member.role === "coordinator" || member.kind === "coordinator")?.id;
  const selectedEmployee = memberOf(employeeDetail, selectedEmployeeId);
  const managedEmployee = employeeDetail?.assistant_managed === true;
  const employeeWritable = !!selectedEmployee && !managedEmployee && selectedEmployee.conversation_writable !== false
    && !["paused", "archived"].includes(employeeDetail?.project.status || "")
    && !["paused", "ended", "archived"].includes(selectedEmployee?.status || "");
  const memberBinding=useMemberConversation(assistant.snapshot?.context||"",projectSelection?.id||"",selectedEmployeeId||"",accountReady&&rawSurface==="employee"&&!!selectedEmployee,employeeWritable);
  const employeeSessionId = selectedEmployee ? memberBinding.conversation?.session_id || String(selectedEmployee.conversation_session_id || "") : "";
  const [employeeHistory, setEmployeeHistory] = useState<{ sessionId: string; status: "loading" | "ready" | "failed" } | null>(null);
  const employeeHistoryEpoch = useRef(0);
  const employeeHistoryReady = !!employeeSessionId && employeeSessionId === sessionId
    && employeeHistory?.sessionId === employeeSessionId && employeeHistory.status === "ready";
  const employeeSessionReady=employeeHistoryReady && employeeWritable && memberBinding.status==="ready";
  // WebSocket callbacks live longer than a render. Check the current binding,
  // not the loading state captured when that socket was connected.
  const employeeAccess = useRef({ active: false, ready: false, sessionId: "", memberId: "" });
  employeeAccess.current = { active: rawSurface === "employee", ready: employeeSessionReady, sessionId: employeeSessionId, memberId: selectedEmployee?.id || "" };
  const activeOpeningHistory = rawSurface !== "employee" && openingHistory?.ticket.account === (assistant.snapshot?.context || "")
    && openingHistory.ticket.sessionId === sessionId ? openingHistory : null;
  const railSessionReady = rawSurface === "employee" ? employeeSessionReady : !activeOpeningHistory;
  const railSessionId = rawSurface === "employee" ? (employeeSessionReady ? employeeSessionId : "") : sessionId;
  const railContextKey = rawSurface === "employee"
    ? `employee:${projectSelection?.id || ""}:${selectedEmployeeId || ""}:${employeeSessionId}`
    : `session:${sessionId}`;
  focusTabContext.current = railContextKey;
  const railContext = useRef(railContextKey);
  railContext.current = railContextKey;
  const previewAccount=assistant.snapshot?.context || "";
  const previewOwnerKey=JSON.stringify([previewAccount,railContextKey,railSessionId]);
  // Preview data keeps its own account/context/session ownership while the same
  // conversation reloads; a closed account gate still invalidates every request.
  const previewEligible=accountReady&&!sessionRestoring&&surface==="session"&&(rawSurface!=="employee"||employeeSessionReady)&&!!railSessionId;
  const previewEligibleRef=useRef(previewEligible);previewEligibleRef.current=previewEligible;
  const previewWork=useRef({owner:previewOwnerKey,sequence:0,stopping:false});
  // Invalidate on render, before passive cleanup: no old URL or callback may adopt a new owner.
  if(previewWork.current.owner!==previewOwnerKey)previewWork.current={owner:previewOwnerKey,sequence:0,stopping:false};
  const preview=previewEligible&&previewSnapshot?.account===previewAccount&&previewSnapshot.context===railContextKey&&previewSnapshot.sessionId===railSessionId
    ?previewSnapshot.value:null;
  const employeeArtifacts = useMemo(() => rawSurface === "employee"
    ? projectArtifactsOf(employeeDetail, subjectOfProjectDetail(employeeDetail, selectedEmployeeId) === "coordinator" ? undefined : selectedEmployeeId)
    : undefined, [rawSurface, employeeDetail, selectedEmployeeId]);
  const employeeRecordOwner = useRef({account:"",projectId:"",memberId:"",active:false});
  employeeRecordOwner.current = {account:assistant.snapshot?.context || "",projectId:projectSelection?.id || "",
    memberId:selectedEmployeeId || "",active:rawSurface === "employee"};
  const openEmployeeRecordArtifact = (target:RecordTarget,path:string) => {
    const owner=employeeRecordOwner.current;
    const parts=target.sessionId.split("#");
    if (!owner.active || owner.account !== (assistant.snapshot?.context || "") || owner.projectId !== target.projectId ||
        owner.memberId !== target.memberId || parts.length !== 4 || parts[0] !== target.projectId ||
        parts[1] !== target.memberId || parts[2] !== target.taskId || !parts[3] ||
        !employeeDetail?.project.tasks.some(task=>task.id===target.taskId&&task.runs?.some(run=>run.session_id===target.sessionId))) return;
    setSourceArtifact({sessionId:target.sessionId,path,key:Date.now(),context:railContextKey});
    setRailOpen(true);
  };
  // Shared viewers have the same visible owner as the conversation. Clear even
  // an in-flight local preview when navigating to a person without a session.
  useEffect(() => {
    setSourceArtifact(undefined);setPreviewSnapshot(null); setPreviewOpen(false); previewDismissed.current = false;
    onArtifactPreview(false);
  }, [railContextKey,previewAccount]);
  useEffect(() => {
    if (!previewEligible) return;
    let live = true;
    const work=previewWork.current;
    const read = () => {
      if(!live||work!==previewWork.current||!previewEligibleRef.current||work.stopping)return;
      const sequence=++work.sequence;
      const current=()=>live&&work===previewWork.current&&previewEligibleRef.current&&sequence===work.sequence&&!work.stopping;
      getSessionPreview(railSessionId).then(next => {
        if (!current()) return;
        setPreviewSnapshot({account:previewAccount,context:railContextKey,sessionId:railSessionId,value:next});
        if (next.running && next.url && !previewDismissed.current) {
          previewDismissed.current = true;
          focusRailTab("preview");
        }
      }).catch(() => { if (current()) setPreviewSnapshot(null); });
    };
    read();
    const timer = window.setInterval(read, 4000);
    return () => { live = false; window.clearInterval(timer); };
  }, [previewEligible,previewOwnerKey,focusRailTab]);
  const stopPreview = () => {
    const work=previewWork.current;
    if(!preview||!previewEligible||work.owner!==previewOwnerKey||work.stopping)return;
    previewDismissed.current=true;work.stopping=true;++work.sequence;
    void stopSessionPreview(railSessionId).then(result=>{
      if(work!==previewWork.current)return;
      ++work.sequence; // Invalidate every read begun before the stop receipt as well.
      if(result.ok)setPreviewSnapshot(null);
      else if(previewEligibleRef.current)showPromptResponseError(t("rail.browserCloseFailed"),sessionId);
    }).catch(()=>{
      if(work===previewWork.current&&previewEligibleRef.current)showPromptResponseError(t("rail.browserCloseFailed"),sessionId);
    }).finally(()=>{if(work===previewWork.current)work.stopping=false;});
  };

  const managedMessageScope = rawSurface === "employee" && managedEmployee && selectedEmployee
    ? `${employeeDetail.project.id}#${selectedEmployee.id}#messages` : "";
  const canMessageManagedMember = accountReady && employeeDetail?.project.status === "active" &&
    selectedEmployee?.status === "active" && !selectedEmployee.archived;
  const projectPanelSurface=useRef(rawSurface);
  useEffect(() => {
    const leavingMember=projectPanelSurface.current==="employee"&&rawSurface!=="employee";
    projectPanelSurface.current=rawSurface;
    if (rawSurface==="employee") setProjectPage(current=>current?.id===projectSelection?.id ? current : null);
    else if (rawSurface!=="session"||leavingMember) setProjectPage(null);
  },[rawSurface,projectSelection?.id]);
  useEffect(()=>{if(!railHidden&&rawSurface==="employee")setProjectPage(null);},[railHidden,rawSurface]);
  const projectDetailEpoch=useRef(0);
  const projectDetailOwner=JSON.stringify([assistant.snapshot?.context||"",projectSelection?.id||""]);
  const projectDetailOwnerRef=useRef(projectDetailOwner);
  projectDetailOwnerRef.current=projectDetailOwner;
  useEffect(() => {
    const id = projectSelection?.id;
    if (!accountReady || !id) { ++projectDetailEpoch.current;setRailBoardDetail(undefined); return; }
    let live = true;
    setRailBoardDetail(undefined); setEmployeeDetailFailed(false);
    // **一处推导**：这一屏（成员面／面板／看板）要读的现状**只有这一份** `railBoardDetail`，
    // 来源只有这一个 `getProjectDetail`。
    const load = () => {
      const request=++projectDetailEpoch.current;
      getProjectDetail(id).then((d) => { if (live&&request===projectDetailEpoch.current) { setRailBoardDetail(d); setEmployeeDetailFailed(false); } })
        .catch(() => { if (live&&request===projectDetailEpoch.current) { setRailBoardDetail(undefined); setEmployeeDetailFailed(true); } });
    };
    load();
    // **第 20 回合（2026-09-27，V run87 的 C 那条）**：原来这里**只在选中项目那一刻取一次**
    // ⇒ 服务端开动之后这一屏还拿着"建项那一刻的快照"（面板写「待开始」、成员面还出身份卡）。
    // 项目一侧的任何写入，后端都会广播 `data_changed{scope:"projects"}`（＝既有的 `PROJECTS_CHANGED`，
    // 左栏与"团队"区早就跟着它重读）⇒ **这一屏也跟同一处信号重读**（不加轮询、不加字段）。
    window.addEventListener(PROJECTS_CHANGED, load);
    return () => { live = false; ++projectDetailEpoch.current;window.removeEventListener(PROJECTS_CHANGED, load); };
  }, [accountReady, projectSelection?.id, surface, assistant.snapshot?.context]);
  /** **既有刷新路径**（项目详情重读，用同一个 `getProjectDetail`）：D-17 的三个动作成功后走它。 */
  const refreshRailBoard = async () => {
    const id = projectSelection?.id;
    if (!accountAccess.current.ready || !id || projectDetailOwnerRef.current!==projectDetailOwner) return;
    setEmployeeDetailFailed(false);
    const request=++projectDetailEpoch.current;
    const fresh = await getProjectDetail(id).catch(() => undefined);
    if(request!==projectDetailEpoch.current||projectDetailOwnerRef.current!==projectDetailOwner)return;
    if (fresh) setRailBoardDetail(fresh);
    else setEmployeeDetailFailed(true);
  };

  // Persona metadata drives workspace behavior by FAMILY, not by hardcoded id (so a DevOps/SecOps
  // code-family persona gates a folder like Code, and a knowledge persona starts orphan like Cowork).
  const [personas, setPersonas] = useState<Persona[] | null>(null);
  const [personasFailed, setPersonasFailed] = useState(false);
  useEffect(() => {
    if (!accountReady) return;
    let current = true, epoch = 0;
    const load = () => {
      const request = ++epoch;
      getPersonas().then(rows => { if(current && request===epoch) {setPersonas(rows);setPersonasFailed(false);} })
        .catch(() => {if(current && request===epoch)setPersonasFailed(true);});
    };
    load(); window.addEventListener(PERSONAS_CHANGED, load);
    return () => { current = false; window.removeEventListener(PERSONAS_CHANGED, load); };
  }, [accountReady]);
  const personaOf = (a: string) => personas?.find((p) => p.id === a);

  // Pending Inbox items for the ACTIVE session — surfaced inline above the composer so an
  // unattended session's blocking question/approval can be answered in context (resolving the
  // same item the Inbox shows; first responder wins).
  const [sessionInbox, setSessionInbox] = useState<InboxItem[]>([]);
  const [inboxLoading,setInboxLoading]=useState(true);
  const [promptError, setPromptError] = useState<string | null>(null);
  const [submittingPrompt, setSubmittingPrompt] = useState<PromptIdentity>();
  const promptReply = useRef<{ prompt: PromptIdentity; timer: number }>();
  const clearPromptReply = useCallback((prompt?: PromptIdentity) => {
    const pending = promptReply.current;
    if (!pending || (prompt && !samePrompt(prompt, pending.prompt))) return;
    window.clearTimeout(pending.timer);
    promptReply.current = undefined;
    setSubmittingPrompt(undefined);
  }, []);
  useEffect(() => { clearPromptReply(); }, [sessionId, clearPromptReply]);
  useEffect(() => () => window.clearTimeout(promptReply.current?.timer), []);
  const rejectedPrompt = useRef<PromptIdentity | undefined>(undefined);
  const acceptedPrompts = useRef({ sessionId, ids: new Set<string>() });
  if (acceptedPrompts.current.sessionId !== sessionId)
    acceptedPrompts.current = { sessionId, ids: new Set<string>() };
  const promptErrorRef = useRef<HTMLDivElement>(null);
  const currentSessionId = useRef(sessionId);
  currentSessionId.current = sessionId;
  const [promptFailure,setPromptFailure]=useState({sequence:0,sessionId:""});
  const revealedPromptFailure=useRef(0);
  const showPromptResponseError=useCallback((message:string,sourceSessionId:string)=>{
    if(currentSessionId.current!==sourceSessionId)return;
    setPromptError(message);
    setPromptFailure(previous=>({sequence:previous.sequence+1,sessionId:sourceSessionId}));
  },[]);
  const inboxLoad = useRef(0);
  const sessionEntryReadyRef = useRef(false);
  const refreshPending = useCallback(async (userInitiated=false) => {
    if (!sessionEntryReadyRef.current || currentSessionId.current !== sessionId) return;
    const request = ++inboxLoad.current;
    setInboxLoading(true);
    try {
      const includeProjects = isAssistantSession(sessionId);
      const pending = await getInbox(sessionId, "pending", includeProjects);
      if (!sessionEntryReadyRef.current || currentSessionId.current !== sessionId || request !== inboxLoad.current) return;
      const own = pending.filter((item) => (item.session_id === sessionId || (includeProjects &&
        item.session_navigation === "project" && item.assistant_project?.source_session === sessionId)) && item.state === "pending" &&
        (item.kind === "notification" || !acceptedPrompts.current.ids.has(promptKey({
          prompt_id: item.id, prompt_kind: item.kind, session_id: item.session_id,
        }))));
      setSessionInbox(own);
      setPromptError(null);
      // REST is the recovery authority; never infer a replacement ID from transcript order.
      const ids = new Set(own.map((item) => item.id));
      setItems((items) => items.filter((item) => !isPromptItem(item) || isResolvedPrompt(item) ||
        (item.prompt?.session_id === sessionId && ids.has(item.prompt.prompt_id))));
    } catch (error) {
      if (sessionEntryReadyRef.current && currentSessionId.current === sessionId && request === inboxLoad.current) {
        // R3 语言一致：把错误对象交给人的那句话原样显示，不要带 `String(Error)` 的 `Error: ` 前缀。
        const message=error instanceof Error ? error.message : String(error);
        if(userInitiated)showPromptResponseError(message,sessionId);
        else setPromptError(message);
      }
    } finally {if (currentSessionId.current === sessionId && request === inboxLoad.current) setInboxLoading(false);}
  }, [sessionId,showPromptResponseError]);
  useEffect(() => {
    setSessionInbox([]);
    setInboxLoading(true);
    setPromptError(null);
  }, [sessionId]);
  useLayoutEffect(()=>{
    if(revealedPromptFailure.current===promptFailure.sequence)return;
    // Consume once even when this object became hidden; returning must not
    // replay an old failure or steal the user's input focus.
    revealedPromptFailure.current=promptFailure.sequence;
    if(promptFailure.sessionId!==currentSessionId.current||!sessionEntryReadyRef.current||
        (employeeAccess.current.active&&(!employeeAccess.current.ready||employeeAccess.current.sessionId!==promptFailure.sessionId)))return;
    revealResponseError(promptErrorRef.current);
  },[promptFailure]);
  // Whether the active session is Unattended — when true, the agent's prompts route to the Inbox,
  // so we suppress the inline live cards (the Inbox / answer-in-context path shows them instead).
  // A ref too, because the WS event handler closes over stale state.
  const [unattended, setUnattendedState] = useState(false);
  const unattendedRef = useRef(false);
  const unattendedContext = useRef({sessionId, revision: 0});
  if (unattendedContext.current.sessionId !== sessionId) {
    unattendedContext.current = {sessionId, revision: unattendedContext.current.revision + 1};
    unattendedRef.current = false;
  }
  useEffect(() => setUnattendedState(false), [sessionId]);
  const markUnattended = useCallback((on: boolean) => {
    unattendedRef.current = on;
    setUnattendedState(on);
  }, []);
  // The Mode menu's "Send approvals to Inbox" toggle (§22 — the old InboxControl, folded in).
  const toggleUnattended = async (on: boolean) => {
    if (rawSurface === "employee" && (!employeeSessionReady || sessionId !== employeeSessionId)) return;
    const revision = ++unattendedContext.current.revision;
    await setUnattended(sessionId, on);
    if (currentSessionId.current !== sessionId || unattendedContext.current.revision !== revision ||
        (employeeAccess.current.active && (!employeeAccess.current.ready || employeeAccess.current.sessionId !== sessionId))) return;
    markUnattended(on);
    // First Unattended enable = Inbox machinery engaged → the account row's chip unlocks (§26).
    if (on) announceInboxUnlock();
  };
  const resolveSessionInbox = async (item: InboxItem, resolution: string) => {
    try {
      const ownProject = isAssistantSession(sessionId) && item.session_navigation === "project" &&
        item.assistant_project?.source_session === sessionId;
      if (currentSessionId.current !== sessionId || (item.session_id !== sessionId && !ownProject) || !item.id)
        throw new Error("This conversation changed. Refresh pending requests.");
      await resolveInboxItem(item.id, resolution);
      if (currentSessionId.current !== sessionId) return false;
      if (item.kind !== "notification") {
        const identity: PromptIdentity = { prompt_id: item.id, prompt_kind: item.kind, session_id: item.session_id };
        setItems((items) => items.map((entry) => resolvePrompt(entry, identity, resolution)));
      }
      await refreshPending(true);
      refreshSessions();
      return currentSessionId.current === sessionId;
    } catch (error) {
      if (currentSessionId.current === sessionId) showPromptResponseError(error instanceof Error ? error.message : String(error),sessionId);
      return false;
    }
  };
  // Shows a working-area chip / project grouping. Persona's needs_workspace; fallback before load.
  const needsWorkspace = (a: string) => personaOf(a)?.needs_workspace ?? needsWorkspaceFallback(a);
  // MUST pick a folder before starting — project-scoped personas (git-bound Code, project-bound
  // Ops). Scratch/deliverable personas start orphan: the server auto-provisions a per-conversation
  // scratch dir and reports it in the `ready` event.
  const gatesWorkspace = (a: string) => {
    const p = personaOf(a);
    return p ? isProjectScoped(p) : gatesWorkspaceFallback(a);
  };

  // The desktop tray's "Settings" item dispatches this on the window.
  useEffect(() => {
    const open = () => openSettings("appearance");
    window.addEventListener("coworker:open-settings", open);
    return () => window.removeEventListener("coworker:open-settings", open);
  }, []);

  // Cold/hot `.kdna` file open (Finder double-click, "Open With", CLI argv,
  // single-instance argv forwarding) and window-level `.kdna` drag-and-drop:
  // open directly in Work's built-in KDNA Reader as new tabs without activating
  // or mutating the library silently.
  const [kdnaExternalOpen, setKdnaExternalOpen] = useState<{
    key: number;
    files: ExternalReaderOpenInput[];
  }>({ key: 0, files: [] });
  const seenOpenSelectionsRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    const enqueueExternal = (incoming: ExternalReaderOpenInput[]) => {
      if (!incoming.length) return;
      setKdnaExternalOpen((prev) => ({
        key: prev.key + 1,
        files: [...prev.files, ...incoming],
      }));
      setSurface("kdna");
    };

    const acceptClaimed = (claimed: ClaimedKdnaFile[]) => {
      const fresh: ExternalReaderOpenInput[] = [];
      for (const item of claimed) {
        if (!item.selectionId || seenOpenSelectionsRef.current.has(item.selectionId)) continue;
        seenOpenSelectionsRef.current.add(item.selectionId);
        fresh.push({
          kind: "selection",
          selectionId: item.selectionId,
          fileName: item.fileName,
          sizeBytes: item.sizeBytes,
          sha256: item.sha256,
        });
      }
      enqueueExternal(fresh);
    };

    // 1. Drain cold-start pending files queued before React mounted.
    void takePendingOpenKdna().then(acceptClaimed).catch(() => {});

    // 2. Listen to sanitized hot-open events (`kdna:pending-open`).
    const stopPending = listenPendingOpenKdna(acceptClaimed);

    // 3. Window-level `.kdna` drag-and-drop: ignore while login wall is active
    //    or when landing on `.composer` so Composer attachment drops stay intact.
    const onWindowDrop = (event: DragEvent) => {
      const access = accountAccess.current;
      if (!access.ready) return;
      const target = event.target as HTMLElement | null;
      if (target?.closest?.(".composer")) return;
      const dt = event.dataTransfer;
      if (!dt?.files?.length) return;
      const files = Array.from(dt.files);
      if (!files.every((file) => isKdnaFileName(file.name))) return;
      event.preventDefault();
      void readDroppedKdnaFiles(files).then((loaded) => {
        if (!loaded.length || accountAccess.current !== access) return;
        enqueueExternal(
          loaded.map((item) => ({
            kind: "bytes" as const,
            fileName: item.name,
            bytes: item.bytes,
          })),
        );
      }).catch(() => {});
    };

    window.addEventListener("drop", onWindowDrop);
    return () => {
      stopPending();
      window.removeEventListener("drop", onWindowDrop);
    };
  }, []);

  // "Run setup again" (from Settings) re-opens the wizard.
  useEffect(() => {
    const open = () => {
      setOnboarding(true);
    };
    window.addEventListener("coworker:open-onboarding", open);
    return () => window.removeEventListener("coworker:open-onboarding", open);
  }, []);

  const sessionRef = useRef<Session | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  // A prompt to auto-send once the next session connects (used by "Run now").
  const pendingPromptRef = useRef<{ sessionId: string; text: string } | null>(null);
  // WF-33: the message a person asked to send *after* abandoning a pending request. It is held
  // until the turn really ends (`interrupted`), because the server refuses a message spliced into
  // a turn still parked on a prompt — holding it is what makes one click enough.
  const abandonThenSend = useRef<AbandonOutbox | null>(null);
  // WF-33 follow-up (V's run `4e69aa8a`): the confirmation must be the PRODUCT's card. A native
  // `window.confirm` blocks the entire window, cannot carry the product's own words, and made the
  // automatic re-verification impossible (V's harness saw the dialog and could not answer it).
  const [abandonPending, setAbandonPending] =
    useState<AbandonOutbox | null>(null);
  const MESSAGE_ACK_TIMEOUT_MS = 8000;
  const pendingUserEchoRef = useRef<{ sessionId: string; item: Extract<Item, { kind: "user" }> } | null>(null);
  const pendingSubmission = useRef<{
    sessionId: string;
    submission: UserSubmission;
    item: Extract<Item, { kind: "user" }>;
    settle: (accepted: boolean) => void;
    timer?: ReturnType<typeof setTimeout>;
  } | null>(null);
  const markSubmissionUnconfirmed = (id: string) => {
    setItems((previous) =>
      previous.map((item) =>
        item.kind === "user" && item.clientMessageId === id && item.delivery !== undefined
          ? { ...item, delivery: "unconfirmed" }
          : item,
      ),
    );
  };
  const failPendingSubmission = (pending: NonNullable<typeof pendingSubmission.current>) => {
    if (pending.timer) {
      clearTimeout(pending.timer);
      pending.timer = undefined;
    }
    markSubmissionUnconfirmed(pending.submission.id);
    pending.settle(false);
  };
  useEffect(
    () => () => {
      if (pendingSubmission.current?.timer) {
        clearTimeout(pendingSubmission.current.timer);
        pendingSubmission.current.timer = undefined;
      }
    },
    [],
  );
  // J1 (930 line 05): does THIS session's backend implement the 2026-09-25 durable message-receipt
  // contract? The `ready` frame is the capability probe — a backend that never publishes
  // `accepted_client_message_ids` also never broadcasts `user_message_accepted`, so a receipt that
  // waits for it would leave every message reading 尚未确认收到 while its turn visibly runs (the
  // desktop app attaching to a standalone server from an earlier build, or a worktree frontend in
  // front of the main checkout's server). Receipt-capable sessions keep the strict durable
  // acknowledgement; only an explicit legacy probe turns on the turn-echo fallback below.
  const receiptSupport=useRef<{sessionId:string;supported:boolean}|null>(null);
  const [acceptedSubmission,setAcceptedSubmission]=useState<{sessionId:string;submission:UserSubmission}|null>(null);
  // The in-flight manual run to finalize after its first turn ({taskId, runId, sessionId}).
  const activeRunRef = useRef<{ taskId: string; runId: string; sessionId: string } | null>(null);
  // The `__task__<id>` thread 派活's 继续 just opened (D36), if any. Task threads are
  // pinned to the code persona server-side (`TaskRunner._run_once` → `get_engine(…,
  // agent="code")`), so opening one turns `agent` into "code" even though the code surface
  // is opt-in and OFF in the factory default. The surface-fallback effect below (which
  // keeps a hidden persona from being displayed) would then bounce the user back to Cowork
  // shortly after the click — the P0 where 继续 appeared not to open the thread at all.
  // A task thread is not a persona "leak": it is a real session the user explicitly opened,
  // so that effect skips it while this marker names it. One-shot: it is set only by
  // `openTaskSession` and re-read against the CURRENT session id, so it can never widen
  // into a general "hidden Code is reachable" hole.
  const taskThreadRef = useRef<string | null>(null);
  // A server-confirmed Git choice enables Code for this new conversation only.
  const repositorySessionRef = useRef<string | null>(null);

  // Fetch ALL sessions + known projects so the sidebar can group them. A reconnect
  // read may outlive another refresh or an account change; only its current owner may apply it.
  const sessionRefresh=useRef({generation:0,owner:assistant.snapshot?.context||""});
  const sessionRefreshOwner=assistant.snapshot?.context||"";
  const turnTiming = useTurnTiming({ account: sessionRefreshOwner, sessionId, agent });
  const turnStartedAt = turnTiming.startedAt;
  const lastTurnMs = turnTiming.completedFor(items);
  if(sessionRefresh.current.owner!==sessionRefreshOwner)
    sessionRefresh.current={generation:sessionRefresh.current.generation+1,owner:sessionRefreshOwner};
  useEffect(()=>{
    const invalidate=()=>{++sessionRefresh.current.generation;turnTiming.disconnect();};
    window.addEventListener(ASSISTANT_CONTEXT_CHANGED,invalidate);window.addEventListener(WALL_CHANGED,invalidate);
    return()=>{invalidate();window.removeEventListener(ASSISTANT_CONTEXT_CHANGED,invalidate);window.removeEventListener(WALL_CHANGED,invalidate);};
  },[turnTiming.disconnect]);
  const refreshSessions = useCallback(() => {
    if (!accountAccess.current.ready) return;
    const access = accountAccess.current;
    const ticket={generation:++sessionRefresh.current.generation,owner:sessionRefresh.current.owner};
    const current=()=>accountAccess.current===access&&sessionRefresh.current.generation===ticket.generation&&sessionRefresh.current.owner===ticket.owner;
    getSessions().then(rows=>{if(current()){setSessions(rows);setSessionListOwner(ticket.owner);}}).catch(()=>{if(current()){setSessions([]);setSessionListOwner(null);}});
    getRecentWorkspaces().then(rows=>{if(current())setProjects(rows);}).catch(()=>{if(current())setProjects([]);});
  }, []);

  // Sidebar operations own their target and request; late results cannot move a new conversation.
  const [sessionOperationError, setSessionOperationError] = useState<{ sessionId: string; title: string; text: string } | null>(null);
  const sessionOperationRequest = useRef(0);
  const sessionOperationContext = useRef(0);
  useEffect(() => { ++sessionOperationRequest.current; setSessionOperationError(null); }, [sessionId, sessionRefreshOwner]);
  useEffect(() => {
    const invalidate = () => { ++sessionOperationRequest.current; ++sessionOperationContext.current; setSessionOperationError(null); };
    window.addEventListener(ASSISTANT_CONTEXT_CHANGED, invalidate); window.addEventListener(WALL_CHANGED, invalidate);
    return () => { ++sessionOperationRequest.current; ++sessionOperationContext.current;
      window.removeEventListener(ASSISTANT_CONTEXT_CHANGED, invalidate); window.removeEventListener(WALL_CHANGED, invalidate); };
  }, []);

  // initial: adopt the server's seed workspace if any, else force the gate.
  // Retry health for a while: the desktop shell starts its sidecar in parallel, so the
  // server may not answer for a second or two. Only fall back to the gate once it's truly up.
  const assistantPhoneRequests = useAssistantPhoneRequests(!accountReady || assistant.snapshot?.authenticated === false ? "" : assistant.snapshot?.identity?.id);
  const assistantModelSetup = useAssistantModelSetup(!accountReady || assistant.snapshot?.authenticated === false ? "" : assistant.snapshot?.identity?.id, surface === "session" && isAssistantSession(sessionId) ? "super-assistant" : surface);
  const [assistantPhoneReturn,setAssistantPhoneReturn]=useState(0);
  const [assistantSettingsActive,setAssistantSettingsActive]=useState(false);
  const [assistantSettingsTarget,setAssistantSettingsTarget]=useState<HTMLDivElement|null>(null);
  const showAssistantPhone = () => {
    if (!assistantModelSetup.isCurrent()) return;
    setAssistantTaskId(null);setAssistantPhoneReturn(value=>value+1);void openAssistant();
  };
  const openAssistantModelSettings = (taskId?: string) => {
    if (!assistantModelSetup.beginSettings(taskId ? {taskId} : {})) return;
    setSettingsTab("models"); setSurface("settings");
  };
  const returnFromAssistantSettings = () => {
    const target = assistantModelSetup.takeReturn();
    if (!target) return;
    if (target.taskId) { setAssistantTaskId(target.taskId); setSurface("super-assistant"); } else showAssistantPhone();
  };
  const prepareAssistantTask = (task: DispatchedTask, replace = false) => {
    if (!assistantModelSetup.isCurrent() || !isModelUnavailableAssistantTask(task)) return "unavailable" as const;
    const result = assistantPhoneRequests.prepareDraft(task.text, replace);
    if (result === "ready") showAssistantPhone();
    return result;
  };
  const assistantConversation = isAssistantSession(sessionId);
  const ordinaryTaskConversation = !assistantConversation &&
    !sessionId.startsWith("__") && !isProjectEmployeeSession(sessionId);
  const ordinaryWorkConversation = agent === "cowork" && ordinaryTaskConversation;
  const ordinaryWorkSession = rawSurface === "session" && ordinaryWorkConversation ? sessionId : undefined;
  const replyArtifactSession = rawSurface === "session" && ordinaryTaskConversation &&
    (agent === "cowork" || agent === "code") ? sessionId : undefined;
  // One draft slot per session — for ordinary tasks too. The composer is not remounted between
  // ordinary tasks (`key` used to be the constant "ordinary-composer"), so switching away and
  // back cleared the draft. The full live slots retain attachments and other transient fields.
  const composerDrafts=useRef<{owner:string;scope:string;buckets:Map<string,Map<string,WorkTextDraft>>}>({owner:"",scope:"",buckets:new Map()});
  const clearDraftJudgment = useCallback((targetSid?: string) => {
    const sid = targetSid || currentSessionId.current;
    if (!sid) return;
    for (const rows of composerDrafts.current.buckets.values()) {
      const entry = rows.get(sid);
      if (entry?.current?.judgment) {
        entry.current = { ...entry.current, judgment: undefined };
      }
    }
  }, []);
  const wipeDraftProtectedAuth = useCallback((targetSid?: string) => {
    const sid = targetSid || currentSessionId.current;
    if (!sid) return;
    for (const rows of composerDrafts.current.buckets.values()) {
      const entry = rows.get(sid);
      if (entry?.current?.judgment?.protectedAuthorization || entry?.current?.judgment?.protectedAuthorizations) {
        const {
          protectedAuthorization: _wiped,
          protectedAuthorizations: _wipedMany,
          ...rest
        } = entry.current.judgment;
        entry.current = { ...entry.current, judgment: rest };
      }
    }
  }, []);
  const draftOwner=assistant.snapshot?.context || "";
  // A sidecar may reissue its context on reconnect. Draft ownership uses the verified
  // wall subject where available, while requests still use the current context.
  const draftStorageOwner = wallIdentity.current ? `wall:${wallIdentity.current}` : draftOwner;
  // An unsent, model-less session follows the configured default until its first send.
  // A model confirmed for an existing session or chosen in the picker takes precedence.
  const composerModel = model || (emptyModelDraft?.sessionId === ordinaryWorkSession &&
    emptyModelDraft?.owner === draftOwner ? configuredDefaultModel : "");
  const [workJudgmentSession, setWorkJudgmentSession] = useState<{
    owner: string; sessionId: string; started: boolean; receipt?: TaskJudgmentDetail;
  }>();
  const workJudgment = workJudgmentSession?.sessionId === sessionId && workJudgmentSession.owner === draftOwner
    ? workJudgmentSession : undefined;
  const [workReadRequest, setWorkReadRequest] = useState<{ sessionId: string; owner: string; key: number }>();
  const openWorkJudgment = () => {
    setHudOpen(false);
    setJudgmentPanelSession(sessionId);
    setWorkReadRequest(request => ({ sessionId, owner: draftOwner, key: (request?.key ?? 0) + 1 }));
  };
  const projectAssistantSurface = rawSurface === "project-assistant";
  const projectAssistantLoginDraft=useRef<ComposerDraft|null>(null);
  const projectAssistantDraft = useRef<{owner:string;draft:{current:ComposerDraft}}>({owner:draftStorageOwner,draft:{current:{text:"",attachments:[]}}});
  if(projectAssistantDraft.current.owner!==draftStorageOwner)projectAssistantDraft.current={owner:draftStorageOwner,draft:{current:{text:"",attachments:[]}}};
  // Only clicking this anonymous doorway's sign-in action authorizes a one-time handoff.
  if(projectAssistantLoginDraft.current && assistant.snapshot?.authenticated && draftOwner){
    projectAssistantDraft.current.draft.current=projectAssistantLoginDraft.current;
    projectAssistantLoginDraft.current=null;
  }
  const [projectAssistantTarget,setProjectAssistantTarget]=useState<{account:string;sid:string}|null>(null);
  const [projectAssistantError,setProjectAssistantError]=useState(false);
  const [projectAssistantRetry,setProjectAssistantRetry]=useState(0);
  const [projectSignInBusy,setProjectSignInBusy]=useState(false);
  const [projectSignInError,setProjectSignInError]=useState(false);
  const projectAssistantRequest=useRef<{id:string;account:string;sid:string;entry:number;draft:{current:ComposerDraft};text:string;attachments:Attachment[]}|null>(null);
  const projectAssistantReady=projectAssistantSurface && projectAssistantTarget?.account===draftOwner && projectAssistantTarget.sid===sessionId && assistantConversation;

  const employeeDraftKey=JSON.stringify([draftStorageOwner,projectSelection?.id||"",selectedEmployeeId||""]);
  const employeeDrafts=useRef(new Map<string,WorkTextDraft>());
  // UI reading state only: project data and attempt provenance remain in the real detail.
  const employeeRecordReadings=useRef({account:draftOwner,owners:new Map<string,Map<string,EmployeeRecordReading>>()});
  if(employeeRecordReadings.current.account!==draftOwner)employeeRecordReadings.current={account:draftOwner,owners:new Map()};
  if(rawSurface==="employee"&&!employeeRecordReadings.current.owners.has(employeeDraftKey))employeeRecordReadings.current.owners.set(employeeDraftKey,new Map());
  const employeeReadingRows=employeeRecordReadings.current.owners.get(employeeDraftKey);
  useEffect(()=>{
    setEmployeeRecordSelection(selection=>selection&&(selection.account!==draftOwner||rawSurface!=="employee"
      ||selection.projectId!==projectSelection?.id||selection.memberId!==selectedEmployeeId)?undefined:selection);
  },[draftOwner,rawSurface,projectSelection?.id,selectedEmployeeId]);

  if(rawSurface==="employee"&&!employeeDrafts.current.has(employeeDraftKey))employeeDrafts.current.set(employeeDraftKey,new WorkTextDraft());
  const dictationOwner=rawSurface==="employee" ? (employeeSessionId?conversationVoiceOwner(draftOwner,employeeSessionId):"") : conversationVoiceOwner(draftOwner,sessionId);
  // Only voice-origin drafts need to outlive a workspace switch while native transcription runs.
  const voiceDrafts=useRef(new Map<string,{draft:{current:ComposerDraft};workspace:string;agent:string;project:typeof projectSelection}>());
  const draftScope=draftScopeFor(draftStorageOwner, workspace);
  if(composerDrafts.current.owner!==draftStorageOwner){
    composerDrafts.current={owner:draftStorageOwner,scope:"",buckets:new Map()};
  }
  const draftCache=composerDrafts.current;
  let draftRows=draftCache.buckets.get(draftScope);
  if(!draftRows){draftRows=new Map();draftCache.buckets.set(draftScope,draftRows);}
  if(draftCache.scope!==draftScope){
    // First ready may bind this same orphan conversation to its scratch folder.
    // Move its original ref only; a previously retained destination always wins.
    if(workspace&&draftCache.scope===draftScopeFor(draftStorageOwner,null)){
      const orphanRows=draftCache.buckets.get(draftCache.scope);
      const adopted=orphanRows?.get(sessionId);
      if(adopted&&!draftRows.has(sessionId))draftRows.set(sessionId,adopted);
      if(adopted)orphanRows?.delete(sessionId);
    }
    draftCache.scope=draftScope;
  }
  let composerDraft: {current:ComposerDraft}|undefined;
  if(sessionId){
    composerDraft=voiceDrafts.current.get(dictationOwner)?.draft || draftRows.get(sessionId);
    if(!composerDraft){const draft=new WorkTextDraft();draftRows.set(sessionId,draft);composerDraft=draft;}
  }
  if(rawSurface==="employee")composerDraft=employeeDrafts.current.get(employeeDraftKey);
  if(projectAssistantSurface)composerDraft=projectAssistantDraft.current.draft;
  const draftReceipts = useRef<{ access: typeof accountAccess.current; sessionId: string; ids: Set<string>; ready: boolean }>();
  const verifiedDraftSubject = accountReady && !sessionRestoring ? wallIdentity.current : undefined;
  if (verifiedDraftSubject && draftStoreMarker.current && composerDraft instanceof WorkTextDraft) {
    const employeeSlot = rawSurface === "employee" && projectSelection?.id && selectedEmployee?.id
      ? ["employee", projectSelection.id, selectedEmployee.id] : undefined;
    const ordinarySlot = rawSurface === "session" && ordinaryTaskConversation && sessionId && (workspace || !needsWorkspace(agent))
      ? ["session", agent, workspace || "", sessionId] : undefined;
    const slot = employeeSlot || ordinarySlot;
    if (slot) {
      const access = accountAccess.current;
      composerDraft.bind(verifiedDraftSubject, draftStoreMarker.current, slot, () =>
        accountAccess.current === access && access.ready && wallIdentity.current === verifiedDraftSubject);
      const receipt = draftReceipts.current;
      const receiptSession = employeeSlot ? employeeSessionId : sessionId;
      if (employeeSlot && managedMessageScope && employeeDetail?.project.messages) {
        const keys = employeeDetail.project.messages.flatMap(row =>
          row.frm === "user" && row.to === selectedEmployee?.id && row.refs?.request_key ? [row.refs.request_key] : []);
        composerDraft.observeReceipts(managedMessageScope, new Set(keys), true);
      } else if (receipt?.access === accountAccess.current && receipt.sessionId === receiptSession) {
        composerDraft.observeReceipts(receiptSession, receipt.ids, receipt.ready);
      }
    }
  }
  const assistantNavigation = useRef(0);
  // HTTP history is provisional until this conversation's ordered WS snapshot arrives.
  // This generation owns transcript writes only; it must not cancel route/model actions.
  const transcriptHistory = useRef({account:draftOwner,generation:0,sessionId:null as string|null});
  if(transcriptHistory.current.account!==draftOwner){
    transcriptHistory.current={account:draftOwner,generation:transcriptHistory.current.generation+1,sessionId:null};
  }
  const beginTranscriptHistory = useCallback((id:string)=>{
    setOpeningHistory(null);
    const ticket={account:transcriptHistory.current.account,generation:transcriptHistory.current.generation+1,sessionId:id};
    transcriptHistory.current=ticket;
    return ticket;
  },[]);
  // The ticket names the requested owner before React commits setSessionId. A fast
  // HTTP result must not be rejected just because the rendered SID still names the old view.
  const canApplyTranscriptHistory = useCallback((ticket:{account:string;generation:number;sessionId:string})=>
    transcriptHistory.current===ticket,[]);
  const supersedeTranscriptHistory = useCallback((id?:string)=>{
    const current=transcriptHistory.current;
    if(id!==undefined&&current.sessionId!==id)return;
    setOpeningHistory(null);
    transcriptHistory.current={account:current.account,generation:current.generation+1,sessionId:null};
  },[]);
  const [assistantOpenError, setAssistantOpenError] = useState(false);
  const assistantOpenRequest=useRef<number|null>(null);
  const assistantNeedsName = assistant.snapshot?.authenticated === true && !assistant.snapshot.identity;
  // D1 (owner decision 2026-09-16): the FIRST screen never asks the user to configure a
  // folder. Only a project-scoped persona gates — and that gate is about PROJECT BINDING,
  // not about being allowed to start:
  //
  //   · Cowork (日常任务) does NOT gate. Its contract already starts orphan — the server
  //     provisions a per-conversation directory under the base space and reports the path in
  //     the `ready` event, which the connection handler adopts (`if (d.workspace) setWorkspace`).
  //     Asking first only put a dialog between the user and the input box they came for, and
  //     the answer ("做一个培训筹备说明") rarely implies a folder the user could name.
  //   · Code (开发) DOES gate. A code session is anchored to one repository for its whole
  //     life (git-bound: project grouping in the sidebar, checkpoints, diffs); there is no
  //     honest default the app could invent, so the choice belongs to the user before the
  //     first turn. That is the persona's existing contract, unchanged by this decision.
  //
  // `needsWorkspace` still governs the scaffolding around a session (space chip in the rail,
  // adopting the scratch dir); it just no longer decides whether the first screen is usable.
  const folderGateNeeded = showGate && gatesWorkspace(agent);
  // Do not depend on workspace itself: ready may adopt a scratch folder without reconnecting.
  const sessionConnectionReady = accountReady && !sessionRestoring &&
    !onboarding && !folderGateNeeded && !assistantNeedsName && !assistant.pending && (rawSurface!=="employee" || (employeeWritable && memberBinding.status==="ready" && employeeSessionId===sessionId));
  const sessionEntryReady = sessionConnectionReady && (surface === "session" || projectAssistantReady);
  sessionEntryReadyRef.current = sessionEntryReady;
  const sessionSurfaceVisible = (rawSurface === "session" || rawSurface === "employee") && surface !== "kdna";
  useEffect(() => {
    setModeCheckingSlow(false);
    const checking =
      sessionSurfaceVisible &&
      sessionConnectionReady &&
      !assistantConversation &&
      !modeError &&
      !pendingMode &&
      (!modeReady || confirmedModeSession.current !== sessionId);
    if (!checking) return;
    const timer = window.setTimeout(() => setModeCheckingSlow(true), 2500);
    return () => window.clearTimeout(timer);
  }, [sessionSurfaceVisible, sessionConnectionReady, assistantConversation, modeError, pendingMode, modeReady, sessionId]);
  useEffect(() => {
    if (!sessionEntryReady) return;
    try { localStorage.setItem(LAST_CONVERSATION_KIND_KEY, assistantConversation ? "assistant" : "ordinary"); }
    catch { /* An unavailable preference store must not block a conversation. */ }
  }, [sessionEntryReady, assistantConversation]);
  // True once we've resumed a prior conversation on boot (drives the splash wording).
  const [resumedExisting, setResumedExisting] = useState(false);
  // Latched: keep the boot splash up until the restored session is actually CONNECTED (not just
  // until `booting` clears), so an early click can't land on a session that's still settling.
  const [uiReady, setUiReady] = useState(false);
  // Boot finale: once the UI is ready, the splash mark plays the judgment tail
  // (pause → yellow ring → restore, the brand's "ready" moment) before revealing.
  // Latched so a later reconnect never replays the splash.
  const [bootFinale, setBootFinale] = useState(false);
  const finaleStarted = useRef(false);
  const memberReadingId = managedMessageScope || employeeSessionId;
  const reading = useConversationReading({
    account:draftOwner, sessionId:rawSurface==="employee"?memberReadingId:sessionId,
    visible:surface==="session"&&!railMaximized&&uiReady&&!bootFinale&&!booting,
    scrollRef,items:managedMessageScope ? employeeDetail?.project.messages : items,streaming,
    ready:rawSurface==="employee" ? !!managedMessageScope || employeeHistoryReady : !activeOpeningHistory,
    explicitPosition:rawSurface==="employee"&&employeeRecordSelection?.account===draftOwner&&employeeRecordSelection?.projectId===projectSelection?.id
      &&employeeRecordSelection?.memberId===selectedEmployeeId?employeeRecordSelection?.key:undefined,
  });
  const {following,handleScroll,followLatest}=reading;

  const deferEmployeeRecord=useCallback((target:RecordTarget)=>{
    const owner=employeeRecordOwner.current;
    if(!owner.active||owner.account!==draftOwner||owner.projectId!==target.projectId||owner.memberId!==target.memberId)return ()=>{};
    return reading.deferContent(draftOwner,memberReadingId,target.sessionId);
  },[draftOwner,memberReadingId,reading.deferContent]);

  // Clamp the rendered width to available room without overwriting what the user
  // chose. Expanding the window restores that preference, including preview width.
  useEffect(() => {
    const measure = () => {
      const width = document.querySelector(".main-workspace")?.getBoundingClientRect().width;
      setRailRoomWidth(width && width > 0 ? width : window.innerWidth);
    };
    window.addEventListener("resize", measure);
    const workspaceElement = document.querySelector(".main-workspace");
    const observer = typeof ResizeObserver === "undefined" ? undefined : new ResizeObserver(measure);
    if (workspaceElement) observer?.observe(workspaceElement);
    measure();
    return () => { window.removeEventListener("resize", measure); observer?.disconnect(); };
  }, [navCollapsed, surface, booting, uiReady, bootFinale]);

  // Secondary information gives the conversation room as its actual column shrinks.
  useEffect(() => {
    const column = document.querySelector(".main-chat");
    if (!column || typeof ResizeObserver === "undefined") return;
    let previousWidth = column.getBoundingClientRect().width;
    const observer = new ResizeObserver(() => {
      const width = column.getBoundingClientRect().width;
      if (width > 0 && width !== previousWidth && width <= 800) setHudOpen(false);
      previousWidth = width;
    });
    observer.observe(column);
    return () => observer.disconnect();
  }, [surface, booting, uiReady, bootFinale]);

  // On boot with no seeded workspace, reopen the last thing the user had — most recent
  // conversation (restores its folder + agent + transcript), else the most recent project
  // folder. Only a true first run (nothing to resume) falls through to the folder gate —
  // and since D1 (2026-09-16) only a PROJECT-SCOPED persona is gated there.
  const resumeLastOrGate = async () => {
    // Do not briefly read/connect the last ordinary task before account resolution.
    // The normal assistant entry below keeps failures visible and retains Retry.
    if (restoreAssistantOnBoot.current) { setShowGate(false); return; }
    let loadedSessions: SessionInfo[] = [];
    const entryOwner=transcriptHistory.current;
    const access=accountAccess.current;
    if (!access.ready) return;
    try {
      loadedSessions = (await getSessions()).filter((s) => s.session_id && !s.session_id.startsWith("__"));
      if(accountAccess.current!==access||transcriptHistory.current!==entryOwner)return;
      setSessions(loadedSessions);setSessionListOwner(sessionRefreshOwner);
      const sess = loadedSessions;
      const ts = (s: SessionInfo) => parseSessionTimestamp(s.updated_at) || Number(s.updated_at) || 0;
      const last = [...sess].sort((a, b) => ts(b) - ts(a))[0];
      if (last) {
        setResumedExisting(true);
        if (last.agent) setAgent(last.agent);
        if (last.workspace) {
          setWorkspace(last.workspace);
        }
        const readingTicket=reading.beginHistory(last.session_id);
        const historyTicket=beginTranscriptHistory(last.session_id);
        try {
          const messages = await getSessionMessages(last.session_id);
          if(accountAccess.current!==access||!canApplyTranscriptHistory(historyTicket))return;
          turnTiming.clear();
          setItems(itemsFromMessages(messages, modelLabels));
          setRenderedConversation({owner:sessionRefreshOwner,sid:last.session_id});
          reading.finishHistory(readingTicket);
          setUsage(applyCachedSessionLimits(last.session_id, usageFromMessages(messages)));
        } catch {
          if(accountAccess.current!==access||!canApplyTranscriptHistory(historyTicket))return;
          setItems([]);
          setUsage(emptyUsage());
        }
        setSessionId(last.session_id);
        setShowGate(false);
        return;
      }
    } catch {
      /* fall through */
    }
    if(accountAccess.current!==access||transcriptHistory.current!==entryOwner)return;
    try {
      const recents = await getRecentWorkspaces();
      if(accountAccess.current!==access||transcriptHistory.current!==entryOwner)return;
      setProjects(recents);
      // Only auto-adopt a recent folder for gated surfaces (Code). Cowork starts orphan.
      if (gatesWorkspace(agent)) {
        const ws = usableSpaces(recents)[0];
        if (ws) {
          setWorkspace(ws.path);
          setShowGate(false);
          return;
        }
      }
    } catch {
      /* fall through */
    }
    if(accountAccess.current!==access||transcriptHistory.current!==entryOwner)return;
    // D1: a true first run gates only for a project-scoped persona. Cowork's first session
    // starts orphan on purpose (“孤儿启动”): the server auto-creates this conversation's
    // directory under the base space and the `ready` event hands the path back, so there is
    // nothing to ask. (Historically this line also gated Cowork when the sidecar shipped no
    // --cwd — the dialog the owner removed on 2026-09-16.)
    setShowGate(gatesWorkspace(agent));
  };

  useEffect(() => {
    let cancelled = false;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    setBooting(true);
    setBootError(null);
    const attempt = (tries: number) => {
      if (cancelled) return;
      getHealth()
        .then(async (h) => {
          if (cancelled) return;
          setBackendReady(true);
          setModel(h.model);
          setServerDefaultWs(h.default_workspace);
          if (!cancelled) setBooting(false);
        })
        .catch((error) => {
          if (cancelled) return;
          if (tries <= 0) {
            setBooting(false);
            // R3 语言一致：启动失败屏印的是错误自己那句话，不要 `String(Error)` 的 `Error: ` 前缀。
            setBootError(error instanceof Error ? error.message : String(error));
            // A dead backend still gates a project-scoped persona (it has to name a repo
            // eventually); a knowledge persona must not be met with a folder dialog it can
            // do nothing with — it gets the in-app boot error instead.
            setShowGate(gatesWorkspace(agent));
          } else {
            retryTimer = setTimeout(() => attempt(tries - 1), 500);
          }
        });
    };
    attempt(40); // ~20s of 500ms retries
    return () => {
      cancelled = true;
      clearTimeout(retryTimer);
    };
  }, [bootAttempt]);

  // Fetch product & companion-edge capabilities once on boot (zero polling;
  // only re-reads on explicit account change).
  useEffect(() => {
    if (booting || !backendReady) return;
    let active = true;
    const readCapabilities = () => {
      void getCapabilities().then((caps) => {
        if (active) setProductCapabilities(caps);
      });
    };
    readCapabilities();
    window.addEventListener(WALL_CHANGED, readCapabilities);
    return () => {
      active = false;
      window.removeEventListener(WALL_CHANGED, readCapabilities);
    };
  }, [booting, backendReady]);

  // A failed local status read suspends private work. Only a verified status
  // can decide whether to resume the same account or ask for sign-in.
  useEffect(() => {
    if (booting || !backendReady) return;
    let active = true;
    let reconnecting = false;
    const readLocalStatus = async () => {
      if (!active) return;
      const request = ++wallStatusRequest.current;
      const status = await wallStatus().catch(() => null);
      if (!active || request !== wallStatusRequest.current) return;
      const previous = wallIdentity.current;
      const wallRequired = Boolean(status?.wall_required ?? status?.enabled);
      const authAvailable = Boolean(status?.auth_available ?? status?.enabled);
      const localOptional = Boolean(status && !wallRequired && !status.signed_in && status.local_mode === true);
      const subject = wallAccountSubject(status);
      const identity = status?.signed_in ? subject : localOptional ? "local:default" : undefined;
      const needsSignIn = status?.signed_in === false && wallRequired && (
        status.identity_state === "EXPIRED" || status.identity_state === "RESCUE" ||
        (!status.user_id && (!status.identity_state || status.identity_state === "UNVERIFIED"))
      );
      if (!status || typeof status.enabled !== "boolean" || typeof status.signed_in !== "boolean" ||
          status.vault_unavailable || (previous && wallRequired && !identity && !needsSignIn)) {
        suspendWallAccess();
        setWallUnavailable(true);
        setWallChecking(false);
        return;
      }
      const expiredSameAccount = previous !== undefined && !status.signed_in &&
        status.identity_state === "EXPIRED" && subject === previous;
      const optionalLocalBridge = !wallRequired && (previous === "local:default" || identity === "local:default");
      if (previous && identity !== previous && !expiredSameAccount) {
        if (optionalLocalBridge) {
          wallIdentity.current = identity;
          if (identity) setComposerTextDraftOwner(identity);
        } else {
          // Another window can change the shared account while this one is open.
          // A signed-out status can also reflect local rescue without an explicit logout.
          if (identity) setComposerTextDraftOwner(identity);
          announceWallChanged();
          return;
        }
      }
      // The account wall can confirm fresh credentials before the draft is exposed again.
      if (expiredSameAccount) suspendWallAccess();
      else wallIdentity.current = identity;
      if (identity && !confirmDraftOwner(identity)) return;
      const showOptionalWelcome = localOptional && authAvailable && !isWelcomeDismissed();
      setWallStatusSnapshot(status);
      if (status.capabilities) {
        setProductCapabilities(status.capabilities);
      }
      setWallGate((wallRequired && !status.signed_in) || showOptionalWelcome ? true : null);
      setWallUnavailable(false);
      setWallChecking(false);
    };
    const monitor = () => {
      if (!wallGateRef.current || resumeWallEntry.current) void readLocalStatus();
    };
    const readOnReturn = () => { if (!document.hidden) monitor(); };
    const reconnected = async () => {
      if (!active || reconnecting || wallGateRef.current) return;
      reconnecting = true;
      try {
        if (accountAccess.current.ready) await wallRefresh("reconnect").catch(() => null);
        await readLocalStatus();
      } finally {
        reconnecting = false;
      }
    };
    // Gateway maintenance belongs to the sidecar. The window only reads its local state.
    void readLocalStatus();
    probeWallOnDisconnect.current = monitor;
    const timer = setInterval(monitor, 60_000);
    window.addEventListener("focus", readOnReturn);
    window.addEventListener("online", reconnected);
    document.addEventListener("visibilitychange", readOnReturn);
    return () => {
      active = false;
      probeWallOnDisconnect.current = null;
      clearInterval(timer);
      window.removeEventListener("focus", readOnReturn);
      window.removeEventListener("online", reconnected);
      document.removeEventListener("visibilitychange", readOnReturn);
    };
  }, [booting, backendReady, wallCheckEpoch, suspendWallAccess, confirmDraftOwner]);

  useEffect(() => {
    const onWallRecheck = () => {
      if (accountAccess.current.ready) recheckWall();
    };
    window.addEventListener(WALL_RECHECK, onWallRecheck);
    return () => window.removeEventListener(WALL_RECHECK, onWallRecheck);
  }, [recheckWall]);

  const clearReading = reading.clear;
  const clearAccountState = useCallback(() => {
    wallStatusRequest.current += 1;
    if (accountAccess.current.ready) accountAccess.current = { ready: false };
    wallIdentity.current = undefined;
    draftStoreMarker.current = undefined;
    resumeWallEntry.current = undefined;
    repositorySessionRef.current = null;
    assistantNavigation.current += 1;
    supersedeTranscriptHistory();
    clearReading();employeeRecordReadings.current.owners.clear();
    composerDrafts.current={owner:"",scope:"",buckets:new Map()};
    employeeDrafts.current.clear();voiceDrafts.current.clear();
    draftReceipts.current = undefined;
    setEmployeeRecordSelection(undefined);
    restoreAssistantOnBoot.current = false;
    try { localStorage.removeItem(LAST_CONVERSATION_KIND_KEY); } catch { /* best effort */ }
    setKdnaVisited(false); setKdnaRecent({scope:"",assets:[]});
    setKdnaCurrentView("manage"); setKdnaAssetRequest({key:0}); setKdnaCreateKey(0); setKdnaLibraryKey(0); setKdnaSampleKey(0);
    setKdnaReaderJump(null);
    setInboxFocusId(null); setInboxReturnTaskId(null); setAssistantTaskId(null);
    setAssistantLanding(value => ({tab:"conversation",key:value.key+1}));
    sessionRef.current?.close();
    setPaletteOpen(false);
    setQuickCaptureOpen(false);
    setStoppingSessionId(null);
    setStopError("");
    setItems([]); setStreaming(""); setSessions([]); setTodo([]);
    setSessionId(newId()); setWorkspace(null); setSurface("super-assistant");
  }, [clearReading, supersedeTranscriptHistory]);

  // In-app sign-out (sidebar account row) announces WALL_CHANGED — re-check the
  // session and re-arm the gate so the app returns to the wall immediately.
  useEffect(() => {
    const onWallChanged = (event: Event) => {
      if ((event as CustomEvent<{ signedOut?: boolean }>).detail?.signedOut === true) setComposerTextDraftOwner();
      clearAccountState();
      setWallUnavailable(false);
      setWallChecking(true);
      setWallCheckEpoch((value) => value + 1);
    };
    window.addEventListener(WALL_CHANGED, onWallChanged);
    return () => window.removeEventListener(WALL_CHANGED, onWallChanged);
  }, [clearAccountState]);

  // Reveal the shell in ONE commit: the finale latch and `uiReady` have to land together.
  // Split across two effects (which is what this was until 2026-09-18) React commits `uiReady`
  // first and `bootFinale` a beat later. Between those two commits the early return below stops
  // matching, so the REAL shell — entry dialog included — paints and is then covered by the
  // splash again. Measured on the runner: 68–76ms of shell, every boot. That transient is what
  // `App.entry.test.tsx` could resolve inside (`findByRole` finds the setup dialog) while the very
  // next synchronous query saw the splash (CI 35294937180 / 35297786743, both at
  // App.entry.test.tsx:155), and it is the same "the real tree paints for roughly ONE FRAME …
  // → splash again (the boot latch)" flicker `scripts/gui_visual_check.cjs` had to work around
  // with a three-poll hold. One batched update removes the window entirely: the splash stays up
  // through the finale's allotted time, so the reveal is a boot deadline rather than a race.
  const revealShell = useCallback(() => {
    if (finaleStarted.current) {
      setUiReady(true);
      return;
    }
    finaleStarted.current = true;
    setBootFinale(true);
    setUiReady(true);
  }, []);

  // Reveal the UI once boot has settled AND the restored session is connected (or we're showing
  // the folder gate or first-run onboarding/naming). Latched, so later reconnects never flash.
  useEffect(() => {
    if (uiReady || booting) return;
    if (accountReady && !sessionRestoring && (onboarding || assistantNeedsName)) {
      finaleStarted.current = true;
      setBootFinale(false);
      setUiReady(true);
      return;
    }
    if (connected || showGate) revealShell();
  }, [uiReady, booting, connected, showGate, accountReady, sessionRestoring, onboarding, assistantNeedsName, revealShell]);
  // Safety net: if the restored session never reports connected (backend slow/unreachable), reveal
  // the UI anyway. Boot already passed the health check, so a live connect is sub-second; this only
  // bites in the failure case, so keep it short.
  useEffect(() => {
    if (uiReady || booting) return;
    const t = setTimeout(revealShell, 1500);
    return () => clearTimeout(t);
  }, [uiReady, booting, revealShell]);

  useEffect(() => {
    if (!bootFinale) return;
    // A hidden or throttled native window may never paint the final frame.
    const deadline = performance.now() + BRAND_FINISH_DURATION_MS;
    const finish = () => setBootFinale(false);
    const catchUp = () => { if (performance.now() >= deadline) finish(); };
    const timer = setTimeout(finish, BRAND_FINISH_DURATION_MS);
    window.addEventListener("focus", catchUp);
    document.addEventListener("visibilitychange", catchUp);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("focus", catchUp);
      document.removeEventListener("visibilitychange", catchUp);
    };
  }, [bootFinale]);

  const loadSettings = async () => {
    const access = accountAccess.current;
    if (!access.ready) return;
    return getSettings()
      .then((s) => {
        if (accountAccess.current !== access) return;
        const nextModels = s.models || [];
        const prevDefault = configuredDefaultModelRef.current;
        const nextDefault = s.model_ready === true ? s.model || "" : "";
        setModels(nextModels);
        setModelLabels(s.model_labels || {});
        setModelContextWindows(s.model_context_windows || {});
        setContextBar(s.context_bar === true);
        setModelReady(s.model_ready);
        configuredDefaultModelRef.current = nextDefault;
        setConfiguredDefaultModel(nextDefault);
        const currentModel = modelRef.current;
        if (s.model_ready === true && nextDefault && currentModel) {
          const removedFromCatalog = nextModels.length > 0 && !nextModels.includes(currentModel);
          const followedOldDefault =
            Boolean(prevDefault) && currentModel === prevDefault && nextDefault !== prevDefault;
          const switchedFromLocalOllama =
            currentModel.startsWith("ollama:") &&
            !nextDefault.startsWith("ollama:") &&
            currentModel !== nextDefault;
          if (removedFromCatalog || followedOldDefault || switchedFromLocalOllama) {
            setModel(nextDefault);
            sessionRef.current?.setModel?.(nextDefault);
          }
        } else if (
          s.model_ready === false &&
          nextModels.length === 0 &&
          currentModel.startsWith("ollama:")
        ) {
          setModel("");
        }
        if (s.surfaces) setSurfaces(s.surfaces);
        if (s.base_space) setBaseSpace(s.base_space);
        if (s.scratch_base) setScratchBase(s.scratch_base);
        return s;
      })
      .catch(() => {});
  };

  useEffect(() => {
    const onModelsChanged = () => {
      if (accountAccess.current.ready) void loadSettings();
    };
    window.addEventListener(MODELS_CHANGED, onModelsChanged);
    return () => window.removeEventListener(MODELS_CHANGED, onModelsChanged);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!accountReady) { setSessionRestoring(true); return; }
    const access = accountAccess.current;
    // A later identity Retry must keep the current conversation, rather than selecting the
    // newest ordinary task again. Only unfinished entry work follows context resolution.
    if (initializedSessionEntry.current?.access === access && initializedSessionEntry.current.bootAttempt === bootAttempt) return;
    if (assistant.pending) { setSessionRestoring(true); return; }
    let active = true;
    const owner = draftOwner;
    const current = () => active && accountAccess.current === access && transcriptHistory.current.account === owner;
    void (async () => {
      const recovery = resumeWallEntry.current;
      if (recovery && recovery.subject === wallIdentity.current) {
        // Context renewal clears the runtime's assistant-session registry. Recheck
        // the exact existing entry before reconnecting it under the fresh lease.
        const sid = recovery.assistantSessionId;
        if (surface === "session" && sid && currentSessionId.current === sid && !isAssistantSession(sid)) {
          const owned = await getSessions().then(rows => rows.some(row => row.session_id === sid && row.assistant_id)).catch(() => false);
          if (!current()) return;
          if (!owned) {
            setAssistantOpenError(true);
            setSurface("super-assistant");
          }
        }
        resumeWallEntry.current = undefined;
        initializedSessionEntry.current = { access, bootAttempt };
        setSessionRestoring(false);
        return;
      }
      const settings = await loadSettings();
      if (!current()) return;
      if (isTauri() && settings) setOnboarding(!settings.onboarded);
      // Resolve the initial context before issuing owner-bound history reads. A genuine
      // identity failure still admits ordinary work and leaves the assistant's Retry visible.
      if (serverDefaultWs && gatesWorkspace(agent)) setWorkspace(serverDefaultWs);
      else await resumeLastOrGate();
      if (current()) {
        initializedSessionEntry.current = { access, bootAttempt };
        setSessionRestoring(false);
      }
    })();
    return () => { active = false; };
    // Initialize once per admitted account; changes while entry is pending restart the
    // unfinished attempt, without weakening account or transcript ownership checks.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [accountReady, bootAttempt, assistant.pending, draftOwner]);

  // Open Settings → Configure Models (from the composer's "No model connected" chip).
  const openModelSetup = () => {
    openSettings("models");
    if (ordinaryWorkSession) setModelSettingsDraft({ owner: draftOwner, sessionId: ordinaryWorkSession });
  };
  const settingsReturnAction = assistantModelSetup.returnTarget
    ? { label: t(assistantModelSetup.returnTarget.taskId ? "superAssistant.backTask" : "superAssistant.backPhone"),
        onReturn: returnFromAssistantSettings }
    : settingsFromPhone ? { label: t("tasks.title"), onReturn: () => setSurface("tasks") }
    : modelSettingsDraft?.sessionId === sessionId && modelSettingsDraft.owner === draftOwner
      ? { label: t("settings.backToDraft"), onReturn: () => setSurface("session") } : undefined;

  // Leaving the Settings page: pick up any model/surface changes for the composer (the modal used to
  // do this on close).
  useEffect(() => {
    if (surface === "settings") return;
    setModelSettingsDraft(undefined);
    if (accountReady && !sessionRestoring) void loadSettings();
  }, [surface, accountReady, sessionRestoring]);

  useEffect(() => {
    if (accountReady && !sessionRestoring) refreshSessions();
  }, [refreshSessions, accountReady, sessionRestoring]);

  // Keep the session list fresh for attention/liveness badges and sessions created
  // out-of-band (unattended work, messaging, automations). WS-incremental (perf §9.8):
  // a session write (rename/archive/delete) or a turn completing on any window
  // re-dispatches SESSIONS_CHANGED and we refetch — no fixed-interval poll.
  useEffect(() => {
    const onSessions = () => refreshSessions();
    window.addEventListener(SESSIONS_CHANGED, onSessions);
    return () => window.removeEventListener(SESSIONS_CHANGED, onSessions);
  }, [refreshSessions]);

  // Persona toggles can archive sessions server-side (disable-archives, §18): refetch on the
  // personas-changed event so the sidebar section disappears immediately, not on the next poll.
  useEffect(() => {
    const onPersonas = () => refreshSessions();
    window.addEventListener(PERSONAS_CHANGED, onPersonas);
    return () => window.removeEventListener(PERSONAS_CHANGED, onPersonas);
  }, [refreshSessions]);

  // If the active surface isn't visible (hidden in Settings, or a resumed session landed on a
  // hidden surface), fall back to Cowork (always visible). Watches both agent and surfaces so it
  // corrects regardless of which settled last.
  useEffect(() => {
    // A 派活 task thread is exempt: the server pins it to `code` and the user opened it on
    // purpose (see `taskThreadRef`). Every other route into a hidden persona still corrects.
    const taskThread = taskThreadRef.current === sessionId;
    // Once the registry is available its enabled flag is the same truth used by New Task.
    // Legacy visibility remains a fallback only for installations without this registry entry.
    if (!accountReady || sessionRestoring || !personas && !personasFailed) return;
    const registered = personas?.find(p => p.id === agent);
    const selectedCode = agent === "code" && !!workspace && registered?.enabled_explicit === false &&
      (repositorySessionRef.current === sessionId || (sessionListOwner === sessionRefreshOwner && sessions.some(row => (
        row.session_id === sessionId && row.agent === "code" && row.workspace === workspace && !row.archived
      ))));
    if (selectedCode) return;
    const disabled = registered ? !registered.enabled
      : (agent === "chat" && !surfaces.chat) || (agent === "code" && !surfaces.code);
    if (disabled && !taskThread && agent !== "cowork") {
      switchAgent("cowork");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [agent, surfaces, sessionId, workspace, sessions, sessionListOwner, sessionRefreshOwner, personas, personasFailed, accountReady, sessionRestoring]);

  useEffect(() => {
    if (surface === "session" && !assistantConversation) rememberLastSession(agent, sessionId, workspace);
  }, [surface, agent, sessionId, workspace]);

  // (re)connect when workspace, session, or agent changes
  useEffect(() => {
    markModeReady(false);
    confirmedModeSession.current = null;
    clearModeRequest();
    setModeError(null);
    setConnected(false);
    draftReceipts.current = undefined;
    if (!sessionConnectionReady) return;
    let active = true;
    const access = accountAccess.current;
    const observeDraftReceipts = (values: unknown[], ready = false) => {
      if (accountAccess.current !== access || !access.ready) return;
      const ids = values.filter((id): id is string => typeof id === "string");
      const record = draftReceipts.current;
      if (!ready && record?.access === access && record.sessionId === sessionId) {
        ids.forEach(id => record.ids.add(id));
      } else {
        draftReceipts.current = { access, sessionId, ids: new Set(ids), ready };
      }
    };
    const turnClock = turnTiming.connect();
    const connectionKey=`${sessionId}:${agent}`;
    if(reconnectState.current.key!==connectionKey)reconnectState.current={key:connectionKey,attempts:0,seenReady:false};
    const recovering=reconnectState.current.seenReady;
    let retryTimer:ReturnType<typeof setTimeout>|undefined;
    let stableTimer:ReturnType<typeof setTimeout>|undefined;
    // One receipt, two backends can prove it: the durable contract names the delivered id, a
    // pre-contract backend only echoes the turn it just started. Both end in the same place —
    // the draft leaves the composer and the transcript stops saying 尚未确认收到.
    const acceptPendingSubmission=(match:(submission:UserSubmission)=>boolean)=>{
      const pending=pendingSubmission.current;
      if(pending?.sessionId!==sessionId||!match(pending.submission))return null;
      if(pending.timer){clearTimeout(pending.timer);pending.timer=undefined;}
      pending.settle(true);setAcceptedSubmission({sessionId,submission:pending.submission});pendingSubmission.current=null;
      return pending.submission.id;
    };
    const confirmSubmission=(id:unknown)=>{
      if(typeof id!=="string")return;
      observeDraftReceipts([id]);
      acceptPendingSubmission((submission)=>submission.id===id);
      setItems(previous=>previous.map(item=>item.kind==="user"&&item.clientMessageId===id?{...item,delivery:undefined}:item));
    };
    // Legacy-backend acknowledgement (J1): the engine echoes the user text it is running. Match
    // the exact display text this window sent — plain prose, or a `/skill` force-run. An
    // attachment turn echoes a content array instead, and is deliberately NOT matched: for a
    // backend that cannot prove delivery, a kept draft is better than a made-up receipt.
    const confirmLegacyTurnEcho=(input:unknown,display:unknown)=>{
      const echo=(typeof input==="string"?input:typeof display==="string"?display:"").trim();
      if(!echo)return;
      const accepted=acceptPendingSubmission((submission)=>{
        const sent=submission.skill?`/${submission.skill}${submission.text?` ${submission.text}`:""}`:submission.text;
        return sent.trim()===echo;
      });
      if (accepted) {
        observeDraftReceipts([accepted]);
        setItems(previous=>previous.map(item=>item.kind==="user"&&item.clientMessageId===accepted?{...item,delivery:undefined}:item));
      }
    };
    const handleEvent = (ev: WsEvent) => {
      if (!active || currentSessionId.current !== sessionId) return;
      const d = ev.data || {};
      // The server's effective mode is authoritative for every viewer of this session.
      if (ev.type === "mode_changed") {
        if (d.session_id !== sessionId || !isPermissionMode(d.mode)) return;
        setMode(d.mode);
        confirmedModeSession.current = sessionId;
        markModeReady(true);
        if (!modeRequest.current) setModeError(null);
        if (modeRequest.current?.sessionId === sessionId && modeRequest.current.id === d.request_id) {
          clearModeRequest();
          setModeError(null);
        }
        return;
      }
      const incomingKind = ({ permission_required: "approval", question_requested: "question",
        directory_requested: "directory", plan_proposed: "plan" } as Partial<Record<WsEvent["type"], PromptKind>>)[ev.type];
      if (incomingKind) {
        const identity = readPromptIdentity(d, incomingKind, sessionId);
        // A second viewer may answer before this viewer receives the original broadcast.
        if (identity && acceptedPrompts.current.ids.has(promptKey(identity))) return;
      }
      // An interrupted/errored turn never emits assistant_message, so its streamed partial
      // would otherwise live only in the ephemeral buffer until the next turn_start wipes it
      // (owner-hit 2026-07-22). Promote it to a durable transcript item — the engine persists
      // the same text server-side, so the live view and a session reload now agree.
      const flushPartialStream = () => {
        const partial = streamingRef.current;
        const thinking = reasoningRef.current;
        if (!partial && !thinking) return;
        setStreaming("");
        reasoningRef.current = "";
        setItems((p) => [
          ...p,
          withTurnKdna({
            kind: "assistant" as const,
            text: partial,
            ts: Date.now() / 1000,
            ...(thinking ? { reasoning: thinking } : {}),
          }),
        ]);
      };
      // Any engine event after `compacting` means the summarizer finished (compacted /
      // silent no-op / failure prompt) — the transient must never outlive it.
      if (ev.type !== "compacting") setCompacting(false);
      switch (ev.type) {
        case "ready":
          clearTimeout(retryTimer);
          setReconnecting(false);
          reconnectState.current.seenReady=true;
          // Older sidecars omit this field. An omitted receipt set cannot restore a
          // cold pending draft as though an authoritative set had excluded it.
          if (d.session_id === sessionId && Array.isArray(d.accepted_client_message_ids) &&
              d.accepted_client_message_ids.every((id: unknown) => typeof id === "string")) {
            observeDraftReceipts(d.accepted_client_message_ids, true);
          }
          // Capability probe, re-taken on every connect: an absent receipt set means this
          // backend predates the contract (J1), so the turn echo below is the only delivery
          // proof it will ever offer.
          receiptSupport.current={sessionId,supported:Array.isArray(d.accepted_client_message_ids)};
          setWorkJudgmentSession(d.work_judgment_available === true ? {
            owner: sessionRefreshOwner, sessionId,
            started: Array.isArray(d.snapshot?.messages) && d.snapshot.messages.some((message: { role: string }) => message.role === "user"),
            receipt: d.snapshot?.work_judgment,
          } : undefined);
          if (d.session_id === sessionId && typeof d.snapshot?.temporary === "boolean") {
            setTemporarySession(current => d.snapshot.temporary ? sessionId : current === sessionId ? null : current);
          }
          // Only a stable connection replenishes the budget; flapping must not loop forever.
          stableTimer=setTimeout(()=>{if(active)reconnectState.current.attempts=0;},30000);
          // A first viewer (including a browser reload) must also adopt live state;
          // the earlier HTTP history can lag behind this ordered snapshot.
          if(Array.isArray(d.snapshot?.messages)&&typeof d.snapshot?.running==="boolean") {
            if (d.session_id === sessionId && limitsScopeRef.current === limitsScope) {
              setOpenedLimitsScope(limitsScope);
            }
            turnClock.reset();
            supersedeTranscriptHistory(sessionId);
            setOpeningHistory(current => current?.ticket.account === sessionRefreshOwner && current.ticket.sessionId === sessionId ? null : current);
            const restored=itemsFromMessages(d.snapshot.messages,modelLabels);
            const pending=pendingSubmission.current;
            const accepted=Array.isArray(d.accepted_client_message_ids)?d.accepted_client_message_ids:[];
            if(pending?.sessionId===sessionId&&!accepted.includes(pending.submission.id)){
              const unconfirmed=restored.find(item=>item.kind==="user"&&item.clientMessageId===pending.submission.id);
              if(unconfirmed?.kind==="user")unconfirmed.delivery="unconfirmed";
              else restored.push({...pending.item,delivery:"unconfirmed"});
              if(pending.timer){clearTimeout(pending.timer);pending.timer=undefined;}
              pending.settle(false);
            }
            if (employeeAccess.current.active && employeeAccess.current.sessionId === sessionId) {
              employeeHistoryEpoch.current += 1;
              setEmployeeHistory({ sessionId, status: "ready" });
            }
            setRenderedConversation({owner:sessionRefreshOwner,sid:sessionId});
            setItems(restored);setUsage(applyCachedSessionLimits(sessionId, usageFromMessages(d.snapshot.messages)));setRunning(d.snapshot.running);
            reading.snapshotReady(draftOwner,sessionId);
            setStreaming("");reasoningRef.current = "";setCompacting(false);
            const fromLatest = [...restored].reverse();
            const boundary = fromLatest.findIndex(item => item.kind === "connector" ||
              (item.kind === "user" && item.delivery !== "unconfirmed"));
            const currentTurn = boundary < 0 ? fromLatest : fromLatest.slice(0, boundary);
            const plan = currentTurn.find(item => item.kind === "tool" && item.name === "todo_write" && item.status === "ok");
            setTodo(plan?.kind==="tool"?normalizeTodos(plan.args?.todos??plan.args?.items??[]):[]);
          }
          if(pendingSubmission.current?.sessionId===sessionId&&Array.isArray(d.accepted_client_message_ids)&&d.accepted_client_message_ids.includes(pendingSubmission.current.submission.id))confirmSubmission(pendingSubmission.current.submission.id);
          setConnected(true);
          void refreshPending();
          if (typeof d.model === "string") setModel(d.model);
          setEmptyModelDraft(d.model === "" && Array.isArray(d.snapshot?.messages) &&
            d.snapshot.messages.every((message: { role: string }) => message.role === "system")
            ? { owner: sessionRefreshOwner, sessionId } : undefined);
          if(recovering&&(!Array.isArray(d.snapshot?.messages)||typeof d.snapshot?.running!=="boolean")) {
            markModeReady(false);setModeError(t("composer.recoveryUnavailable"));
          } else if (isPermissionMode(d.mode)) {
            setMode(d.mode);
            confirmedModeSession.current = sessionId;
            markModeReady(true);
            setModeError(null);
          } else {
            markModeReady(false);
            setModeError(t("composer.modeUnavailable"));
          }
          if (d.command_trust?.required) setWorkspaceTrustRequest(d.command_trust);
          // Cowork: adopt the server-provisioned scratch dir (only when we don't already have one).
          if (d.workspace) setWorkspace((cur) => cur || d.workspace);
          if (isPermissionMode(d.mode) && pendingPromptRef.current?.sessionId === sessionId && !modeRequest.current) {
            const prompt = pendingPromptRef.current;
            pendingPromptRef.current = null;
            if(send(prompt.text)===false)prefillComposer(prompt.text, undefined, prompt.sessionId);
          }
          break;
        case "user_message_accepted":
          if(d.session_id===sessionId){
            wipeDraftProtectedAuth(sessionId);
            confirmSubmission(d.client_message_id);
          }
          break;
        case "turn_start":
          setRunning(true);
          setTodo([]);
          wipeDraftProtectedAuth(sessionId);
          setWorkJudgmentSession(current => current?.sessionId === sessionId && current.owner === sessionRefreshOwner
            ? { ...current, started: true, receipt: d.work_judgment ?? current.receipt } : current);
          turnClock.start();
          setStreaming("");
          reasoningRef.current = "";
          setKdnaTurnNonce((n) => n + 1);
          // Per-turn attribution: the backend tells us exactly which judgment this
          // engine carries (injected at build time). The pulse must NOT fire on a
          // ledger-active asset that was activated after the engine was built —
          // that capsule was never injected into this engine.
          {
            const speaksPerTurn = !!(d && typeof d === "object" && "kdna" in d);
            const k = speaksPerTurn ? (d as { kdna?: unknown }).kdna : undefined;
            const payload: TurnKdna | null = normalizeTurnKdna(k) ?? null;
            // Cleared FIRST and unconditionally: the field rides the turn, not the session,
            // so a turn that carried nothing must not inherit the previous turn's identity.
            turnKdnaRef.current = payload;
            setTurnKdna(payload);
            // Only a payload proves the sidecar speaks per-turn — an absent field is also
            // what an older sidecar sends on every turn (that keeps the legacy fallback).
            if (speaksPerTurn) setKdnaPerTurnKnown(true);
            setTurnReadTrace(normalizeReadTrace((d as { read_trace?: unknown }).read_trace) ?? null);
            setTurnPersonalContextTrace(
              normalizePersonalContextTrace(
                (d as { personal_context_trace?: unknown }).personal_context_trace,
              ) ?? null,
            );
          }
          // Background-delivered turns (channel message, self-wake, durable resume) have no local
          // send(), so the triggering message isn't in `items` yet — surface it. A connector message
          // carries a structured `source` (§3.1) → render the rich card; otherwise a plain user item.
          // Foreground turns already appended it in send(); skip the duplicate.
          if (d.source?.connector) {
            const src = d.source as MessageSource;
            setItems((p) => {
              const last = p[p.length - 1];
              return last && last.kind === "connector" && last.source.ts === src.ts && last.source.text === src.text
                ? p
                : [...p, { kind: "connector", source: src }];
            });
          } else {
            const pending = pendingUserEchoRef.current;
            pendingUserEchoRef.current = null;
            setItems((p) => typeof d.client_message_id==="string"&&p.some(item=>item.kind==="user"&&item.clientMessageId===d.client_message_id)?p:appendUserTurn(p,turnInputText(d.input,t),d.display,pending?.sessionId===sessionId?pending.item:undefined));
            // Receipt-capable backends acknowledge with `user_message_accepted`; a legacy one
            // (no receipt set in `ready`) only has this echo. Without it the person reads
            // 尚未确认收到 · 草稿已保留 for the whole turn and may send the same work twice.
            if(receiptSupport.current?.sessionId===sessionId&&!receiptSupport.current.supported)
              confirmLegacyTurnEcho(d.input,d.display);
          }
          break;
        case "assistant_delta":
          setStreaming((s) => s + (d.text || ""));
          break;
        case "reasoning_delta":
          reasoningRef.current += d.text || "";
          break;
        case "assistant_message": {
          if (d.usage) setUsage((u) => addTurnUsage(u, d.usage));
          // The event's reasoning is authoritative (covers background-delivered turns);
          // the local buffer is the fallback for older servers.
          const reasoning = d.reasoning || reasoningRef.current;
          if (d.text || reasoning) {
            const replyId = artifactReplyIdOf(d.artifact_reply_id);
            const linkedWrites = replyId ? linkedArtifactWritesOf(d.artifact_linked_writes) : [];
            const artifactReply = {
              ...(replyId ? { artifactReplyId: replyId } : {}),
              ...(linkedWrites.length ? { artifactLinkedWrites: linkedWrites } : {}),
            };
            const msgKdna = normalizeTurnKdna(d.kdna);
            const msgReadTrace = normalizeReadTrace(d.read_trace) ?? liveReadTraceRef.current ?? undefined;
            const msgPersonalTrace =
              normalizePersonalContextTrace(d.personal_context_trace) ??
              livePersonalContextTraceRef.current ??
              undefined;
            if (msgReadTrace) setTurnReadTrace(msgReadTrace);
            if (msgPersonalTrace) setTurnPersonalContextTrace(msgPersonalTrace);
            const traceFields = {
              hasToolCalls: Array.isArray(d.tool_calls) && d.tool_calls.length > 0,
              ...(msgReadTrace ? { readTrace: msgReadTrace } : {}),
              ...(msgPersonalTrace ? { personalContextTrace: msgPersonalTrace } : {}),
            };
            const answer = msgKdna
              ? {
                  kind: "assistant" as const,
                  text: d.text || "",
                  ts: Date.now() / 1000,
                  ...(reasoning ? { reasoning } : {}),
                  ...artifactReply,
                  ...traceFields,
                  kdna: msgKdna,
                }
              : withTurnKdna({
                  kind: "assistant" as const,
                  text: d.text || "",
                  ts: Date.now() / 1000,
                  ...(reasoning ? { reasoning } : {}),
                  ...artifactReply,
                  ...traceFields,
                });
            turnClock.answer(answer);
            setItems((p) => [...p, answer]);
          }
          setStreaming(""); // finalized into items (or empty tool-only turn)
          reasoningRef.current = "";
          break;
        }
        case "tool_proposed":
          turnClock.answer(null); // Earlier narration belongs to the work, not its final answer.
          if (d.name === "todo_write" && (d.arguments?.todos || d.arguments?.items))
            setTodo(normalizeTodos(d.arguments.todos ?? d.arguments.items));
          setItems((p) => applyToolProposal(p,d));
          break;
        case "tool_started":
          setItems((p) => applyToolStarted(p,d));
          break;
        case "permission_required":
          inboxLoad.current++;
          // Unattended → the backend parked it in the Inbox; don't also surface a live card.
          if (unattendedRef.current) break;
          if (!readPromptIdentity(d, "approval", sessionId)) {
            setPromptError(t("composer.promptIdentityInvalid"));
            break;
          }
          setItems((p) => [
            ...p,
            {
              kind: "approval",
              prompt: readPromptIdentity(d, "approval", sessionId),
              toolCallId: typeof d.tool_call_id === "string" && d.tool_call_id ? d.tool_call_id : undefined,
              name: d.name,
              args: d.arguments,
              reason: d.reason,
              category: d.category,
              plannedJudgment: d.planned_judgment || undefined,
              standingTarget: d.standing_target || undefined,
              reconfirmation: d.reconfirmation === "external_source",
              externalSources: Array.isArray(d.external_sources) ? d.external_sources : undefined,
              // 阶段 15B 交付 2c/2b: the reviewer's own reason for hesitating, and our records
              // about the files this action names. Both are optional — an action that never
              // reached the reviewer, or names no file we know, simply carries neither.
              review: d.review || undefined,
              provenance: Array.isArray(d.provenance) && d.provenance.length ? d.provenance : undefined,
            },
          ]);
          break;
        case "directory_requested":
          inboxLoad.current++;
          if (unattendedRef.current) break;
          if (!readPromptIdentity(d, "directory", sessionId)) {
            setPromptError(t("composer.promptIdentityInvalid"));
            break;
          }
          setItems((p) => [
            ...p,
            { kind: "dirreq", prompt: readPromptIdentity(d, "directory", sessionId), reason: d.reason || "", path: d.path || "", writable: !!d.writable },
          ]);
          break;
        case "plan_proposed":
          inboxLoad.current++;
          if (unattendedRef.current) break;
          if (!readPromptIdentity(d, "plan", sessionId)) {
            setPromptError(t("composer.promptIdentityInvalid"));
            break;
          }
          setItems((p) => [...p, { kind: "planreq", prompt: readPromptIdentity(d, "plan", sessionId), plan: d.plan || "" }]);
          break;
        case "question_requested":
          inboxLoad.current++;
          if (!readPromptIdentity(d, "question", sessionId)) {
            setPromptError(t("composer.promptIdentityInvalid"));
            break;
          }
          // ask_user in an attended session — answered inline (not routed to the Inbox).
          setItems((p) => [
            ...p,
            {
              kind: "question",
              prompt: readPromptIdentity(d, "question", sessionId),
              question: d.question || "",
              options: d.options || [],
              allow_text: d.allow_text !== false,
              multi: !!d.multi,
              header: d.header || "",
              questions: d.questions || [],
            },
          ]);
          break;
        case "tool_finished":
          setItems((p) => applyToolCompletion(p,d));
          if (d.read_trace) {
            const nextReadTrace = normalizeReadTrace(d.read_trace);
            if (nextReadTrace) setTurnReadTrace(nextReadTrace);
          }
          // Refresh the right rail when something it shows may have changed: browser state, or a
          // file write that should appear under Artifacts immediately (not only after the turn).
          if (String(d.name || "").startsWith("browser_") || FILE_WRITE_TOOLS.has(d.name)) {
            setBrowserRefreshKey((k) => k + 1);
          }
          break;
        case "turn_end": {
          const endReadTrace = normalizeReadTrace(d.read_trace);
          const endPersonalTrace = normalizePersonalContextTrace(d.personal_context_trace);
          if (endReadTrace) setTurnReadTrace(endReadTrace);
          if (endPersonalTrace) setTurnPersonalContextTrace(endPersonalTrace);
          setItems((prev) => {
            const settled = settleUnfinishedTools(prev);
            if (!endReadTrace && !endPersonalTrace) return settled;
            for (let idx = settled.length - 1; idx >= 0; idx--) {
              if (settled[idx].kind === "assistant") {
                const next = [...settled];
                const target = next[idx];
                if (target.kind === "assistant") {
                  next[idx] = withTurnEvidence(target, {
                    ...(endReadTrace ? { readTrace: endReadTrace } : {}),
                    ...(endPersonalTrace ? { personalContextTrace: endPersonalTrace } : {}),
                  });
                }
                return next;
              }
            }
            return settled;
          });
          if (d.work_judgment) {
            clearDraftJudgment(sessionId);
            setWorkJudgmentSession((current) =>
              current?.sessionId === sessionId && current.owner === sessionRefreshOwner
                ? { ...current, started: true, receipt: d.work_judgment }
                : current,
            );
          }
          if (d.routing && typeof d.routing === "object") {
            setUsage((u) => applyTurnRouting(u, d.routing));
          }
          if (d.status && d.status !== "completed") turnClock.reset();
          if (d.status === "max_iterations_exceeded")
            setItems((p) => [...p, { kind: "notice", tone: "warn", text: t("notice.maxIterations") }]);
          if (sessionId && !isAssistantSession(sessionId) && !isProjectEmployeeSession(sessionId)) {
            refreshSessionCheckpoints(sessionId);
          }
          break;
        }
        case "model_changed":
          // Mid-session switch (server-applied): update the header fact and drop the
          // persisted marker into the live transcript (replay renders it from history).
          if (d.model) setModel(d.model);
          setItems((p) => [
            ...p,
            { kind: "notice", tone: "info", text: modelSwitchText(d.model, d.text, modelLabels) },
          ]);
          break;
        case "compacting":
          setCompacting(true);
          break;
        case "compacted":
          // Auto-compaction marker (OPE-27): outbound-only — the transcript stays intact,
          // this divider just shows where the model's memory was summarized.
          setItems((p) => [...p, { kind: "notice", tone: "info", text: t("notice.compacted") }]);
          break;
        case "interrupted":
          turnClock.reset();
          setItems(settleUnfinishedTools);
          flushPartialStream();
          // WF-16: the live frame path spoke the protocol's language while the restored-message
          // path (`itemsFromMessages`) already used `notice.*` — same state, two voices.
          setItems((p) => [...p, { kind: "notice", tone: "warn", text: t("notice.interrupted") }]);
          // WF-33: a message the person asked to send after abandoning a pending request goes out
          // here — the turn is over, so the server will accept it (one click really sends).
          {const queued=abandonThenSend.current;if(queued?.sessionId===sessionId){
            abandonThenSend.current=null;
            // Keep the outbox until the server acknowledges delivery. A blocked
            // or disconnected send must remain a recoverable draft.
            if(send(queued.text,queued.attachments,queued.skill)===false
              && (!employeeAccess.current.active || employeeAccess.current.sessionId===sessionId))
              prefillComposer(queued.text,queued.attachments,queued.sessionId);
          }}
          break;
        case "project_delivery_notice":
          // Registration has its own recovery path; retrying the model could repeat the work.
          if (typeof d.text === "string" && d.text.trim())
            setItems((p) => [...p, { kind: "notice", tone: "warn", text: d.text, retriable: false }]);
          break;
        case "error":
          turnClock.reset();
          setItems(settleUnfinishedTools);
          flushPartialStream();
          setItems((p) => [
            ...p,
            { kind: "notice", tone: "warn",
              text: t("notice.errorPrefix", { text: d.error || t("notice.unknownError") }),
              // **F-20（2026-09-27）**：引擎在**给了人话**时会把原始异常随事件带出来
              // （`engine.py:799-803`：`payload["error"] = friendly`，且 `payload["raw"] = str(exc)`）。
              // 那句**机器原文只进折叠**（Owner 口径：机器词只准出现在详情折叠里）；盘上那条 notice
              // 没有 raw 字段（`engine.py:804` 只存那一句）⇒ 重载后不折，**不硬造**。
              detail: typeof d.raw === "string" && d.raw.trim() ? d.raw : undefined,
              retriable: true },
          ]);
          break;
        case "input_rejected":
          if (d.code === "permission_mode_rejected") {
            if (d.session_id === sessionId && modeRequest.current?.sessionId === sessionId &&
                d.request_id === modeRequest.current.id) {
              if (isPermissionMode(d.mode)) { setMode(d.mode); markModeReady(true); }
              else markModeReady(false);
              clearModeRequest();
              setModeError(d.message || t("composer.modeRejected"));
            }
            break;
          }
          if (d.code === "prompt_response_rejected") {
            if (d.session_id === sessionId) {
              const identity = readPromptIdentity(d, d.prompt_kind, sessionId);
              if (identity) clearPromptReply(identity);
              rejectedPrompt.current = identity;
              if (d.prompt_unavailable === true && identity) {
                setItems(items => items.filter(item =>
                  !isPromptItem(item) || isResolvedPrompt(item) || !samePrompt(item.prompt, identity)));
                setSessionInbox(rows => rows.filter(row =>
                  row.id !== identity.prompt_id || row.session_id !== identity.session_id));
                void refreshPending();
              } else {
                showPromptResponseError(d.message || t("notice.promptRejected"), sessionId);
              }
            }
            break;
          }
          pendingUserEchoRef.current = null;
          {const pending=pendingSubmission.current;if(pending&&typeof d.client_message_id==="string"&&pending.submission.id===d.client_message_id)failPendingSubmission(pending);}
          // WF-16: a rejection the server already named gets a human sentence; anything unnamed
          // keeps the server's own text (it is the detail), so nothing is invented or hidden.
          setItems((p) => [
            ...p,
            { kind: "notice", tone: "warn",
              text: t(workJudgmentErrorKey(d.code as string) || (({ client_message_unconfirmed: "notice.inputUnconfirmed",
                          client_message_id_invalid: "notice.inputIdInvalid",
                          client_message_id_conflict: "notice.inputIdConflict",
                          client_model_invalid: "notice.inputModelInvalid",
                          client_text_invalid: "notice.inputTextInvalid",
                          client_attachments_invalid: "notice.inputAttachmentsInvalid",
                          client_skill_invalid: "notice.inputSkillInvalid",
                          client_temporary_mode_locked: "notice.inputTemporaryModeLocked",
                          client_turn_in_flight: "notice.inputTurnInFlight",
                          client_message_type_unknown: "notice.inputTypeUnknown",
                          ws_rate_limited: "notice.inputRateLimited",
                          ws_message_invalid_json: "notice.inputWireInvalid",
                          ws_message_invalid_shape: "notice.inputWireInvalid",
                          ws_message_missing_type: "notice.inputWireInvalid" }) as Record<string, string>)[d.code as string]
                       || "notice.inputRejected") },
          ]);
          break;
        case "prompt_response_accepted": {
          const identity = readPromptIdentity(d, d.prompt_kind, sessionId);
          if (!identity) break;
          clearPromptReply(identity);
          acceptedPrompts.current.ids.add(promptKey(identity));
          inboxLoad.current++;
          const currentPlan = [...promptItemsRef.current].reverse().find((item) => item.kind === "planreq" && !item.resolved);
          if (identity.prompt_kind === "plan" && currentPlan?.kind === "planreq" && samePrompt(currentPlan.prompt, identity)) {
            const approvedMode = acceptedPlanMode(d.resolution);
            if (approvedMode) setMode(approvedMode);
          }
          setItems((items) => items.map((item) => resolvePrompt(item, identity, d.resolution)));
          setSessionInbox((items) => items.filter((item) => !(item.id === identity.prompt_id &&
            item.kind === identity.prompt_kind && item.session_id === identity.session_id)));
          if (samePrompt(rejectedPrompt.current, identity)) {
            rejectedPrompt.current = undefined;
            setPromptError(null);
          }
          break;
        }
        case "turn_done":
          setRunning(false);
          setItems(settleUnfinishedTools);
          turnClock.finish();
          refreshSessions();
          // Catch-all artifact refresh: files created via shell or on a brand-new session (whose
          // record only exists after the first save) appear once the turn completes.
          setBrowserRefreshKey((k) => k + 1);
          // Finalize a manual run after its first turn completes (mark it ok in history).
          {
            const ar = activeRunRef.current;
            if (ar && ar.sessionId === sessionId) {
              activeRunRef.current = null;
              finalizeAutomationRun(ar.taskId, ar.runId).catch(() => {});
            }
          }
          break;
      }
    };

    const session = new Session(sessionId, workspace || "", agent, {
      onEvent: handleEvent,
      onOpen: () => {
        // Wait for ready's authoritative mode before enabling task submission.
      },
      onClose: (event) => {
        if (!active || currentSessionId.current !== sessionId) return;
        turnClock.close();
        setItems(settleUnfinishedTools);
        clearTimeout(stableTimer);
        if(pendingSubmission.current?.sessionId===sessionId)failPendingSubmission(pendingSubmission.current);
        // A pre-connect intention is a retained draft, never a retryable send command.
        if(pendingPromptRef.current?.sessionId===sessionId){
          const prompt=pendingPromptRef.current;pendingPromptRef.current=null;
          prefillComposer(prompt.text,undefined,prompt.sessionId);
        }
        setConnected(false);
        if (event?.code === 1008) {
          if (accountAccess.current.ready) recheckWall();
        } else {
          probeWallOnDisconnect.current?.();
        }
        markModeReady(false);
        clearModeRequest();
        setModeError(t("composer.modeDisconnected"));
        const delay=RECONNECT_DELAYS[reconnectState.current.attempts];
        if(event?.code!==1008&&delay!==undefined){
          reconnectState.current.attempts++;setReconnecting(true);
          retryTimer=setTimeout(()=>{if(active)setModeConnectionEpoch(value=>value+1);},delay);
        }else setReconnecting(false);
      },
    });
    sessionRef.current = session;
    return () => { active = false; turnClock.close(); clearTimeout(retryTimer);clearTimeout(stableTimer);session.close(); };
    // NOTE: `workspace` is intentionally NOT a dependency. Every real workspace change
    // (pick folder, select/switch session, new session) is paired with a `sessionId`
    // change, so the socket still reconnects when it should. The one workspace-only change
    // is the `ready` handler adopting the server's provisioned Cowork scratch dir — listing
    // `workspace` here made that adoption tear down and rebuild the socket immediately after
    // first connect, dropping the user's first message (the "send twice" bug). The scratch
    // dir is deterministic from `sessionId` server-side, so skipping that reconnect is safe.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionConnectionReady, sessionId, agent, refreshSessions, modeConnectionEpoch, sessionRefreshOwner]);

  // Keep the active session's pending Inbox items fresh (answer-in-context card). Loads on session
  // change + after each turn, and re-loads when an inbox write broadcasts INBOX_CHANGED (perf §9.8:
  // WS-incremental over a fixed 4s poll; an unattended agent's new question still surfaces because
  // the server broadcasts on the same channel it parks on).
  useEffect(() => {
    if (!sessionEntryReady) return;
    let active = true;
    let unattendedLoad = 0;
    const load = () => {
      const request = ++unattendedLoad;
      const revision = unattendedContext.current.revision;
      void refreshPending();
      getUnattended(sessionId).then((value) => {
        if (active && sessionEntryReadyRef.current && request === unattendedLoad &&
            currentSessionId.current === sessionId && unattendedContext.current.revision === revision) markUnattended(value);
      }).catch(() => {});
    };
    load();
    const onInbox = () => load();
    window.addEventListener(INBOX_CHANGED, onInbox);
    return () => {
      active = false;
      inboxLoad.current++;
      window.removeEventListener(INBOX_CHANGED, onInbox);
    };
  }, [sessionEntryReady, sessionId, browserRefreshKey, markUnattended, refreshPending]);

  const send = (text: string, attachments?: Attachment[], skill?: string) => {
    if (employeeAccess.current.active && (!employeeAccess.current.memberId || !employeeAccess.current.ready || employeeAccess.current.sessionId !== sessionId)) return false;
    if (!sessionEntryReadyRef.current || !modeReadyRef.current || confirmedModeSession.current !== sessionId || modeRequest.current) {
      setModeError(t("composer.modeWait"));
      return false;
    }
    // Force-run shows exactly what the user typed: "/name rest". Must match the server's
    // `display` sidecar formula so the turn_start dedupe recognizes the local echo.
    const shown = skill ? `/${skill}${text ? ` ${text}` : ""}` : text;
    const regularWorkSession =
      rawSurface === "session" &&
      !assistantConversation &&
      !projectAssistantSurface &&
      !isProjectEmployeeSession(sessionId);
    const draftChoice = regularWorkSession ? composerDraft?.current.judgment?.choice : undefined;
    const judgmentSelection =
      workJudgment && rawSurface === "session" && !projectAssistantSurface && !isProjectEmployeeSession(sessionId)
        ? assistantConversation
          ? !workJudgment.started
            ? "auto"
            : undefined
          : draftChoice !== undefined
            ? draftChoice
            : !workJudgment.started
              ? "auto"
              : undefined
        : undefined;
    const rawProtectedList = regularWorkSession ? composerDraft?.current.judgment?.protectedAuthorizations : undefined;
    const protectedAuthorization =
      workJudgment && regularWorkSession
        ? rawProtectedList && rawProtectedList.length > 0
          ? rawProtectedList.length === 1
            ? rawProtectedList[0]
            : rawProtectedList
          : composerDraft?.current.judgment?.protectedAuthorization ?? null
        : null;
    const ephemeralEligible = regularWorkSession;
    const sendOpts =
      ephemeralEligible && (ephemeralRef.current || soulMutedRef.current)
        ? {
            ...(ephemeralRef.current ? { ephemeral: true } : {}),
            ...(soulMutedRef.current ? { soulMuted: true } : {}),
          }
        : undefined;
    const message = { text, attachments, model: composerModel, skill, judgmentSelection };
    const previous=pendingSubmission.current;
    const same=previous?.sessionId===sessionId&&JSON.stringify({...previous.submission,id:undefined})===JSON.stringify(message);
    const id=same?previous!.submission.id:crypto.randomUUID();
    const submission:UserSubmission={id,...message};
    // Send first. A socket can close after the UI's last connected render.
    // That synchronous failure must leave the composer's full draft untouched.
    try {
      if (!sessionRef.current) throw new Error("message_not_sent");
      if (sendOpts) {
        sessionRef.current.userMessage(text, attachments, composerModel, skill, id, judgmentSelection, protectedAuthorization, sendOpts);
      } else if (judgmentSelection === undefined) {
        sessionRef.current.userMessage(text, attachments, composerModel, skill, id);
      } else if (protectedAuthorization) {
        sessionRef.current.userMessage(text, attachments, composerModel, skill, id, judgmentSelection, protectedAuthorization);
      } else {
        sessionRef.current.userMessage(text, attachments, composerModel, skill, id, judgmentSelection);
      }
    }
    catch{return false;}
    if (!model && composerModel) setModel(composerModel);
    if (previous) {
      if (previous.timer) {
        clearTimeout(previous.timer);
        previous.timer = undefined;
      }
      previous.settle(false);
    }
    if (composerDraft) {
      const nextJudgment =
        composerDraft.current.judgment?.protectedAuthorization ||
        composerDraft.current.judgment?.protectedAuthorizations
          ? (() => {
              const {
                protectedAuthorization: _wiped,
                protectedAuthorizations: _wipedMany,
                ...rest
              } = composerDraft.current.judgment;
              return rest;
            })()
          : composerDraft.current.judgment;
      composerDraft.current = { ...composerDraft.current, judgment: nextJudgment, pendingSubmissionId: id };
      if (composerDraft instanceof WorkTextDraft) composerDraft.sent(sessionId, id, shown, attachments);
    }
    wipeDraftProtectedAuth(sessionId);
    const item: Extract<Item, { kind: "user" }> = { kind: "user", text: shown, attachments, ts: Date.now() / 1000, clientMessageId: id, delivery: "sending" };
    const targetSessionId = sessionId;
    const receipt = new Promise<boolean>((settle) => {
      const entry: NonNullable<typeof pendingSubmission.current> = {
        sessionId: targetSessionId,
        submission,
        item,
        settle,
      };
      entry.timer = setTimeout(() => {
        if (pendingSubmission.current !== entry) return;
        entry.timer = undefined;
        if (currentSessionId.current === targetSessionId) markSubmissionUnconfirmed(id);
        entry.settle(false);
      }, MESSAGE_ACK_TIMEOUT_MS);
      pendingSubmission.current = entry;
    });
    pendingUserEchoRef.current = { sessionId, item };
    setItems((p) => [...p.filter(value=>!(value.kind==="user"&&value.clientMessageId===id)),item]);
    followLatest(); // sending always re-engages stream-following, wherever the user had scrolled
    return receipt;
  };
  const respondToPrompt = (prompt: PromptIdentity | undefined, socket: Session | null,
    respond: (session: Session, identity: PromptIdentity) => void) => {
    try {
      if (!prompt || !socket || socket !== sessionRef.current ||
          prompt.session_id !== currentSessionId.current)
        throw new Error(t("composer.promptStale"));
      if (samePrompt(promptReply.current?.prompt, prompt)) return;
      respond(socket, prompt);
      if (prompt.prompt_kind === "approval" || prompt.prompt_kind === "question") {
        clearPromptReply();
        const timer = window.setTimeout(() => {
          clearPromptReply(prompt);
          void refreshPending();
        }, MESSAGE_ACK_TIMEOUT_MS);
        promptReply.current = { prompt, timer };
        setSubmittingPrompt(prompt);
      }
      // Only the exact server acknowledgement may remove the request.
    } catch (error) {
      rejectedPrompt.current = prompt;
      showPromptResponseError(error instanceof Error ? error.message : String(error),sessionId);
    }
  };
  // Creation is a TASK (owner decision 2026-08-07, baseline §3.1): the modal
  // collects intent + optional source, then a fresh session carries the
  // creation conversation (agent interviews via kdna_create tools).
  const startKdnaCreation = (intent: string, source: CreateSource) => {
    reading.capture();
    setCreateKdnaOpen(false);
    const src =
      source === "obsidian"
        ? t("createModal.sourceObsidian")
        : source === "feishu"
          ? t("createModal.sourceFeishuPart")
          : "";
    const targetSessionId = startNewSession();
    prefillComposer(
      intent
        ? t("createModal.taskPrefill", { intent, source: src })
        : t("createModal.taskPrefillNoIntent", { source: src }),
      undefined, targetSessionId,
    );
  };

  const prefillComposer = (text: string, attachments?: Attachment[], targetSessionId = sessionId) => {
    if (!targetSessionId) return;
    setComposerPrefill({ sessionId: targetSessionId, text, attachments, nonce: ++composerPrefillNonce.current });
  };

  // 引用 (step 5, D15): the message lands in the input box as a markdown quote, so the user can
  // see what they are building on and type underneath it. A long answer is trimmed — the point
  // is the reference, not a second copy of the document.
  const quotePrefill = (text: string) => {
    const lines = text.trim().split("\n");
    const head = lines.slice(0, QUOTE_PREFILL_MAX_LINES);
    const body = head.map((line) => `> ${line}`).join("\n");
    return lines.length > head.length ? `${body}\n> …\n\n` : `${body}\n\n`;
  };

  // 「用一份判断去开始任务」(D2 rev + Wave C2): the doorway lives in the KDNA panel and
  // built-in Reader. Prefills the conversation (and optionally pre-binds the exact
  // asset/version/judgment_ids in the composer draft when known); actual judgment use is
  // still reported by runtime receipts, and the user decides when to send.
  const startTaskWithJudgment = (
    asset: { path: string; name: string },
    options?: StartTaskJudgmentOptions,
  ) => {
    if (assistantConversation) return;
    // Only an unsent Work conversation can take a new task-level judgment.
    const reuseDraft = ordinaryWorkConversation && !hasTranscriptItems && !running && !workJudgment?.started;
    const targetSessionId = reuseDraft ? sessionId : startNewSession("cowork");
    if (options?.assetId && options?.assetVersion) {
      const targetScope = reuseDraft ? draftScope : draftScopeFor(draftStorageOwner, null);
      let bucket = composerDrafts.current.buckets.get(targetScope);
      if (!bucket) {
        bucket = new Map();
        composerDrafts.current.buckets.set(targetScope, bucket);
      }
      const draft = bucket.get(targetSessionId) ?? new WorkTextDraft();
      const entry = options.assetEntry;
      const judgmentIds = [...(options.judgmentIds || [])];
      draft.current = {
        ...draft.current,
        judgment: {
          choice: {
            asset_id: options.assetId,
            asset_version: options.assetVersion,
            judgment_ids: judgmentIds,
          },
          asset: entry?.asset_id === options.assetId && entry.version === options.assetVersion ? entry : undefined,
          assetTitle: asset.name,
          judgmentTitles: judgmentIds.length === 1 && options.focusTitle ? [options.focusTitle] : undefined,
        },
      };
      bucket.set(targetSessionId, draft);
    }
    setSurface("session");
    const promptText = options?.focusTitle
      ? t("kdnaReader.startTaskJudgmentPrompt", {
          title: asset.name,
          focus: options.focusTitle,
        })
      : t("panel.startTaskPrompt", { title: asset.name });
    prefillComposer(promptText, undefined, targetSessionId);
  };
  const prevStopSessionId = useRef(sessionId);
  useEffect(() => {
    if (prevStopSessionId.current !== sessionId) {
      prevStopSessionId.current = sessionId;
      setStoppingSessionId((cur) => (cur === "__all__" ? cur : null));
      setStopError("");
    }
  }, [sessionId]);

  useEffect(() => {
    if (!running && stoppingSessionId === sessionId) {
      setStoppingSessionId(null);
    }
  }, [running, sessionId, stoppingSessionId]);

  const otherRunningSessions = useMemo(
    () =>
      sessions.filter(
        (s) =>
          s.liveness === "working" &&
          (surface !== "session" || s.session_id !== sessionId),
      ),
    [sessions, surface, sessionId],
  );
  const disconnectedCurrentRunning = surface === "session" && running && !connected;
  const hasBrowserActivity = useMemo(
    () => items.some((it) => it.kind === "tool" && it.name.startsWith("browser_")),
    [items],
  );

  const interrupt = async (targetSessionId?: string) => {
    const sid = targetSessionId || sessionId;
    if (!sid) return;
    if (!targetSessionId && rawSurface === "employee" && !employeeSessionReady) return;
    const now = Date.now();
    // Prevent accidental rapid double-clicks within 1.5s, while allowing a forced retry after 3s.
    if (stoppingSessionId === sid && now - stopRequestedAt.current < 1500) return;
    setStoppingSessionId(sid);
    stopRequestedAt.current = now;
    setStopError("");

    const targetingCurrent = sid === currentSessionId.current;
    if (targetingCurrent) {
      sessionRef.current?.interrupt();
    }
    let failed = false;
    try {
      const res = await hardStopSession(sid);
      if (res && res.ok === false) {
        failed = true;
        setStopError(res.error || t("composer.stopFailed"));
      } else {
        refreshSessions();
      }
    } catch {
      failed = true;
      setStopError(t("composer.stopFailed"));
    } finally {
      if (failed || !targetingCurrent || !connected) {
        setStoppingSessionId((cur) => (cur === sid ? null : cur));
      }
    }
  };

  const hardStopAllNow = async () => {
    setStopError("");
    setStoppingSessionId("__all__");
    stopRequestedAt.current = Date.now();
    if (running) sessionRef.current?.interrupt();
    try {
      const res = await hardStopAll();
      if (res && res.ok === false) {
        setStopError(res.error || t("composer.stopFailed"));
      } else {
        refreshSessions();
      }
    } catch {
      setStopError(t("composer.stopFailed"));
    } finally {
      setStoppingSessionId((cur) => (cur === "__all__" ? null : cur));
    }
  };

  interruptRef.current = () => {
    if (running && sessionId) {
      void interrupt(sessionId);
    } else if (otherRunningSessions.length > 0) {
      void interrupt(otherRunningSessions[0].session_id);
    }
  };
  // WF-33 (V's `assistant-pending` run, 2026-09-25): with a request still waiting on a person, the
  // running-state button was *stop* and `Composer.submit()` returned silently — so "send this
  // message" silently acted as "abandon the pending request", and the message needed a second
  // click. This is the explicit path: ask once, then abandon and send in the same action.
  const sendWhilePending = (text: string, attachments?: Attachment[], skill?: string) => {
    if (rawSurface === "employee" && !employeeSessionReady) return false;
    setAbandonPending({ sessionId, text, attachments, skill });
    return true;
  };
  const confirmAbandonAndSend = () => {
    const queued = abandonPending;
    setAbandonPending(null);
    if (!queued || queued.sessionId !== sessionId || currentSessionId.current !== queued.sessionId) return;
    if (employeeAccess.current.active && (!employeeAccess.current.ready || employeeAccess.current.sessionId !== queued.sessionId)) return;
    abandonThenSend.current = queued;
    // WF-47 (a): remember it outside the component so a reload cannot drop it in silence.
    writeAbandonOutbox(queued);
    interrupt();
  };
  const keepPendingAbandon = () => {
    setAbandonPending(null);
    setItems((p) => [...p, { kind: "notice", tone: "info", text: t("composer.pendingKept") }]);
  };
  // WF-47 (a) fallback: if the confirmed message never got out (a reload, a closed socket), put it
  // back in the composer and say so out loud — the person must not be left with a message that was
  // neither delivered nor mentioned. The entry stays until that message is really sent.
  useEffect(() => {
    if (!sessionId) return;
    const queued = readAbandonOutbox();
    if (!queued || queued.sessionId !== sessionId) return;
    if (rawSurface === "employee" && employeeSessionId !== queued.sessionId) return;
    prefillComposer(queued.text, queued.attachments, queued.sessionId);
    setItems((p) => [...p, { kind: "notice", tone: "warn", text: t("composer.sendUnconfirmed") }]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId, rawSurface, selectedEmployeeId, employeeSessionId]);
  // …and clear it the moment that message really lands (the accepted-submission receipt).
  useEffect(() => {
    const queued = readAbandonOutbox();
    if (!queued || !acceptedSubmission || acceptedSubmission.sessionId !== queued.sessionId) return;
    if (acceptedSubmission.submission.text === queued.text) writeAbandonOutbox(null);
  }, [acceptedSubmission]);
  const retry = () => {
    if (rawSurface === "employee" && !employeeSessionReady) return;
    if (!modeReadyRef.current || confirmedModeSession.current !== sessionId || modeRequest.current) {
      setModeError(t("composer.modeWait"));
      return;
    }
    // Optimistic running: turn_start confirms; a rejected retry still ends in turn_done.
    setRunning(true);
    sessionRef.current?.retry();
  };
  const changeMode = (m: string) => {
    if (employeeAccess.current.active && (!employeeAccess.current.ready || employeeAccess.current.sessionId !== sessionId)) return;
    try {
      const socket = sessionRef.current;
      if (!socket || socket.sessionId !== sessionId || currentSessionId.current !== sessionId ||
          confirmedModeSession.current !== sessionId || !modeReadyRef.current)
        throw new Error(t("composer.modeDisconnected"));
      if (modeRequest.current) throw new Error(t("composer.modeWait"));
      const id = socket.setMode(m);
      modeRequest.current = { id, sessionId: socket.sessionId };
      setPendingMode(m);
      setModeError(null);
    } catch (error) {
      // R3 语言一致：交给人的是错误自己那句话，不要 `String(Error)` 的 `Error: ` 前缀。
      setModeError(error instanceof Error ? error.message : String(error));
    }
  };
  const changeModel = (m: string) => {
    if (employeeAccess.current.active && (!employeeAccess.current.ready || employeeAccess.current.sessionId !== sessionId)) return;
    if (running) return; // the server refuses mid-turn rebinds — don't let the header lie
    setModel(m);
    sessionRef.current?.setModel(m);
  };

  const startNewSession = (forAgent?: string) => {
    reading.capture();
    assistantNavigation.current += 1;
    supersedeTranscriptHistory();
    const target = forAgent || agent;
    setSurface("session"); // return to the conversation view if we were on a sub-view
    setItems([]);
    setUsage(emptyUsage());
    setStreaming("");
    setTodo([]);
    setRunning(false);
    setFocusTab(undefined);
    setProjectPage(null);
    // "New session" under a browsed persona switches to it (expand≠switch: the header alone
    // doesn't switch; this explicit action does).
    if (target !== agent) {
      setAgent(target);
      // Project-scoped persona (Code): never inherit the previous persona's folder — it may be
      // a scratch dir. Clearing it also blocks the connection effect, so nothing can chat
      // behind the open gate; the folder IS the project binding for this persona.
      // D1: every other persona starts orphan with no gate at all — the server creates this
      // conversation's directory and `ready` hands the path back.
      if (gatesWorkspace(target)) {
        setWorkspace(null);
        setShowGate(true);
      } else {
        setShowGate(false);
      }
    }
    // Knowledge family: a new conversation starts fresh (orphan) — clear the workspace so the
    // server provisions a NEW scratch dir for the new session id. Code keeps its repo.
    if (!gatesWorkspace(target)) setWorkspace(null);
    const id = newId();
    setSessionId(id);
    return id;
  };
  // A preparation response belongs to the navigation context in which it was requested.
  // Re-entering the same task later still invalidates the old action.
  const feedbackContextKey = `${sessionId}:${agent}:${surface}`;
  const feedbackContext = useRef({ key: feedbackContextKey });
  if (feedbackContext.current.key !== feedbackContextKey) feedbackContext.current = { key: feedbackContextKey };
  const feedbackOrigin = feedbackContext.current;
  const composeFeedback = (draft: PreparedProjectFeedback) => {
    if (feedbackContext.current !== feedbackOrigin) return false;
    const targetSessionId = startNewSession("cowork");
    prefillComposer(draft.prompt, [draft.attachment], targetSessionId);
    return true;
  };
  // Step 16 (D29): the ⌘N handler runs on window, so it needs a stable way to reach the CURRENT
  // `startNewSession` closure (which reads the current agent/workspace). Refreshed after every
  // render; the key handler itself stays registered once, with no per-render churn.
  useEffect(() => {
    newTaskRef.current = () => startNewSession();
  });
  // Inbox → session: the item carries its session's workspace/agent, so open it directly.
  // UX-026: 5s top-right toast when a SCHEDULED automation run starts (never for
  // manual Run-now — the user is already watching). Rides the app-wide /ws/events
  // stream; View run opens the run's live session.
  const [runToast, setRunToast] = useState<{
    title: string; sessionId: string; workspace: string; agent: string; time: string;
  } | null>(null);
  useEffect(() => {
    if (!accountReady) return;
    const access = accountAccess.current;
    const stop = connectEvents((msg) => {
      if (accountAccess.current !== access) return;
      if (msg.type === "automation_run_started") {
        const d = (msg.data ?? {}) as Record<string, string>;
        setRunToast({
          title: d.task_title || "Automation",
          sessionId: d.session_id || "",
          workspace: d.workspace || "",
          agent: d.agent || "cowork",
          time: new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }),
        });
        announceAutomationsChanged(); // the Scheduled band's badge is now stale
        return;
      }
      // WS-incremental data refresh (perf §9.8): a server-side write broadcast a
      // scope; every window refreshes that view immediately instead of on its next
      // fixed-interval REST poll. Re-dispatched as local events so the exact view
      // subscribes (the app owns the single /ws/events socket).
      if (msg.type === "library_changed") {
        window.dispatchEvent(new CustomEvent("coworker:library-changed"));
        return;
      }
      if (msg.type === "soul_candidates_updated") {
        const d = (msg.data ?? {}) as Record<string, unknown>;
        const nextCount = Number(d.pending_count ?? d.count ?? d.added_count ?? 0);
        if (Number.isFinite(nextCount)) {
          setSoulCandidateCount(nextCount);
        }
        window.dispatchEvent(new CustomEvent("coworker:soul-candidates-updated", { detail: msg.data }));
        return;
      }
      if (msg.type === "memory_updated") {
        window.dispatchEvent(new CustomEvent("coworker:memory-updated", { detail: msg.data }));
        return;
      }
      if (msg.type === "notes_updated") {
        window.dispatchEvent(new CustomEvent("coworker:notes-updated", { detail: msg.data }));
        return;
      }
      if (msg.type === "data_changed") {
        const scope = (msg.data ?? {}).scope;
        if (scope === "library") {
          window.dispatchEvent(new CustomEvent("coworker:library-changed"));
        } else if (scope === "sessions") {
          announceSessionsChanged();
          refreshSessions();
        } else if (scope === "inbox") {
          announceInboxChanged();
          refreshSessions(); // attention/liveness badges follow the inbox
        } else if (scope === "projects") {
          announceProjectsChanged();
          refreshSessions();
        } else if (scope === "automations") {
          announceAutomationsChanged();
        } else if (scope === "connectors") {
          announceCloudChanged();
        } else if (scope === "goals") {
          announceGoalsChanged();
        } else if (scope === "tasks") {
          // 阶段 10: the home accepted / ended / projected a dispatched task. The 派活 surface
          // re-reads; the session list refreshes too, because a task's thread is one of its rows.
          announceTasksChanged();
          refreshSessions();
        } else if (scope === "devices") {
          announceDevicesChanged();
        } else if (scope === "wall") {
          announceWallChanged(true);
        }
        return;
      }
    },({reconnected})=>{
      if(!reconnected||accountAccess.current!==access)return;
      // Startup reconciliation happened while this viewer was disconnected. Re-read
      // durable project/attempt and Inbox facts through their existing, owner-bound listeners.
      // Keep member/ordinary recovery prompts; only the host can retire a closed task's request.
      announceProjectsChanged();announceInboxChanged();announceSessionsChanged();announceDevicesChanged();
    });
    return stop;
  }, [accountReady, refreshSessions, assistant.snapshot?.context]);
  useEffect(() => {
    if (!runToast) return;
    const t = window.setTimeout(() => setRunToast(null), 5000);
    return () => window.clearTimeout(t);
  }, [runToast]);

  const openAssistantTask = (taskId: string) => {
    if (!assistant.snapshot?.authenticated || !assistant.snapshot.identity) return;
    setAssistantTaskId(taskId); setSurface("super-assistant");
  };
  const openSessionFromInbox = (sid: string, ws: string, ag: string) => selectSession(sid, ws, ag);
  /** `keepSurface`：**选中一个人**（W2 的只读指针）时，切会话**不许把这一屏（员工面）打掉**。
   *  "切走面"是 `selectSession` 给"从别处打开一条会话"定的规矩；点员工不是那种动作 —— 第 16 回合窗内实测：
   *  带指针的员工一点，`rawSurface` 被这行复位成 `"session"`，员工面（`EmployeeView` ＋ 本面自己的面板
   *  ＋ 持续交流）整屏消失，人也就不在"他那一面"上了。 */
  const selectSession = async (id: string, ws: string, ag: string, keepSurface = false, preserveSurface = false) => {
    const access = accountAccess.current;
    if (!access.ready) return;
    const readingTicket=reading.beginHistory(id);
    const historyTicket=beginTranscriptHistory(id);
    if (!keepSurface && !preserveSurface) setSurface("session");
    const employeeEpoch = keepSurface ? ++employeeHistoryEpoch.current : -1;
    if (keepSurface) {
      setEmployeeHistory({ sessionId: id, status: "loading" });
    } else setOpeningHistory({ticket:historyTicket,workspace:ws,agent:ag,status:"loading"});
    // The selected title changes immediately. Its history and derived actions must
    // start empty together, rather than temporarily borrowing the previous conversation.
    setItems([]); setUsage(emptyUsage()); setSessionInbox([]); setPromptError(null);
    setRenderedConversation(null); setHistoryOpen(false);
    reasoningRef.current = ""; setCompacting(false);
    turnKdnaRef.current=null; setTurnKdna(null); setKdnaPerTurnKnown(false);
    turnTiming.clear();
    setTodo([]);
    setStreaming("");
    setRunning(false);
    setSpaceIsRepo(false); // a resumed workspace's git-ness was never confirmed here (D11)
    if (ag) setAgent(ag);
    if (!gatesWorkspace(ag)) setShowGate(false);
    if (ws && ws !== workspace) {
      setWorkspace(ws); // switch project to the session's folder
    }
    setSessionId(id);
    const navigation = ++assistantNavigation.current;
    try {
      const messages = await getSessionMessages(id);
      if (accountAccess.current !== access || !canApplyTranscriptHistory(historyTicket) || navigation !== assistantNavigation.current || (keepSurface && employeeEpoch !== employeeHistoryEpoch.current)) return;
      if (keepSurface) setEmployeeHistory({ sessionId: id, status: "ready" });
      setOpeningHistory(current => current?.ticket === historyTicket ? null : current);
      turnTiming.clear();
      setItems(itemsFromMessages(messages, modelLabels));
      setRenderedConversation({owner:sessionRefreshOwner,sid:id});
      reading.finishHistory(readingTicket);
      setUsage(applyCachedSessionLimits(id, usageFromMessages(messages)));
    } catch {
      if (accountAccess.current !== access || !canApplyTranscriptHistory(historyTicket) || navigation !== assistantNavigation.current || (keepSurface && employeeEpoch !== employeeHistoryEpoch.current)) return;
      if (keepSurface) setEmployeeHistory({ sessionId: id, status: "failed" });
      else setOpeningHistory(current => current?.ticket === historyTicket ? {...current,status:"failed"} : current);
      if (isAssistantSession(id) && !preserveSurface) {setAssistantOpenError(true);setSurface("super-assistant");}
      else {setItems([]);setUsage(emptyUsage());}
    }
  };
  const openAssistant = async () => {
    const context = assistant.snapshot?.context;
    if (rawSurface === "employee") {
      setProjectPage(null);setAssistantTaskId(null);
      const known=context?knownAssistantConversation(context):undefined;
      if (known) {
        if (known.session_id===sessionId && renderedConversation?.sid===sessionId && renderedConversation.owner===context) {
          ++assistantNavigation.current;
          setSurface("session");
        } else await selectSession(known.session_id,known.workspace||"","cowork");
        return;
      }
      // Show the assistant's existing loading surface while resolving the conversation.
      setSurface("super-assistant");
    }
    if (!context || !assistant.snapshot?.identity) { setSurface("super-assistant"); return; }
    const navigation = ++assistantNavigation.current;
    assistantOpenRequest.current=navigation;
    setAssistantOpenError(false);
    try {
      const conversation = await openAssistantConversation(context);
      const sid = conversation.session_id;
      if (navigation !== assistantNavigation.current) return;
      await refreshSessions();
      if (navigation !== assistantNavigation.current) return;
      await selectSession(sid, conversation.workspace || "", "cowork");
    } catch {
      if (navigation !== assistantNavigation.current) return;
      setAssistantOpenError(true); setSurface("super-assistant");
    } finally {
      if (assistantOpenRequest.current===navigation) assistantOpenRequest.current=null;
    }
  };
  useEffect(() => {
    if (accountReady && !sessionRestoring && surface === "super-assistant" && assistantLanding.tab === "conversation" && !assistantTaskId && !assistantOpenError && assistantOpenRequest.current===null && assistant.snapshot?.identity && assistant.snapshot?.context) void openAssistant();
    // Route entry, not a polling loop; failures remain visible for explicit retry.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [accountReady, sessionRestoring, surface, assistant.snapshot?.context, assistant.snapshot?.identity?.id]);

  // This destination belongs to the account that completed the welcome's phone flow.
  useEffect(() => {
    if (!pendingPhoneAccount || !accountReady || sessionRestoring || !uiReady || bootFinale || onboarding || assistantNeedsName) return;
    setPendingPhoneAccount(null);
    if (!wallStatusSnapshot?.signed_in || wallAccountSubject(wallStatusSnapshot) !== pendingPhoneAccount) return;
    assistantNavigation.current += 1;
    openSettings("channels", false, { focusPhone: true });
  }, [pendingPhoneAccount, accountReady, sessionRestoring, uiReady, bootFinale, onboarding, assistantNeedsName, wallStatusSnapshot, openSettings]);

  // This doorway uses the real assistant identity; an ordinary task has no project tools.
  useEffect(() => {
    if (!accountReady || sessionRestoring || !projectAssistantSurface) return;
    setProjectAssistantTarget(null); setProjectAssistantError(false);
    setProjectSignInBusy(false); setProjectSignInError(false);
    if (!assistant.snapshot?.authenticated || !assistant.snapshot?.identity || !draftOwner) return;
    let active=true;
    const entry=wizardEntry.current, account=draftOwner, access=accountAccess.current;
    const ownsEntry=()=>active && accountAccess.current===access && wizardEntry.current===entry && wizardView.current.account===account && wizardView.current.surface==="project-assistant";
    void (async()=>{
      try {
        const conversation=await openAssistantConversation(account);
        if(!ownsEntry())return;
        await selectSession(conversation.session_id,conversation.workspace || "","cowork",false,true);
        if(ownsEntry())setProjectAssistantTarget({account,sid:conversation.session_id});
      } catch { if(ownsEntry())setProjectAssistantError(true); }
    })();
    return()=>{active=false;};
    // Each entry has one request; unrelated snapshot refreshes must not reopen history.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[accountReady,sessionRestoring,projectAssistantSurface,draftOwner,assistant.snapshot?.identity?.id,projectAssistantRetry]);

  useEffect(()=>{
    const request=projectAssistantRequest.current;
    if(!request || acceptedSubmission?.sessionId!==request.sid || acceptedSubmission.submission.id!==request.id)return;
    projectAssistantRequest.current=null;
    const draft=request.draft.current;
    if(draft.text.trim()===request.text && JSON.stringify(draft.attachments)===JSON.stringify(request.attachments))
      request.draft.current={text:"",attachments:[]};
    if(wizardView.current.account===request.account && wizardEntry.current===request.entry && wizardView.current.surface==="project-assistant" && currentSessionId.current===request.sid)setSurface("session");
  },[acceptedSubmission]);

  const switchAgent = async (name: string) => {
    const access = accountAccess.current;
    if (!access.ready) return;
    setSurface("session");
    if (name === agent) return;
    setSpaceIsRepo(false); // the new persona's space is chosen fresh (D11)
    if (!assistantConversation) rememberLastSession(agent, sessionId, workspace);
    const entryAccount=transcriptHistory.current.account;
    const entrySession=currentSessionId.current;
    const entryNavigation=assistantNavigation.current;
    const knownSessions = sessions.length ? sessions : await getSessions().catch(() => []);
    if(accountAccess.current!==access)return;
    const knownProjects = projects.length ? projects : await getRecentWorkspaces().catch(() => []);
    if(accountAccess.current!==access||entryAccount!==transcriptHistory.current.account||entrySession!==currentSessionId.current||entryNavigation!==assistantNavigation.current)return;
    const target = resumeTargetForAgent(name, knownSessions);

    reading.capture();
    setAgent(name);
    setItems([]);
    setUsage(emptyUsage());
    setStreaming("");
    setTodo([]);
    setRunning(false);

    // The live workspace is only a valid fallback for a gated persona if it came from
    // another gated persona — a knowledge persona's workspace is a scratch dir, and a
    // code-family session must never adopt one. (`agent` is still the previous persona here.)
    const inheritable = gatesWorkspace(agent) ? workspace : null;

    if (target) {
      // Code falls back to a recent folder; Cowork resumes its scratch (target.workspace) or
      // starts orphan ("" → server provisions). Chat has no workspace.
      const targetWorkspace = gatesWorkspace(name)
        ? target.workspace || fallbackWorkspace(inheritable, knownProjects)
        : needsWorkspace(name)
          ? target.workspace || ""
          : "";
      if (targetWorkspace && targetWorkspace !== workspace) {
        setWorkspace(targetWorkspace);
      } else if (!targetWorkspace) {
        setWorkspace(null); // orphan cowork: clear so the next `ready` adopts a fresh scratch
      }
      if (!gatesWorkspace(name)) setShowGate(false);
      else if (targetWorkspace) setShowGate(false);
      else setShowGate(true);
      const readingTicket=reading.beginHistory(target.sessionId);
      const historyTicket=beginTranscriptHistory(target.sessionId);
      setSessionId(target.sessionId);
      try {
        const messages = await getSessionMessages(target.sessionId);
        if(accountAccess.current!==access||!canApplyTranscriptHistory(historyTicket))return;
        turnTiming.clear();
        setItems(itemsFromMessages(messages, modelLabels));
        setRenderedConversation({owner:sessionRefreshOwner,sid:target.sessionId});
        reading.finishHistory(readingTicket);
        setUsage(applyCachedSessionLimits(target.sessionId, usageFromMessages(messages)));
      } catch {
        if(accountAccess.current!==access||!canApplyTranscriptHistory(historyTicket))return;
        setItems([]);
        setUsage(emptyUsage());
      }
      return;
    }

    const id = newId();
    const fallback = gatesWorkspace(name) ? fallbackWorkspace(inheritable, knownProjects) : "";
    if (fallback && fallback !== workspace) {
      setWorkspace(fallback);
    } else if (!fallback && needsWorkspace(name)) {
      setWorkspace(null); // orphan cowork: server provisions a fresh scratch on connect
    }
    supersedeTranscriptHistory();
    setSessionId(id);
    rememberLastSession(name, id, fallback);
    // D1: only a project-scoped persona can be gated (and only when it has no folder to bind
    // to yet). A knowledge persona opens straight into its (orphan) conversation.
    setShowGate(gatesWorkspace(name) && !fallback);
  };
  // `rememberAgent` is set when the switch itself changed the persona (D11 git-space → code):
  // the NEW session must be remembered for that agent, or the next visit would resume the
  // pre-switch one.
  const chooseWorkspace = (path: string, opts?: { rememberAgent?: string }) => {
    reading.capture();
    supersedeTranscriptHistory();
    setWorkspace(path);
    setShowGate(false);
    setGateCreate(false);
    setItems([]);
    setUsage(emptyUsage());
    setStreaming("");
    setTodo([]);
    const id = newId();
    setSessionId(id);
    if (opts?.rememberAgent) rememberLastSession(opts.rememberAgent, id, path);
    getRecentWorkspaces().then(setProjects).catch(() => {});
    return id;
  };
  // "New project" lives under a project-scoped persona's accordion. Switch to that persona, start a
  // fresh session with no folder yet, and open the gate in create mode — so the gate's
  // surface==="session" && gatesWorkspace(agent) guard passes even if the active session was Chat/Cowork.
  const newProject = (forAgent?: string) => {
    reading.capture();
    supersedeTranscriptHistory();
    const target = forAgent || agent;
    setSurface("session");
    setItems([]);
    setUsage(emptyUsage());
    setStreaming("");
    setTodo([]);
    setRunning(false);
    if (target !== agent) setAgent(target);
    setWorkspace(null);
    setSessionId(newId());
    setGateCreate(true);
    setShowGate(true);
  };
  // 立项入口（批次 2）：先用既有 `POST /v1/projects/plan` 拿草稿（**不建项目**），弹窗上让用户选
  // 「只创建（默认）／创建并运行」；确认后 `confirm` → `apply` 才落成项目对象。
  // · 用**当前会话的标题**当需求种子（没有标题就退回入口文案）。
  // · **"新任务"按钮上不出现这两个选项**（那条路只负责开会话，本函数只挂在聊天框"＋"里）。
  // · ⚠️「创建并运行 ⇒ 立刻按分工开工」**依赖后台的项目级开工路径**（今天 `app.py:1132` 只有
  //   **按任务**一条）⇒ 本批**不硬凑**：选它只记选择并把项目打开，**未过项如实报"依赖"**。
  const openPromotion = async () => {
    if (rawSurface === "employee") return;
    setPromoteChoice(DEFAULT_PROMOTION_CHOICE);
    setPromoteError("");
    setPromotePlan(undefined);
    setPromoteOpen(true);
    const seed = (sessions.find((s) => s.session_id === sessionId)?.title || "").trim();
    const res = await planProject(seed || t("projects.promoteEntry"));
    if (res.ok && res.plan) setPromotePlan(res.plan);
    else setPromoteError(res.error || "");
  };
  const confirmPromotion = async () => {
    if (!promotePlan || promoteBusy) return;
    setPromoteBusy(true);
    setPromoteError("");
    const confirmed = await confirmProjectPlan(promotePlan.id);
    if (!confirmed.ok) {
      setPromoteBusy(false);
      setPromoteError(confirmed.error || "");
      return;
    }
    const applied = await applyProjectPlan(promotePlan.id);
    setPromoteBusy(false);
    if (!applied.ok) {
      setPromoteError(applied.error || "");
      return;
    }
    setPromoteOpen(false);
    if (applied.project_id) {
      setProjectSelection({ id: applied.project_id });
      // 定稿 §四：**立项的那条会话，就是该项目的"负责人"会话** ⇒ 立项后落**这个面**（一条流），
      // 不是旧的任务详情页。
      setSurface("employee");
      // **「创建并运行」＝全队开工**（Owner Q2＝甲，2026-09-27 第 19 回合）：一次把**能开工的活**
      // 都派下去（不是先派一件）；有依赖的不硬派，前件一完成 ⇒ 被挡着的那件自动开工。
      // 「只创建」（默认）⇒ **一个字都不派**（两段式的第一段，逐字不变）。
      if (promotionRuns(promoteChoice)) void startProjectWork(applied.project_id, undefined, "all");
    }
  };
  // ⑪ 向导的"创建"：**同一条 plan→confirm→apply**（与助手建的同一个形状 ⇒ 结构一致、差别只在来源）。
  // 所有已填字段进入计划；任一步失败都保留当前向导草稿，供用户修正或重试。
  const createFromWizard = async (draft: WizardDraft) => {
    if (wizardSubmitting.current) return;
    wizardSubmitting.current = true;
    const entry = wizardEntry.current;
    const account = wizardView.current.account;
    const sameAccount = () => wizardView.current.account === account;
    const ownsDraft = () => sameAccount() && wizardEntry.current === entry;
    const reportError = (message: string) => { if (ownsDraft()) setWizardError(message); };
    setWizardBusy(true);
    setWizardError("");
    try {
      const employees = draft.employees
        .filter((employee) => employee.name.trim() || employee.duty.trim())
        .map((employee) => ({ ...employee, name: employee.name.trim(), duty: employee.duty.trim() }));
      const plan = await planProject(
        draft.goal.trim() || draft.name.trim(), draft.workspace.trim(), draft.name.trim(),
        { employees, custom_role: draft.customRole.trim() },
      );
      if (!sameAccount()) return;
      if (!plan.ok || !plan.plan) {
        reportError(plan.error || "");
        return;
      }
      const confirmed = await confirmProjectPlan(plan.plan.id);
      if (!sameAccount()) return;
      if (!confirmed.ok) {
        reportError(confirmed.error || "");
        return;
      }
      const applied = await applyProjectPlan(plan.plan.id);
      if (!sameAccount()) return;
      if (!applied.ok) {
        reportError(applied.error || "");
        return;
      }
      if (ownsDraft()) setWizardDraftVersion(value => value + 1);
      if (applied.project_id) {
        if (ownsDraft() && wizardView.current.surface === "project-create") {
          setProjectSelection({ id: applied.project_id });
          setSurface("employee");
        }
        if (wizardRuns(draft)) void startProjectWork(applied.project_id, undefined, "all");
      }
    } catch (error) {
      reportError(error instanceof Error ? error.message : String(error));
    } finally {
      wizardSubmitting.current = false;
      setWizardBusy(false);
    }
  };
  // W6（2026-09-27）：「让他开始做」＝**真的派活**，走**既有**那条链 `/v1/projects/{id}/continue`
  // （`api.ts:481 continueProject`；后端 `coworker/server/app.py:835`，无 task_id 时它按 `project.tasks[0]` 兜底）。
  // `taskId` **只从既有载荷取**：他手上那件还没开工的活（`ownTasksOf` 是唯一那份过滤：`project.tasks` 里
  // `assignee === memberId`）；一件都取不到就**不带 taskId**（后端兜底），**不造 id**。
  // 成功 ⇒ 走既有刷新路径（同一个 `getProjectDetail`）重读项目详情 ⇒ 卡上那行状态自己变（不新增任何界面元素）。
  // 失败 ⇒ 结果留在 `startWorkError` 里；**今天不渲染**（卡上还没有错误位，界面已冻结 ⇒ 见回报"停手点"）。
  const startingWork = useRef(false);
  const [startWorkError, setStartWorkError] = useState<{ projectId: string; text: string } | null>(null);
  /** **一件活的开工**（走的两条路都是既有的、一字不改）：
   *  助手建的项目（有 `assistant_origin`）走 `/v1/projects/{id}/continue`；
   *  用户自己建的项目（经 plan→confirm→apply，后端没有 `assistant_origin`）被 `/continue` 拒 ⇒
   *  退回既有那条 `POST /v1/projects/{id}/tasks/{task_id}/run`（旧详情页那颗「执行」用的同一个入口）。
   *  守卫一条没放宽：这条路自己会拦。失败 ⇒ 返回原因，由调用方**如实显示**（不静默）。 */
  const dispatchProjectTask = async (
    projectId: string, task: ProjectTaskLike | undefined, detail: ProjectDetailData | undefined,
  ): Promise<{ ok: boolean; error?: string }> => {
    const result = await continueProject(projectId, task?.id);
    if (result.ok) return { ok: true };
    // 用户自建项目被拒的那两条 reason（第 7 回合 in-process 实测逐字）：
    // `/continue` 只服务**助手建的项目**（后端要求 `project.assistant_origin` 在；用户经
    // plan→confirm→apply 建的项目没有它）⇒ 同上下文下也会被拒，`reason=assistant_project_not_queued`
    // 且任务仍 `queued`、`runs=0`（＝"谁建的"把用户自己挡在门外）。这不是不给开工，是走错了入口 ⇒
    // 换到**既有**那条：`POST /v1/projects/{id}/tasks/{task_id}/run`（旧详情页那颗「执行」用的同一个入口；
    // 顾问清单 W10 的落点本来就写着"`/continue` 或既有 dispatch 链"）。守卫一条没放宽：这条路自己会拦。
    const userOwnedRefusals = new Set(["assistant_project_not_queued", "assistant_project_unavailable"]);
    if (task && userOwnedRefusals.has(result.reason || "")) {
      const actualTask=detail?.project.tasks.find(row=>row.id===task.id);
      const followup=detail?.assistant_managed===false&&!!projectTaskFollowupOf(actualTask);
      const workspace = projectTaskRunWorkspace(actualTask,detail?.project?.workspace || "",detail?.assistant_managed);
      // 原任务保留串行开工；绑定版本的检查/返修只执行当前任务，不扩大到其余链。
      const run = await runProjectTask(projectId, task.id, workspace, !followup).catch(() => null);
      if (!run || !run.ok) return { ok: false, error: run?.error || result.error || t("assistantDesk.projectResumeFailed", { reason: "" }) };
      return { ok: true };
    }
    return { ok: false, error: result.error || t("assistantDesk.projectResumeFailed", { reason: "" }) };
  };
  /** **项目级开工**（Owner Q2＝甲，2026-09-27 第 19 回合）。
   *
   *  **依赖边**＝既有顺序（立项草稿 `stages[]` 落到项目时就是 `project.tasks` 的先后；
   *  `projectBoard.startableTasksOf` 是唯一一处推导）。**有依赖的活绝不硬派**：前件没干完就不派。
   *
   *  **两种策略，同一批原语（派活 ＋ 依赖等待）**：
   *   · `"all"`＝**全队开工**（Owner Q2＝甲，**默认**）：一轮把**能开工的活都派下去**（不是先派一件）；
   *     前件一完成 ⇒ 被挡着的那件**自动开工**（不需要人再点）。
   *   · `"relay"`＝**接力**（上一趟那套，**留着可切换**）：一轮只派**一件**——"一件一件来"的节奏；
   *     依赖照样不硬派。两者终态相同（一直推到没有能开工的活为止），差别在**每轮派的件数**。
   *
   *  **任一件被拒 ⇒ 停在那件、原因照实显示**（不静默跳过、不假装开工）。 */
  const startProjectWork = async (
    projectId: string, initial?: ProjectDetailData | undefined, strategy: StartStrategy = DEFAULT_START_STRATEGY,
  ) => {
    if (!projectId || startingWork.current) return;
    startingWork.current = true;
    setStartWorkError(null);
    // 没有现成的详情就先读一次（"并运行"那条路刚建完项目，手上还没有这个项目的载荷）。
    let detail = initial;
    if (!detail) {
      detail = await getProjectDetail(projectId).catch(() => undefined);
      if (detail) setRailBoardDetail(detail);
    }
    const dispatched = new Set<string>();
    try {
      for (;;) {
        // 这一轮**能开工的活**（前件都干完了的、还没开工的）——被依赖挡着的**不进这一批**。
        const batch = startableTasksOf(detail).filter((task) => !dispatched.has(task.id));
        if (!batch.length) return;
        for (const task of strategy === "all" ? batch : batch.slice(0, 1)) {
          dispatched.add(task.id);
          const outcome = await dispatchProjectTask(projectId, task, detail);
          if (!outcome.ok) { setStartWorkError({ projectId, text: outcome.error || "" }); return; }
          const refreshed = await getProjectDetail(projectId).catch(() => undefined);
          if (refreshed) { detail = refreshed; setRailBoardDetail(refreshed); }
        }
      }
    } finally { startingWork.current = false; }
  };
  const renameConversation = async (id: string, title: string) => {
    const res = await renameSession(id, title);
    if (res.ok) refreshSessions();
  };
  const togglePinned = async (id: string, pinned: boolean) => {
    await setSessionFlags(id, { pinned });
    refreshSessions();
  };
  const toggleArchived = async (id: string, archived: boolean) => {
    await setSessionFlags(id, { archived });
    refreshSessions();
    // Archiving the open chat: leave it and start fresh (it moves to the Archived section).
    if (archived && id === sessionId) {
      supersedeTranscriptHistory();
      setItems([]);
      setUsage(emptyUsage());
      setStreaming("");
      setTodo([]);
      setRunning(false);
      setSessionId(newId());
    }
  };
  const deleteConversation = async (id: string) => {
    const ticket = { request: ++sessionOperationRequest.current, context: sessionOperationContext.current,
      owner: sessionRefresh.current.owner, view: currentSessionId.current };
    const title = sessions.find(row => row.session_id === id)?.title || id;
    const sameContext = () => ticket.context === sessionOperationContext.current && ticket.owner === sessionRefresh.current.owner;
    const current = () => sameContext() && ticket.request === sessionOperationRequest.current && ticket.view === currentSessionId.current;
    setSessionOperationError(null);
    let res: { ok: boolean; error?: string };
    try { res = await deleteSession(id); }
    catch { res = { ok: false, error: t("shell.deleteFailed") }; }
    if (!sameContext()) return;
    if (!res.ok) {
      if (current()) setSessionOperationError({ sessionId: id, title, text: res.error || t("shell.deleteFailed") });
      return;
    }
    refreshSessions();
    // A confirmed deletion of the live target still completes after another row's request.
    if (id === currentSessionId.current) {
      supersedeTranscriptHistory();
      setItems([]);
      setUsage(emptyUsage());
      setStreaming("");
      setTodo([]);
      setRunning(false);
      setSessionId(newId());
    }
  };

  // "Run now": prepare a manual run, open its session, and auto-send the task so the agent
  // runs LIVE in the main view; finalize it in history once the first turn finishes.
  const openRunSession = (
    sessionId: string,
    ws: string,
    ag: string,
    task?: { id: string; title: string },
  ) => {
    setRunContext(task ?? null);
    setSurface("session");
    setShowGate(false);
    selectSession(sessionId, ws, ag);
  };
  const runTaskNow = async (taskId: string, title?: string) => {
    const r = await runAutomation(taskId);
    if (!r || !r.ok) return;
    pendingPromptRef.current = { sessionId: r.session_id, text: r.prompt };
    activeRunRef.current = { taskId, runId: r.run_id, sessionId: r.session_id };
    openRunSession(r.session_id, r.workspace, r.agent, { id: taskId, title: title || "" });
  };
  // 派活 (阶段 10, D36): "继续" opens the task's own thread in the ordinary conversation column —
  // ordinary task threads keep their existing session path. Runtime-owned assistant tasks use
  // the server-confirmed task read model instead. Workspace/agent ride the ordinary task row
  // (read server-side from the session index), because a task thread is
  // an internal `__task__` session and therefore not one of the rows in `sessions`.
  const openTaskSession = (task: DispatchedTask) => {
    if (task.session_navigation === "unavailable") return;
    if (task.session_navigation === "task") { openAssistantTask(task.task_id); return; }
    // Mark the thread before selecting it: the surface-fallback effect reads this ref, and a
    // task session is the one session that may open on the hidden code persona by design.
    taskThreadRef.current = task.session_id;
    selectSession(task.session_id, task.session_workspace, task.session_agent || "code");
  };

  const idle = !running && items.length === 0 && !streaming;
  // The current member/task pointer is the only source for the employee stream.
  // Re-entering a member also reloads their history; a missing pointer is not a
  // license to display or send into the previous person's conversation.
  const memberSessionRef = useRef<string>("");
  useEffect(() => {
    if (!accountReady || rawSurface !== "employee" || !projectSelection?.id || !selectedEmployeeId) {
      memberSessionRef.current = ""; return;
    }
    const key = `${projectSelection.id}:${selectedEmployeeId}:${employeeSessionId}`;
    if (memberSessionRef.current === key) return;
    memberSessionRef.current = key;
    if (!employeeSessionId) { setEmployeeHistory(null); return; }
    taskThreadRef.current = employeeSessionId;
    void selectSession(employeeSessionId, memberBinding.conversation?.workspace || employeeDetail?.project.workspace || "", memberBinding.conversation?.agent || "", true);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reload only when the selected identity changes
  }, [accountReady, rawSurface, projectSelection?.id, selectedEmployeeId, employeeSessionId]);
  // Live subagents for THIS conversation (D6 rev): the old rail said "已调用 N 次工具"; the fact
  // that actually matters is whether a subagent is still working. Derived from the transcript
  // the app already has — an in-flight BLOCKING subagent call. There is no session-scoped
  // subagent feed to quote instead, and this derivation can only under-report.
  const subagentsRunning = items.filter(
    (i) => i.kind === "tool" && i.status === "…" && i.phase === "started" && SUBAGENT_TOOL.test(i.name),
  ).length;
  /** **历史计划记录**（F-10 ①）：本会话转录里历次 `todo_write` 的只读投影——最右「计划」面读它。 */
  const planHistory = useMemo(() => planHistoryOf(items as never), [items]);

  // ── First screen (owner UI direction 2026-09-16: D1–D4) ─────────────────────────────────
  // An EMPTY conversation on a workspace-bearing persona is the product's front door: the
  // input box is the protagonist, with the mode segments above it and two quiet pickers
  // (空间 / 权限) below. Nothing here owns state of its own — the segments drive the existing
  // persona switch and the permission picker drives the existing session mode.
  const firstScreenActive = surface === "session" && !activeOpeningHistory && idle && needsWorkspace(agent) && !folderGateNeeded;
  // KDNA | WORK (owner revision 2026-09-17, spec §3 D20). The control moved OFF this screen and
  // into the rail, because a MODE is a property of the shell — the first screen is one of the
  // things a mode decides, not the place a mode is chosen. What the two modes mean is unchanged:
  // WORK is the app (the conversation you were already in) and KDNA is the judgment-asset
  // workbench (`KdnaPanel`, the surface the rail has always owned). The switch is a VIEW of
  // `surface`, so the rail and this column can never disagree and no second state exists.
  //
  // 开发/代码 is not a mode and never was one the user declares up front: it is what a SPACE that
  // is a git repository means — see `pickSpace` below. The code persona's gate is untouched.
  // `kdnaMode` is a plain boolean rather than another `surface === "kdna"` test at each use site:
  // inside the content column's ternary TS has already narrowed `surface`, and the two ends of the
  // mode have to be readable from the render tree below.
  const kdnaMode = surface === "kdna";
  const unreadSessions = useSessionUnread({
    scope: assistant.snapshot?.identity?.id || (assistant.snapshot?.authenticated === false ? "local" : null),
    owner:sessionRefreshOwner, sessions, listReady:accountReady && !sessionRestoring && sessionListOwner === sessionRefreshOwner,
    sessionId, items, scrollRef,
    visible:accountReady && !sessionRestoring && surface === "session" && !kdnaMode && !railMaximized && uiReady && !bootFinale && !booting &&
      renderedConversation?.owner === sessionRefreshOwner && renderedConversation?.sid === sessionId &&
      (rawSurface !== "employee" || employeeHistoryReady),
  });
  const kdnaScope = JSON.stringify([draftOwner, wallCheckEpoch, workspace || ""]);
  const kdnaJourney = useKdnaJourneyPreview({
    ownerId: assistant.snapshot?.authenticated ? assistant.snapshot.identity?.id || null : null,
    runtimeScope: kdnaScope,
    ready: !!assistant.snapshot && !assistant.loading && !assistant.pending,
    workspace: workspace ? baseName(workspace) : "",
  });
  const handleKdnaAssetOpened = useCallback(
    (asset: { path: string; name: string }) => {
      setKdnaRecent((value) => ({
        scope: kdnaScope,
        assets: [
          asset,
          ...(value.scope === kdnaScope ? value.assets : []).filter((a) => a.path !== asset.path),
        ].slice(0, 8),
      }));
    },
    [kdnaScope],
  );
  const handleKdnaAssetRequestHandled = useCallback((handledKey: number) => {
    setKdnaAssetRequest((prev) => (prev.key === handledKey ? { key: prev.key } : prev));
  }, []);
  const handleKdnaExternalOpenHandled = useCallback((handledKey: number) => {
    setKdnaExternalOpen((prev) => (prev.key === handledKey ? { key: prev.key, files: [] } : prev));
  }, []);
  const handleKdnaReaderJumpHandled = useCallback((handledKey: number) => {
    setKdnaReaderJump((prev) => (prev?.key === handledKey ? null : prev));
  }, []);
  useEffect(() => {
    const onCloseRecent = (event: Event) => {
      const targetPath = (event as CustomEvent<{ path?: string }>).detail?.path;
      if (!targetPath) return;
      setKdnaRecent((value) => {
        if (value.scope !== kdnaScope) return value;
        const filtered = value.assets.filter((a) => a.path !== targetPath);
        return filtered.length === value.assets.length ? value : { ...value, assets: filtered };
      });
    };
    window.addEventListener(KDNA_CLOSE_RECENT_EVENT, onCloseRecent);
    return () => window.removeEventListener(KDNA_CLOSE_RECENT_EVENT, onCloseRecent);
  }, [kdnaScope]);
  const openNotesScreen = useCallback(() => {
    setKdnaAssetRequest((value) => ({ key: value.key + 1, view: "notes", scope: kdnaScope }));
    setSurface("kdna");
  }, [kdnaScope]);
  useEffect(() => {
    setTurnReadTrace(null);
    setTurnPersonalContextTrace(null);
  }, [sessionId, draftOwner]);
  const latestTraceFromItems = useMemo(() => {
    let readTrace: ReadTrace | null = null;
    let personalContextTrace: PersonalContextTrace | null = null;
    for (let i = items.length - 1; i >= 0; i--) {
      const it = items[i];
      if (it.kind === "assistant") {
        if (!readTrace && it.readTrace) readTrace = it.readTrace;
        if (!personalContextTrace && it.personalContextTrace) {
          personalContextTrace = it.personalContextTrace;
        }
        if (readTrace && personalContextTrace) break;
      }
    }
    return { readTrace, personalContextTrace };
  }, [items]);
  useEffect(() => { if (kdnaMode) setKdnaVisited(true); }, [kdnaMode]);
  const railMode: RailMode = kdnaMode ? "kdna" : "work";
  // Clean Dual-Mode toggle: WORK -> KDNA remembers the active Work sub-surface,
  // and KDNA -> WORK restores that exact Work sub-surface (session, employee,
  // super-assistant, etc.) without clobbering conversation drafts or scroll position.
  const setRailMode = (next: RailMode) => {
    if (next === "kdna") {
      if (rawSurface !== "kdna") lastWorkRawSurfaceRef.current = rawSurface;
      setSurface("kdna");
    } else {
      const target = lastWorkRawSurfaceRef.current;
      setSurface(target && target !== "kdna" ? target : "session");
    }
  };
  // The server confirms a Git space in /v1/workspaces/open. A resumed workspace
  // without a confirmation in this app session has no repository badge.
  const [spaceIsRepo, setSpaceIsRepo] = useState(false);
  // 空间 as the user should read it: the DEFAULT space covers "no folder chosen yet" AND the
  // auto-provisioned per-conversation directory (which lives inside the base space) — printing
  // that dir's session id as if it were a project the user picked would misstate who chose it.
  // The server reports those roots as CONFIGURED ("~/.kdnawork"), while a session's workspace
  // is absolute, so compare on the trailing, home-independent part of each root. The base space
  // ITSELF counts too (step 3, 2026-09-16): a session whose space is the product's own root was
  // reading ".kdnawork" — the default space announcing itself by its folder name.
  const insideRoot = (path: string, raw: string) => {
    const root = (raw || "").trim().replace(/^~/, "").replace(/\/+$/, "");
    if (!root || !path) return false;
    if (path === root || path.endsWith(root)) return true;
    return path.includes(root.endsWith("/") ? root : `${root}/`);
  };
  const inDefaultSpace =
    !workspace || insideRoot(workspace, baseSpace) || insideRoot(workspace, scratchBase);
  const spaceLabel = inDefaultSpace ? t("access.baseSpace") : baseName(workspace as string);
  // D4: adopting a space rides the EXISTING path — validate through the server
  // (openWorkspace), then chooseWorkspace, exactly as the folder gate does. Returns a message
  // for the popover instead of throwing, because a stale recent is a normal outcome here.
  const pickSpace = async (path: string): Promise<string | null> => {
    const access = accountAccess.current;
    const origin = currentSessionId.current;
    const isCurrent = () => access.ready && accountAccess.current === access && currentSessionId.current === origin;
    if (!isCurrent()) return null;
    try {
      const res = await openWorkspace(path.trim(), false);
      if (!isCurrent()) return null;
      if (!res.ok) return res.error || t("access.gateError");
      const isRepository = Boolean(res.git_branch);
      // The sidecar returns a canonical path. Reselecting it keeps the current
      // session's unsent draft and permissions unless the persona needs to change.
      if (res.path === workspace && (!isRepository || agent === "code")) {
        setSpaceIsRepo(isRepository);
        if (res.command_trust?.required) setWorkspaceTrustRequest(res.command_trust);
        return null;
      }
      if (!isRepository) {
        setSpaceIsRepo(false);
        chooseWorkspace(res.path);
        return null;
      }

      // Opening Git can use Code for this session before the user configures it.
      // An explicit disable still keeps the selected folder, under the current role.
      const roster = personas ?? (await getPersonas().catch(() => []));
      if (!isCurrent()) return null;
      const code = roster.find(persona => persona.id === "code");
      let nextAgent = "code";
      if (code && !code.enabled && code.enabled_explicit !== false) {
        nextAgent = agent === "code" ? "cowork" : agent;
      }
      if (!code && !surfaces.code) {
        setSurfaces(previous => ({ ...previous, code: true }));
        void saveSurfaces({ code: true }).then(result => {
          if (accountAccess.current === access && result?.surfaces) setSurfaces(result.surfaces);
        }).catch(() => {});
      }
      if (nextAgent !== agent) {
        rememberLastSession(agent, sessionId, workspace);
        setSurface("session");
        setAgent(nextAgent);
      }
      setSpaceIsRepo(true);
      const id = chooseWorkspace(res.path, { rememberAgent: nextAgent });
      if (nextAgent === "code") repositorySessionRef.current = id;
      return null;
    } catch (error) {
      return String(error);
    }
  };
  const liveStreamMode = streamMode(streaming, items, running, assistantConversation);
  const pendingApproval = [...items].reverse().find((i) => i.kind === "approval" && !i.resolved);
  const pendingDirReq = [...items].reverse().find((i) => i.kind === "dirreq" && !i.resolved);
  const pendingPlan = [...items].reverse().find((i) => i.kind === "planreq" && !i.resolved);
  const pendingQuestion = [...items].reverse().find((i) => i.kind === "question" && !isResolvedPrompt(i));
  const restoredPending=sessionInbox.find(item=>item.session_id===sessionId&&item.state==="pending");
  const restoredPendingKind=({question:"question",plan:"planreq",directory:"dirreq",approval:"approval"} as Record<string,AssistantPending>)[restoredPending?.kind||""];
  const assistantPending: AssistantPending = unattended ? restoredPendingKind : pendingPlan ? "planreq"
    : pendingDirReq ? "dirreq" : pendingApproval ? "approval" : pendingQuestion ? "question" : restoredPendingKind;
  // Capture the socket and the displayed item in this render, never look up a newer prompt on click.
  const promptSession = sessionRef.current;
  // Step 13 (D24, 2026-09-17). The head no longer carries a facts SUBTITLE. Audit first, then
  // delete — this project's rule is that a fact may not lose its ONLY home:
  //   · the MODEL was the line's first half. It keeps a standing home in the composer's model
  //     picker (bottom right of the box), which is on screen for every state of a conversation and
  //     is also the control that changes it. HONEST CORRECTION to the owner's own note ("消息动作行
  //     也有"): that is WorkBuddy's message action row, not ours — this build's answer action row
  //     carries 复制 / 记住 / 引用 + the timestamp only (src/components/Transcript.tsx). So the model
  //     goes from TWO homes in the chrome to ONE, not to zero; adding it to the message row the way
  //     WorkBuddy does is a separate change and is NOT part of this step.
  //   · the WORKSPACE FOLDER was appended only for project-scoped personas (`family === "code"`).
  //     Those are a strict subset of the ones that carry a space (`needs_workspace` is true for
  //     code, cowork and ops; `isProjectScoped` only for code), and the composer's own 空间 chip
  //     renders exactly `baseName(workspace)` for a non-default space — the same string from the
  //     same helper. The right rail's 概览 states the space a second time. Nothing lost.
  // The owner's reason is the second half of this decision: "WorkBuddy 顶部就是一行加粗的会话名…
  // 没有副行" — two stacked lines made the head read low and heavy for a title that is one line of
  // text. A one-line head is also what makes the axis contract in `styles.css` exact instead of a
  // compromise between two lines.
  const hasHistory = items.length > 0;
  const activeInfo = sessions.find((s) => s.session_id === sessionId);
  const activeTitle = displaySessionTitle(activeInfo?.title, t);

  const desktop = isTauri();
  // Dev-only: `?overlay=1` simulates the desktop overlay layout in the browser (adds the
  // tauri-overlay class + draws fake traffic lights at the real position) so the top-left can be
  // tuned in the preview without a DMG build. Never active in the real app (isTauri() short-circuits).
  const simOverlay = !desktop && new URLSearchParams(window.location.search).has("overlay");
  // Overlay layout is macOS-ONLY: Windows/Linux keep the native title bar, so the mac
  // compensations (traffic-light insets, lowered top strips) must not apply there —
  // they rendered as misalignments under Windows' native bar (caught 2026-07-21).
  const overlay = (desktop && platformOS() === "macos") || simOverlay;
  const beginWindowDrag = (event: PointerEvent) => {
    if (!desktop || event.button !== 0) return;
    startWindowDrag();
  };

  if (wallGate && !wallChecking && !wallUnavailable) {
    const canSkipLocal = !(wallStatusSnapshot?.wall_required ?? wallStatusSnapshot?.enabled);
    return <LoginWall
      key={wallCheckEpoch}
      cloudSignInEnabled={wallStatusSnapshot?.cloud_signin_enabled}
      phonePairingEnabled={productCapabilities.companion_edge.state !== "disabled"}
      onSkipLocal={canSkipLocal ? () => {
        dismissWelcome();
        wallIdentity.current = "local:default";
        confirmDraftOwner("local:default");
        wallStatusRequest.current += 1;
        setWallGate(null);
        setWallChecking(false);
      } : undefined}
      onRescueEntered={() => {
        if (resumeWallEntry.current) {
          clearAccountState();
          setAssistantContext();
        }
      }}
      onEntered={(status, destination) => {
        if (status?.signed_in !== true || typeof status.enabled !== "boolean" || status.vault_unavailable) return;
        const identity = wallAccountSubject(status);
        if (wallIdentity.current && !identity) return;
        if (destination === "phone" && identity) setPendingPhoneAccount(identity);
        const wallRequired = Boolean(status.wall_required ?? status.enabled);
        const fromLocal = !wallRequired && wallIdentity.current === "local:default";
        if (identity && wallIdentity.current && identity !== wallIdentity.current && !fromLocal) {
          setComposerTextDraftOwner(identity);
          announceWallChanged();
          return;
        }
        dismissWelcome();
        wallIdentity.current = identity;
        if (identity && !confirmDraftOwner(identity)) return;
        wallStatusRequest.current += 1;
        setWallStatusSnapshot(status);
        // The wall has just obtained authoritative sidecar status for this account.
        setWallGate(null);
        setWallChecking(false);
      }}
    />;
  }

  if (bootError || wallUnavailable || (wallReady && needsFreshContext && !assistant.loading && !assistant.pending)) {
    /* **F-20 口径（2026-09-27 第 40 回合）**：可见那一行是**产品自己的话**（`panel.connectFailed`），
       失败**原话**（浏览器的 `Load failed`／`Failed to fetch`、或服务端协议那句）进**「原始」折叠**
       ——机器词只准出现在折叠里；恢复动作＝下面那颗「刷新」（重跑一次有界的健康重试）。
       **折叠必须留在 `role="alert"` 之内**：R3 的既有验收（"保留错误原话"）读的正是
       `alert.textContent`，而 `textContent` 含折叠里的文字 ⇒ R3 那条逐字不动、仍然通过。 */
    return <div className={"app boot-splash" + (overlay ? " tauri-overlay" : "")}>
      <div role="alert" data-testid="boot-error">
        <p>{t("panel.connectFailed")}</p>
        {bootError && <details className="boot-error-raw" data-testid="boot-error-raw">
          <summary>{t("transcript.raw")}</summary>
          <p>{bootError}</p>
        </details>}
        <button className="btn" type="button" onClick={() => {
          if (bootError) {
            setBootAttempt((value) => value + 1);
          } else {
            recheckWall();
          }
        }}>
          {t("common.refresh")}
        </button>
      </div>
    </div>;
  }

  if (booting || wallChecking || sessionRestoring || !uiReady || bootFinale) {
    return (
      <div className={"app boot-splash" + (overlay ? " tauri-overlay" : "")}>
        {/* overlay (not desktop): ?overlay=1 previews the splash's top-left in the browser
            too — the wordmark/traffic-light alignment is exactly what it exists to tune. */}
        {overlay && (
          <div className="titlebar-drag" data-tauri-drag-region>
            <span className="titlebar-brand brand-wordmark">
              <Icon name="logo" size={13} className="mark" /> kdna work
            </span>
          </div>
        )}
        {simOverlay && (
          <div className="sim-traffic-lights" aria-hidden="true">
            <span /><span /><span />
          </div>
        )}
        {/* The KDNAWORK judgment mark, animated (brand/PARAMETERS.md): working loop while
            the sidecar boots, then the yellow-ring finale once the UI is ready. */}
        <div className="boot-mark">
          <BrandMark
            size={112}
            mode={bootFinale ? "finish" : "working"}
            onComplete={() => setBootFinale(false)}
          />
        </div>
        <div className="boot-text">
          {resumedExisting ? t("app.restoring") : t("app.starting")}
        </div>
        <span className="beta-tag">BETA</span>
      </div>
    );
  }

  // First-run onboarding: ONE continuous 3-step flow (Step 0 Name -> Step 1 Model -> Step 2 Workspace)
  // so naming the Super Assistant flows straight into model setup with zero boot-splash flash.
  if (accountReady && onboarding) {
    const homeMatch = baseSpace?.match(/^(\/Users\/[^/]+|\/home\/[^/]+)/);
    const suggestedWs = workspace || (homeMatch ? `${homeMatch[1]}/Documents/KDNA Work` : "");
    return (
      <Onboarding
        needsName={assistantNeedsName}
        assistantName={assistant.snapshot?.identity?.name || ""}
        onSaveAssistantName={assistant.save}
        defaultWorkspace={suggestedWs}
        onWorkspaceSelected={(path) => {
          setWorkspace(path);
          getRecentWorkspaces().then(setProjects).catch(() => {});
        }}
        onDone={(next) => {
          setOnboarding(false);
          void loadSettings().then((nextSettings) => {
            if (nextSettings?.model_ready === true && nextSettings.model) {
              setModel(nextSettings.model);
            } else {
              getHealth().then((h) => setModel(h.model)).catch(() => {});
            }
          });
          void assistantModelSetup.refresh();
          if (next === "gallery") {
            openSettings("personas");
          } else if (next === "automations") {
            setSurface("scheduled");
          } else if (next === "work") {
            startNewSession();
            setTimeout(openSpace, 80);
          } else if (next === "super-assistant") {
            setSurface("super-assistant");
            void openAssistant();
          }
        }}
      />
    );
  }

  // Post-onboarding naming fallback (e.g. an already-onboarded workspace switching to a new account
  // whose Super Assistant has not been named yet).
  if (accountReady && assistantNeedsName) {
    return (
      <SuperAssistantNaming
        showProgress={false}
        onSave={assistant.save}
        onDone={() => {
          setBootFinale(false);
          setSurface("super-assistant");
        }}
      />
    );
  }

  const responseSlot = (
                <>
                {sessionEntryReady && promptError && <div ref={promptErrorRef} role="alert" tabIndex={-1} data-testid="prompt-response-error">
                  <p>{promptError}</p>
                  <button className="btn" onClick={() => void refreshPending(true)}>{t("common.refresh")}</button>
                </div>}
                {
                // Live inline cards are for ATTENDED sessions only; when Unattended the prompt is
                // parked in the Inbox and surfaced via the answer-in-context card below.
                !unattended && pendingPlan?.kind === "planreq" ? (
                  <PlanCard key={promptKey(pendingPlan.prompt)} item={pendingPlan}
                    onRespond={(approved, mode, feedback) => respondToPrompt(pendingPlan.prompt, promptSession,
                      (socket, identity) => socket.respondPlan(approved, mode, feedback, identity))} />
                ) : !unattended && pendingDirReq?.kind === "dirreq" ? (
                  <DirectoryRequestCard key={promptKey(pendingDirReq.prompt)} item={pendingDirReq}
                    onRespond={(granted, path, writable) => respondToPrompt(pendingDirReq.prompt, promptSession,
                      (socket, identity) => socket.respondDirectory(granted, path, writable, identity))} />
                ) : !unattended && pendingApproval?.kind === "approval" ? (
                  <ApprovalCard key={promptKey(pendingApproval.prompt)} item={pendingApproval}
                    submitting={!!pendingApproval.prompt && samePrompt(submittingPrompt, pendingApproval.prompt)}
                    onChooseJudgment={target=>
                      respondToPrompt(pendingApproval.prompt,promptSession,(socket,identity)=>{
                        socket.approve("deny",identity);
                        openJudgmentTarget(target);
                      })}
                    onApprove={(decision) => respondToPrompt(pendingApproval.prompt, promptSession,
                      (socket, identity) => socket.approve(decision, identity))} runTask={runContext} compact />
                ) : !unattended && pendingQuestion?.kind === "question" ? (
                  // Live ask_user in an attended session — answer inline (reuses the Inbox card UI).
                  <InboxItemCard
                    key={promptKey(pendingQuestion.prompt)}
                    submitting={!!pendingQuestion.prompt && samePrompt(submittingPrompt, pendingQuestion.prompt)}
                    item={{
                      id: pendingQuestion.prompt?.prompt_id || "",
                      session_id: sessionId,
                      kind: "question",
                      title: pendingQuestion.question,
                      body: "",
                      state: "pending",
                      resolution: null,
                      inbox: "default",
                      created_at: "",
                      resolved_at: null,
                      options: pendingQuestion.options,
                      allow_text: pendingQuestion.allow_text,
                      multi: pendingQuestion.multi,
                      header: pendingQuestion.header,
                      questions: pendingQuestion.questions,
                    }}
                    onResolve={(_id, answer) => respondToPrompt(pendingQuestion.prompt, promptSession,
                      (socket, identity) => socket.respondQuestion(answer, identity))}
                    compact
                  />
                ) : sessionInbox[0] ? (
                  // Unattended session blocked on an Inbox item — answer it in context.
                  <InboxItemCard key={`${sessionInbox[0].session_id}:${sessionInbox[0].kind}:${sessionInbox[0].id}`}
                    item={sessionInbox[0]} onResolve={(_id, resolution) => resolveSessionInbox(sessionInbox[0], resolution)} compact
                    onChooseJudgment={async target => {
                      if (await resolveSessionInbox(sessionInbox[0], "deny")) openJudgmentTarget(target);
                    }}
                    chip={sessionInbox[0].assistant_project && <button className="inbox-session-chip" onClick={() => {const p=sessionInbox[0].assistant_project!;setProjectSelection({id:p.project_id,taskId:p.task_id});setSurface("employee");}}>{sessionInbox[0].assistant_project.project_title} · {sessionInbox[0].assistant_project.member_name}</button>} />
                ) : undefined
                }
                </>
  );
  const assistantQuestionOpen = assistantConversation && sessionEntryReady &&
    ((!unattended && !!pendingQuestion && !pendingPlan && !pendingDirReq && !pendingApproval) ||
      ((!pendingQuestion || unattended) && sessionInbox[0]?.kind === "question"));
  const assistantPendingCount = new Set([...sessionInbox.map(item=>item.id), ...[pendingPlan, pendingDirReq, pendingApproval, pendingQuestion].flatMap(item=>item && isPromptItem(item) && item.prompt ? [item.prompt.prompt_id] : [])]).size;
  // Role identity changes content and access, never the shared input or browsing layout.
  // 面值 → 门槛输入：**只有同一个 `objectViewOf()` 判**（渲染处只消费）。
  const composerSurface: ComposerSurface = rawSurface === "employee" ? "employee" : "ordinary";
  const objectView = objectViewOf(composerSurface);   // **唯一门槛**（普通会话恒 false ⇒ 零差异）
  /** Whether this shared conversation presents a project employee. */
  const employeeSurface = composerSurface === "employee";
  const hasCurrentResponse = sessionEntryReady && (!employeeSurface || employeeSessionReady) &&
    !!(promptError || (!unattended && (pendingPlan || pendingDirReq || pendingApproval || pendingQuestion)) || sessionInbox.length);
  const focusResponses = () => {
    if (currentSessionId.current !== sessionId ||
        (employeeAccess.current.active && employeeAccess.current.sessionId !== employeeSessionId)) return;
    const target = document.getElementById("conversation-responses");
    if (!target?.getClientRects().length || target.closest("[inert]")) return;
    target.focus({preventScroll: true});
  };
  /** 员工面的标题＝**这个人**（题目里说"员工页面跟会话页面一样，顶部是标题"）。
   *  没有选中人（点的是项目本身）时退回项目名；两样都没有才用中性占位，不编名字。 */
  const employeeTitle = employeeSurface
    ? (selectedEmployee?.name
        || employeeDetail?.project?.title
        || t("employeeView.unnamed"))
    : "";
  const signInForProject=async()=>{
    if(projectSignInBusy)return;
    const account=draftOwner,entry=wizardEntry.current;
    const ownsEntry=()=>wizardView.current.account===account && wizardEntry.current===entry && wizardView.current.surface==="project-assistant";
    setProjectSignInBusy(true);setProjectSignInError(false);
    try {
      const status=await wallStatus();
      if(!ownsEntry())return;
      // The launch wall is compulsory only when the real account service is enabled.
      // A preview without that service must keep its page, Back action and unsent input.
      if(status?.enabled!==true || status.vault_unavailable){setProjectSignInError(true);return;}
      projectAssistantLoginDraft.current={...projectAssistantDraft.current.draft.current,attachments:[...projectAssistantDraft.current.draft.current.attachments]};
      setWallGate(true);
    } catch {if(ownsEntry())setProjectSignInError(true);}
    finally {if(ownsEntry())setProjectSignInBusy(false);}
  };
  const sendProjectRequest=(text:string,attachments:Attachment[]=[])=>{
    if(!projectAssistantReady || running || assistantPendingCount || activeOpeningHistory)return false;
    const receipt=send(t("projects.creationAssistantRequest",{request:text}),attachments);
    const pending=pendingSubmission.current;
    if(receipt && pending?.sessionId===sessionId)projectAssistantRequest.current={id:pending.submission.id,account:draftOwner,sid:sessionId,entry:wizardEntry.current,draft:projectAssistantDraft.current.draft,text,attachments};
    return receipt;
  };
  const projectRequest=projectAssistantRequest.current;
  const projectRequestReceipt=projectRequest && projectRequest.account===draftOwner && acceptedSubmission?.sessionId===projectRequest.sid && acceptedSubmission.submission.id===projectRequest.id
    ? {...acceptedSubmission.submission,text:projectRequest.text} : undefined;
  // One shared Composer contract, including the project requirement doorway.
  const composerSlotKey = projectAssistantSurface ? `project-assistant:${draftOwner}`
    : employeeSurface ? employeeDraftKey : composerKey(assistantConversation, draftOwner, draftScope, sessionId);
  const restoredDraftRevision = composerDraft instanceof WorkTextDraft ? composerDraft.revision : 0;
  const regularWorkSessionSurface =
    rawSurface === "session" &&
    !assistantConversation &&
    !projectAssistantSurface &&
    !employeeSurface;
  const canChooseTemporary = regularWorkSessionSurface && firstScreenActive && !running;
  const compactWorkTurn = regularWorkSessionSurface && (running || !!assistantPending);
  const lastConversationItem = items[items.length - 1];
  const showingLiveWorkAnswer = compactWorkTurn && !assistantPending && (liveStreamMode === "answer" ||
    (lastConversationItem?.kind === "assistant" && lastConversationItem.hasToolCalls === false && !!lastConversationItem.text.trim()));
  const waitingForWorkStart = !running && lastConversationItem?.kind === "user" && lastConversationItem.delivery === "sending";
  const workOverview = regularWorkSessionSurface &&
    (compactWorkTurn || waitingForWorkStart || subagentsRunning > 0) ? (
      <ConversationProgress key={`${sessionId}:${turnStartedAt ?? "restored"}`}
        items={items} pending={assistantPending} compacting={compacting} waitingForStart={waitingForWorkStart}
        showActivity={!showingLiveWorkAnswer}
        streaming={liveStreamMode === "hold" ? "" : streaming} todo={running ? todo : []} running={running}
        subagents={subagentsRunning} startedAt={turnStartedAt} connected={connected}
        replySessionId={replyArtifactSession || undefined} onOpenBrowser={() => focusRailTab("browser")}
        readTrace={liveReadTrace} personalContextTrace={livePersonalContextTrace} onOpenCitation={openCitationInReader}
        onOpenSoulTopic={openSoulScreen} soulMuted={soulMuted} onToggleSoulMuted={toggleSoulMuted} />
    ) : undefined;
  const autoJudgmentTrace = workJudgment?.started && liveReadTrace?.mode === "auto" ? liveReadTrace : undefined;
  const showAutoJudgmentTrace = !!autoJudgmentTrace && !workJudgment?.receipt;
  const currentStopInConversation = surface === "session" && (railHidden || !railMaximized) && running &&
    (!employeeSurface || (employeeSessionReady && !managedEmployee));
  const currentStopInStrip = !!sessionId && running && !currentStopInConversation;
  const stripSessions = currentStopInStrip ? otherRunningSessions.filter(row => row.session_id !== sessionId) : otherRunningSessions;
  const stripStopTarget = currentStopInStrip ? sessionId : stripSessions[0]?.session_id;
  const stripStopBusy = !!stripStopTarget && (stoppingSessionId === stripStopTarget || stoppingSessionId === "__all__");
  const stripRunningCount = stripSessions.length + (currentStopInStrip ? 1 : 0);
  const composerNode = (
            <Composer
              key={JSON.stringify([composerSlotKey, restoredDraftRevision])}
              draftIdentity={projectAssistantSurface?`project-assistant:${draftOwner}`:employeeSurface?employeeDraftKey:undefined}
              retainedDraft={composerDraft}
              dictationOwner={projectAssistantSurface?"":dictationOwner}
              onDictationStart={()=>{if(composerDraft)voiceDrafts.current.set(dictationOwner,{draft:composerDraft,workspace:workspace||"",agent,project:employeeSurface?projectSelection:null});}}
              canReturnToDictation={owner=>owner===VOICE_TEST_OWNER || !!(voiceConversation(owner,draftOwner) && (voiceDrafts.current.has(owner)||sessions.some(row=>row.session_id===voiceConversation(owner,draftOwner))))}
              onReturnToDictation={owner=>{
                if(owner===VOICE_TEST_OWNER){openSettings("voice");return;}
                const id=voiceConversation(owner,draftOwner);if(!id)return;
                const origin=voiceDrafts.current.get(owner), saved=sessions.find(row=>row.session_id===id);
                if(!origin&&!saved)return;
                if(origin?.project){setProjectSelection(origin.project);setSurface("employee");}
                const targetWorkspace=origin?.workspace||saved?.workspace||"";
                if(!targetWorkspace)setWorkspace(null);
                void selectSession(id,targetWorkspace,origin?.agent||saved?.agent||"cowork",!!origin?.project);
              }}
              /* Assistant configuration has a dedicated header entry; employees retain full controls. */
              minimal={projectAssistantSurface || (assistantConversation && !employeeSurface)}
              settingsTarget={!projectAssistantSurface && assistantConversation?assistantSettingsTarget:null} settingsActive={assistantSettingsActive}
              mode={mode}
              model={composerModel}
              models={models}
              modelLabels={modelLabels}
              running={!projectAssistantSurface && (!employeeSurface || employeeSessionReady) && running}
              stopping={!projectAssistantSurface && (stoppingSessionId === (employeeSurface ? employeeSessionId : sessionId) || stoppingSessionId === "__all__")}
              connected={connected && (!employeeSurface || employeeSessionReady) && (!projectAssistantSurface || (projectAssistantReady && !activeOpeningHistory && !running && !assistantPendingCount))}
              modelReady={modelReady}
              onConnectModel={openModelSetup}
              onConfigureVoiceInput={() => {if(assistantConversation && assistantModelSetup.beginSettings({})){setSettingsTab("voice");setSurface("settings");}else openSettings("voice");}}
              onSend={projectAssistantSurface?sendProjectRequest:send}
              pendingPrompt={projectAssistantSurface?0:assistantPendingCount}
              onSendWhilePending={projectAssistantSurface?undefined:sendWhilePending}
              acceptedSubmission={projectAssistantSurface?projectRequestReceipt:acceptedSubmission?.sessionId===(employeeSurface?employeeSessionId:sessionId)?acceptedSubmission.submission:undefined}
              retainTextUntilAccepted={projectAssistantSurface}
              onInterrupt={() => void interrupt()}
              onModeChange={changeMode}
              configurationDisabled={projectAssistantSurface || (employeeSurface && !employeeSessionReady)}
              modeReady={modeReady && confirmedModeSession.current === sessionId && (!employeeSurface || employeeSessionReady)}
              /* Role-specific connection status and the ordinary status share the input area. */
              modeStatusVisible={surface === "session" && !kdnaMode && !projectAssistantSurface && !employeeSurface && sessionConnectionReady && !assistantConversation}
              modePending={!!pendingMode}
              modeError={modeError}
              onModeReconnect={() => {reconnectState.current.attempts=0;setModeConnectionEpoch((value) => value + 1);}}
              onModelChange={changeModel}
              sessionId={projectAssistantSurface?undefined:employeeSurface?employeeSessionId:sessionId}
              workspace={needsWorkspace(agent) ? workspace || "" : undefined}
              unattended={unattended}
              onUnattendedChange={!projectAssistantSurface && !assistantConversation && agent !== "chat" && (!employeeSurface || employeeSessionReady) ? toggleUnattended : undefined}
              prefill={projectAssistantSurface?undefined:composerPrefill}
              onPrefillConsumed={consumeComposerPrefill}
              onPromoteToProject={!projectAssistantSurface && !assistantConversation && !employeeSurface && !!sessionId ? openPromotion : undefined}
              resetKey={projectAssistantSurface?`project-assistant:${draftOwner}`:employeeSurface?employeeDraftKey:sessionId}
              usage={usage}
              contextWindow={modelContextWindows[composerModel]}
              contextBar={contextBar}
              firstScreen={firstScreenActive && !assistantConversation && !employeeSurface ? { spaceLabel, onPickSpace: pickSpace } : undefined}
              // D6 rev: 空间 stays under the box for the whole session — the side panel no
              // longer repeats it. `repo` marks a space the server confirmed as a git
              // repository (D11), which is also why the session runs in the code form.
              space={
                projectAssistantSurface ? undefined : employeeSurface
                  ? { label: employeeDetail?.project.workspace?.split("/").filter(Boolean).pop() || t("employeeView.loading") }
                  : needsWorkspace(agent) ? { label: spaceLabel, repo: spaceIsRepo, onPick: pickSpace } : undefined
              }
              // Step 4 (D13) moved the @ 引用材料 / 调用工具 hints into the placeholder — that
              // composition lives in Composer, next to the footer it emptied, because only the
              // Composer knows whether this surface is the first screen.
              prominentVoice={!projectAssistantSurface && assistantConversation}
              placeholder={
                /* The employee input names its actual recipient. */
                projectAssistantSurface ? t("projects.creationAssistantPlaceholder") : employeeSurface
                  ? selectedEmployee
                    ? t("assistantDesk.placeholder", { name: selectedEmployee.name || t("employeeView.unnamed") })
                    : t(!employeeDetail ? employeeDetailFailed ? "projectDetail.loadFailed" : "common.loading"
                      : employeeDetail.members.length ? "employeeView.memberUnavailable" : "projects.noMembers")
                  : assistantConversation ? t("assistantDesk.placeholder", {name:assistant.snapshot?.identity?.name}) : agent === "code"
                  ? t("composer.placeholderCode")
                  : agent === "chat"
                    ? t("composer.placeholderChat")
                    : t("composer.placeholder")
              }
            />
  );

  return (
    <div
      // The active persona/surface as data (D11): "a git-repo space takes the code form" is a
      // real state change, and both the tests and the visual harness need to read it off the
      // real DOM rather than infer it from copy.
      data-agent={agent}
      data-surface={surface}
      // 员工界面／对象视图的**根级可核锚点**（普通会话恒 "0" ⇒ 零差异）：窗里"点项目之后首屏对不对"
      // 不必靠猜右栏，直接读这一个属性。
      data-object-view={objectView ? "1" : "0"}
      // The ACTIVE conversation's id, as data, for the same reason as data-agent/data-surface
      // above: the rail's mode switch promises the user comes back to the SAME conversation, and
      // a gate has to be able to prove identity rather than argue from look-alike copy.
      data-session={sessionId}
      data-testid="app-root"
      className={
        "app" +
        (overlay ? " tauri-overlay" : "") +
        (navCollapsed ? " nav-collapsed" : "") +
        (navCollapsed && (navPeek || (!kdnaMode && sessionOperationError)) ? " nav-peek" : "")
      }
    >
      {/* Dev-only fake traffic lights so ?overlay=1 previews the real desktop top-left. */}
      {simOverlay && (
        <div className="sim-traffic-lights" aria-hidden="true">
          <span /><span /><span />
        </div>
      )}
      {/* Auto-update banner (A1) — appears when this channel's feed has a newer
          build; hidden when up to date or dismissed. */}
      <UpdateBanner />
      {/* UX-026: automation-start toast — quiet panel, neutral dot/drain, accent only
          on the action (rev 2); auto-dismisses with the 5s drain bar. */}
      {runToast && (
        <div
          className="fixed top-3 right-3 z-[45] w-[290px] bg-panel border border-line rounded-tokmd shadow-e3 px-3.5 pt-3 pb-2.5"
          data-testid="automation-toast"
        >
          <div className="flex items-center gap-2 text-caption font-semibold">
            <span className="w-[7px] h-[7px] rounded-full bg-faint toast-pulse" />
            {t("app.automationStarted")}
          </div>
          <div className="text-caption text-muted mt-0.5 ml-[15px] truncate">
            {t("app.automationRunMeta", { title: runToast.title, time: runToast.time })}
          </div>
          <div className="flex items-center justify-between ml-[15px] mt-1.5">
            <button
              className="text-caption text-accent font-medium"
              data-testid="toast-view-run"
              onClick={() => {
                selectSession(runToast.sessionId, runToast.workspace, runToast.agent);
                setRunToast(null);
              }}
            >
              {t("app.automationViewRun")}
            </button>
            <button
              className="text-caption text-faint px-0.5"
              data-testid="toast-dismiss"
              title={t("common.dismiss")}
              onClick={() => setRunToast(null)}
            >
              ✕
            </button>
          </div>
          <div className="absolute left-3 right-3 bottom-1 h-[2px] rounded bg-line overflow-hidden">
            <span className="block h-full bg-faint toast-drain" />
          </div>
        </div>
      )}
      {/* When collapsed, a thin left-edge zone peeks the nav back as a floating overlay. */}
      {navCollapsed && (
        <div
          className="nav-hover-zone"
          onMouseEnter={() => setNavPeek(true)}
          aria-hidden="true"
        />
      )}
      {/* Explicit reveal affordance while collapsed (alongside hover-peek + ⌘B) — on every
          surface EXCEPT the session view, whose topbar carries the [sidebar][+][phone] cluster
          instead (§22; no duplicate reveal buttons). */}
      {navCollapsed && !navPeek && (kdnaMode || !sessionOperationError) && surface !== "session" && (
        <button
          className="nav-reveal-btn"
          onClick={toggleNav}
          onMouseEnter={() => setNavPeek(true)}
          title={t("app.showSidebar")}
          aria-label={t("app.showSidebar")}
        >
          <Icon name="sidebar" size={16} />
        </button>
      )}
      <Sidebar
        assistantName={assistant.snapshot?.identity?.name}
        assistantActive={!kdnaMode && (rawSurface === "super-assistant" || (rawSurface === "session" && assistantConversation))}
        onOpenAssistant={() => {
          // Reopening the assistant returns to the same conversation. Preferences
          // live in its More control, never behind a second rail click.
          if (rawSurface === "session" && assistantConversation) return;
          void openAssistant();
        }}
        agent={agent}
        workspace={workspace || ""}
        surfaces={surfaces}
        sessions={sessions}
        unreadSessions={unreadSessions}
        projects={projects}
        activeSession={!kdnaMode && surface === "session" && !assistantConversation ? sessionId : ""}
        onSwitchAgent={switchAgent}
        newTaskActive={!kdnaMode && surface === "session" && !assistantConversation && !activeInfo && idle}
        onNewSession={startNewSession}
        onComposeFeedback={composeFeedback}
        feedbackContextKey={feedbackContextKey}
        onSelectSession={selectSession}
        onNewProject={newProject}
        onCreateProject={openProjectCreation}
        onRenameSession={renameConversation}
        onDeleteSession={deleteConversation}
        sessionOperationError={sessionOperationError}
        onDismissSessionOperationError={() => { ++sessionOperationRequest.current; setSessionOperationError(null); }}
        onArchiveSession={toggleArchived}
        onTogglePin={togglePinned}
        onManage={() => openSettings("appearance")}
        onOpenMemory={() => openSettings("memory")}
        onOpenAccount={() => openSettings("account")}
        onOpenPersona={(id) => {
          openPersona(id, "session");
        }}
        onManagePersonas={() => openSettings("personas")}
        onOpenScheduled={() => setSurface("scheduled")}
        onOpenAutomation={(id) => {
          setScheduledOpenId(id);
          setSurface("scheduled");
        }}
        onOpenIntegrations={() => setSurface("integrations")}
        onOpenAudit={() => setSurface("audit")}
        onOpenGoals={() => setSurface("goals")}
        onOpenEmployees={() => setSurface("employees")}
        onOpenInbox={() => {
          setInboxFocusId(null); setInboxReturnTaskId(null);
          setSurface("inbox");
        }}
        onOpenUpdateCenter={() => setSurface("updates")}
        kdnaRecent={kdnaRecent.scope === kdnaScope ? kdnaRecent.assets : []}
        kdnaActiveView={kdnaMode ? kdnaNavigationView(kdnaCurrentView) : undefined}
        kdnaReaderTabCount={kdnaReaderTabCount}
        kdnaPendingInsights={soulCandidateCount}
        onNavigateKdna={(view) => { setKdnaAssetRequest(value => ({key:value.key+1,view,scope:kdnaScope})); setSurface("kdna"); }}
        onOpenKdnaLocalReader={() => { setKdnaAssetRequest(value => ({key:value.key+1,view:"reader",scope:kdnaScope})); setSurface("kdna"); }}
        onCreateKdna={() => { setKdnaAssetRequest(value => ({key:value.key+1,view:"create",scope:kdnaScope})); setSurface("kdna"); }}
        onOpenKdnaAsset={(path) => { setKdnaAssetRequest(value => ({key:value.key+1,path,scope:kdnaScope})); setSurface("kdna"); }}
        mode={railMode}
        onModeChange={setRailMode}
        scheduledActive={surface === "scheduled"}
        integrationsActive={surface === "integrations"}
        auditActive={surface === "audit"}
        goalsActive={surface === "goals"}
        inboxActive={surface === "inbox"}
        employeesActive={surface === "employees"}
        tasksActive={surface === "tasks"}
        onOpenTasks={() => setSurface("tasks")}
        companionEdge={productCapabilities.companion_edge}
        onOpenProject={(id, taskId, memberId) => { setProjectSelection({id, taskId, memberId}); setSurface("employee"); }}
        onOpenProjectDetails={(id,memberId)=>{
          setProjectSelection(current=>rawSurface==="employee"&&current?.id===id?current:{id,memberId});
          setSurface("employee");openProjectPage(id);
        }}
        updateCenterActive={surface === "updates"}
        collapsed={navCollapsed}
        sessionActive={surface === "session"}
        /* Owner 22:5x：人在员工面时**会话行不许还亮着**（左栏选中态要跟右区一致）。
           有人的行由下面 `projectSelection` 那一支点亮。 */
        sessionSelectionActive={rawSurface === "session"}
        projectSelection={rawSurface === "employee" && projectSelection ? { projectId: projectSelection.id, memberId: projectSelection.memberId } : null}
        onCollapse={toggleNav}
        onPeekLeave={() => setNavPeek(false)}
      />
      {/* Main region (a11y, queue #3): the surface content is the page's one main
          landmark. display:contents keeps the .app grid (264px 1fr) layout intact. */}
      <main className="app-main-region">
      {/* 阶段 17m: ONE fact source for the whole surface — the top-right HUD and the panel's
          docked head both read it (see src/hudFacts.tsx). It renders no DOM of its own. */}
      <HudFactsProvider
        sessionId={sessionId}
        workspace={workspace || undefined}
        // The facts follow the same entry rule as every other pending-state read in this shell:
        // nothing is fetched until the first session is actually connected.
        enabled={sessionConnectionReady}
      >
      {(stripStopTarget || (disconnectedCurrentRunning && !compactWorkTurn) || !!stopError) && (
        <div
          className="global-kill-strip"
          role={stopError ? "alert" : "status"}
          data-testid="global-kill-strip"
        >
          <span className="truncate flex-1">
            {stopError
              ? stopError
              : disconnectedCurrentRunning && (currentStopInStrip || !stripStopTarget)
                ? t("composer.globalRunningDisconnected")
                : currentStopInStrip
                  ? t("composer.globalRunningOne", {title: sessions.find(row => row.session_id === sessionId)?.title || t("composer.globalUntitledTask")})
                : stripSessions.length === 1
                  ? t("composer.globalRunningOne", {
                      title:
                        (stripSessions[0].title || "").trim() ||
                        t("composer.globalUntitledTask"),
                    })
                  : t("composer.globalRunningMany", { count: stripSessions.length })}
          </span>
          {stripStopTarget && (
            <button
              type="button"
              className="global-kill-strip-btn"
              data-testid="global-kill-btn"
              aria-busy={stripStopBusy || undefined}
              onClick={() => void interrupt(stripStopTarget)}
            >
              <Icon name="stop" size={12} />
              <span>
                {stripStopBusy
                  ? t("composer.stopping")
                  : t(currentStopInStrip ? "composer.hardStop" : "composer.hardStopBackground")}
              </span>
            </button>
          )}
          {stripRunningCount > 1 && (
            <button
              type="button"
              className="global-kill-strip-btn"
              data-testid="global-kill-all-btn"
              aria-busy={stoppingSessionId === "__all__" || undefined}
              onClick={() => void hardStopAllNow()}
            >
              <span>{t("composer.hardStopAll")}</span>
            </button>
          )}
          {stopError && (
            <button
              type="button"
              className="text-muted hover:text-ink px-1"
              data-testid="global-kill-dismiss"
              aria-label={t("common.dismiss")}
              onClick={() => setStopError("")}
            >
              <Icon name="x" size={13} />
            </button>
          )}
        </div>
      )}
      {(kdnaVisited || kdnaMode) && <div className="kdna-workspace-host" hidden={!kdnaMode}>
        <KdnaPanel key={kdnaScope} active={kdnaMode} onViewChange={setKdnaCurrentView}
          journey={kdnaJourney}
          ownerId={assistant.snapshot?.authenticated ? assistant.snapshot.identity?.id || "" : ""}
          assetRequest={kdnaAssetRequest.scope === kdnaScope ? kdnaAssetRequest : undefined}
          onAssetRequestHandled={handleKdnaAssetRequestHandled}
          externalOpenRequest={kdnaExternalOpen.files.length ? kdnaExternalOpen : undefined}
          onExternalOpenHandled={handleKdnaExternalOpenHandled}
          readerJumpRequest={kdnaReaderJump ?? undefined}
          onReaderJumpHandled={handleKdnaReaderJumpHandled}
          onReaderTabCountChange={setKdnaReaderTabCount}
          onAssetOpened={handleKdnaAssetOpened}
          onSampleHandled={() => setKdnaSampleKey(0)}
          openCreateKey={kdnaCreateKey} openLibraryKey={kdnaLibraryKey} openSampleKey={kdnaSampleKey}
          openSoulKey={kdnaSoulKey}
          soulFocusTopic={kdnaSoulFocusTopic}
          initialSeed={kdnaStudioSeed}
          onSeedConsumed={() => setKdnaStudioSeed(null)}
          onSoulStatusChanged={(st) => setSoulCandidateCount(st.pending_candidate_count)}
          onCreateConversation={() => setCreateKdnaOpen(true)}
          onStartTask={assistantConversation ? undefined : startTaskWithJudgment}
          onRerunTask={assistantConversation ? undefined : (payload: AssetTaskRerunPayload) => {
            const targetSessionId = startNewSession();
            const bucket = composerDrafts.current.buckets.get(draftScope);
            if (bucket && targetSessionId) {
              const draft = new WorkTextDraft();
              draft.current = {
                ...draft.current,
                judgment: {
                  choice: {
                    asset_id: payload.selection.asset_id,
                    asset_version: payload.selection.asset_version,
                    judgment_ids: [...payload.selection.judgment_ids],
                  },
                },
              };
              bucket.set(targetSessionId, draft);
            }
            setSurface("session");
            prefillComposer(payload.text, undefined, targetSessionId);
          }}
        />
      </div>}
      <ProjectWizard
        key={`${assistant.snapshot?.context || ""}:${wizardDraftVersion}`}
        open={surface === "project-create"}
        busy={wizardBusy}
        error={wizardError}
        onCreate={(draft) => void createFromWizard(draft)}
        onClose={() => setSurface("project-welcome")}
      />
      {surface === "project-welcome" ? (
        <ProjectCreationWelcome onBack={closeProjectCreation} onCustom={()=>{++wizardEntry.current;setSurface("project-create");}} onAssistant={()=>{++wizardEntry.current;setSurface("project-assistant");}} />
      ) : surface === "project-assistant" ? (
        <ProjectAssistantCreation onBack={()=>setSurface("project-welcome")} status={
          assistant.loading || assistant.pending ? <p role="status">{t("common.loading")}</p>
          : assistant.error ? <p role="alert">{t("superAssistant.openError")} <button className="assistant-text-button" onClick={assistant.retry}>{t("common.retry")}</button></p>
          : !assistant.snapshot?.authenticated ? <p role={projectSignInError?"alert":undefined}>{t(projectSignInError?"account.serviceUnavailable":"projects.creationSignIn")} <button className="assistant-text-button" disabled={projectSignInBusy} onClick={()=>void signInForProject()}>{t(projectSignInBusy?"common.loading":"wall.signIn")}</button></p>
          : assistantNeedsName ? <button className="assistant-text-button" onClick={()=>setSurface("super-assistant")}>{t("projects.creationOpenAssistant")}</button>
          : projectAssistantError || activeOpeningHistory?.status==="failed" ? <p role="alert">{t("app.historyLoadFailed")} <button className="assistant-text-button" onClick={()=>setProjectAssistantRetry(value=>value+1)}>{t("common.retry")}</button></p>
          : projectAssistantReady && (running || assistantPendingCount) ? <button className="assistant-text-button" onClick={()=>setSurface("session")}>{t("projects.creationContinueAssistant")}</button>
          : !projectAssistantReady || !connected || !modeReady ? <p role="status">{modeError || t("common.loading")} {modeError && <button className="assistant-text-button" onClick={()=>{reconnectState.current.attempts=0;setModeConnectionEpoch(value=>value+1);}}>{t("common.retry")}</button>}</p> : undefined
        }>{composerNode}</ProjectAssistantCreation>
      ) : surface === "project-create" ? null : surface === "scheduled" ? (
        <ScheduledView
          onOpenRun={openRunSession}
          onRunNow={runTaskNow}
          initialOpenId={scheduledOpenId}
        />
      ) : surface === "integrations" ? (
        <IntegrationsView />
      ) : surface === "settings" ? (
        <SettingsView
          key={settingsTab}
          initialTab={settingsTab}
          focusPhone={settingsFocusPhone}
          returnAction={settingsReturnAction}
          companionEdge={productCapabilities.companion_edge}
          cloudIdentityEnabled={productCapabilities.cloud_identity.enabled}
          onOpenPersona={(id) => openPersona(id, "settings")}
          onOpenKdnaLibrary={() => {
            setKdnaLibraryKey((k) => k + 1);
            setSurface("kdna");
          }}
          onCreateSkill={(description) => {
            // The Skills doorway (SKILLS-SPEC §5.2): creation is a conversation. Fresh
            // session, description in the composer — the user reads and hits send. With
            // no description, the prefill invites them to finish the sentence there.
            const targetSessionId = startNewSession();
            prefillComposer(
              description
                ? t("app.createSkillPrefillWithDesc", { description })
                : t("app.createSkillPrefillEmpty"),
              undefined, targetSessionId,
            );
          }}
        />
      ) : surface === "audit" ? (
        <AuditView />
      ) : surface === "goals" ? (
        <GoalsView
          key={`${ordinaryTaskConversation && activeInfo ? sessionId : "workspace"}:${assistant.snapshot?.context || ""}`}
          sessionId={ordinaryTaskConversation && activeInfo ? sessionId : undefined}
          onOpenWork={() => setSurface("session")}
        />
      ) : surface === "inbox" ? (
        <InboxView onOpenSession={openSessionFromInbox} onOpenAssistantTask={openAssistantTask} onOpenProject={(id, taskId) => {setProjectSelection({id, taskId});setSurface("employee");}}
          onChooseJudgment={target => {
            setProjectSelection({ id: target.projectId, taskId: target.taskId });
            setSurface("employee");
            openJudgmentTarget(target);
          }} focusItemId={inboxFocusId} returnTaskId={inboxReturnTaskId} />
      ) : surface === "super-assistant" ? (
        <AssistantEntryState task={!!assistantTaskId} name={assistant.snapshot?.identity?.name || t("superAssistant.role")}
          state={assistant.loading || assistant.pending ? "loading" : assistant.snapshot?.authenticated===false ? "unavailable" : assistant.error || assistantOpenError ? "error" : assistantNeedsName ? "needs-name" : "loading"}
          onRetry={()=>{if(assistant.snapshot?.identity)void openAssistant();else assistant.retry();}}><SuperAssistantView key={`${assistant.snapshot?.identity?.id || "unavailable"}:${assistantLanding.key}`} initialTab={assistantLanding.tab}
          configuration={assistantModelSetup.configuration} onRefreshModel={assistantModelSetup.refresh}
          onConfigureModel={openAssistantModelSettings} onPrepareTask={prepareAssistantTask} onKeepDraft={showAssistantPhone} phoneRequests={assistantPhoneRequests} taskId={assistantTaskId} onCloseTask={() => setAssistantTaskId(null)}
          snapshot={assistant.snapshot} loading={assistant.loading} error={assistant.error}
          onRetry={assistant.retry} onSave={assistant.save}
          onNewConversation={() => startNewSession("cowork")}
          onStartAssistant={() => void openAssistant()} onResumeAssistant={selectSession}
          onOpenInbox={(id, taskId) => { setInboxFocusId(id); setInboxReturnTaskId(taskId || null); setSurface("inbox"); }}
          onOpenMemorySettings={() => openSettings("memory")}
          onOpenKdnaLibrary={() => { setKdnaLibraryKey((k) => k + 1); setSurface("kdna"); }}
          companionEdge={productCapabilities.companion_edge}
          openError={assistantOpenError} /></AssistantEntryState>
      ) : surface === "employees" ? (
        <EmployeeRosterView
          key={draftOwner}
          onOpenInbox={(itemId) => {
            setInboxFocusId(itemId); setInboxReturnTaskId(null);
            setSurface("inbox");
          }}
        />
      ) : surface === "project" && projectSelection ? (
        <ProjectDetailView onBack={() => setSurface("session")} key={`${projectSelection.id}:${projectSelection.taskId || ""}`} selection={projectSelection} onComposeFeedback={composeFeedback} feedbackContextKey={feedbackContextKey} />
      ) : surface === "tasks" ? (
        <TasksView onOpenSession={openTaskSession} onOpenChannels={() => openSettings("channels", true)}
          onOpenAccount={() => openSettings("account", true)}
          onOpenInbox={id => { setInboxFocusId(id); setInboxReturnTaskId(null); setSurface("inbox"); }}
          allowProtected activeModel={composerModel || model}
          companionEdge={productCapabilities.companion_edge}
          cloudIdentityEnabled={productCapabilities.cloud_identity.enabled}
          phoneDevices={productCapabilities.companion_edge.state === "ready" ? <PhoneConnections /> : undefined} />
      ) : surface === "updates" ? (
        <UpdateCenter />
      ) : surface === "persona" ? (
        <PersonaView
          personaId={personaViewId || agent}
          onBack={() =>
            personaViewReturn === "settings" ? openSettings("personas") : setSurface("session")
          }
          onOpenIntegrations={() => setSurface("integrations")}
        />
      ) : (
      <>
      {/* KDNA mode (D20): the asset workbench shares the content column with the conversation
          column that is STAYED MOUNTED behind it (`.mode-hidden`, display:none). Swapping the two
          by unmounting the conversation would throw away the composer's unsent draft, its
          attachments and the transcript's scroll position — the rail's mode switch promises the
          user comes back to exactly what they left ("会话 id 不变、消息还在、输入框里的草稿不
          丢"). Keeping the column mounted makes that true by construction instead of by
          snapshotting state back and forth. Only `surface` changes, so nothing about the session
          itself is touched. */}
      <div
        className={
          "main" +
          /* **Owner 23:1x**：最右侧那个统一显示区**不分面**——会话／员工／超级助手都有它；
             开不开仍由用户自己的开关决定（这里不再把 `assistantConversation` 排除在外）。 */
          (surface === "session" && !railHidden ? " rail-open" : "") +
          (surface === "session" && !railHidden && railMaximized
            ? " rail-max"
            : "") +
          (kdnaMode ? " mode-hidden" : "")
        }
        // Step 12 (D23): the panel's width is ONE number, published here and read by the panel
        // itself, the conversation column's right margin and the top strip's right edge — the
        // three places that have to agree or the chrome slides under the panel.
        style={{ "--rail-w": `${railWidth}px` } as CSSProperties}
      >
        <div className="main-topbar">
          {/* Left: the contextual cluster — [sidebar] [+ new session] [bell] (+ [phone] only
              when companionEdge.show_sidebar_entry is enabled) — rendered ONLY while the sidebar
              is collapsed (§22; the expanded sidebar already owns those actions). Clicks must not
              start a window drag. */}
          <div className="main-topbar-side" onPointerDown={beginWindowDrag}>
            {navCollapsed && (
              <div
                className="flex items-center gap-1"
                data-testid="topbar-cluster"
                onPointerDown={(e) => e.stopPropagation()}
              >
                <button
                  className="topbar-icon-btn"
                  onClick={toggleNav}
                  aria-label={t("app.showSidebar")}
                  title={t("app.showSidebar")}
                >
                  <Icon name="sidebar" size={16} />
                </button>
                <button
                  className="topbar-icon-btn"
                  onClick={() => startNewSession()}
                  aria-label={t("shell.newSession")}
                  title={t("shell.newSession")}
                >
                  <Icon name="plus" size={16} />
                </button>
                <NotificationBellMenu
                  totalAttention={sessions.reduce(
                    (sum, s) =>
                      !s.session_id.startsWith("__") && !s.archived ? sum + (s.attention || 0) : sum,
                    0,
                  )}
                  onOpenInbox={() => {
                    setInboxFocusId(null);
                    setInboxReturnTaskId(null);
                    setSurface("inbox");
                  }}
                  onOpenUpdateCenter={() => setSurface("updates")}
                  buttonClassName="topbar-icon-btn relative"
                  iconSize={16}
                  align="left"
                  testId="topbar-notify"
                />
                {productCapabilities.companion_edge.show_sidebar_entry && (
                  <button
                    className="topbar-icon-btn"
                    data-testid="topbar-phone"
                    onClick={() => setSurface("tasks")}
                    aria-label={t("tasks.title")}
                    title={t("tasks.title")}
                  >
                    <Icon name="phone" size={16} />
                  </button>
                )}
              </div>
            )}
            {/* §32: no session-settings row up here anymore — the §23 rest/hover/click glance
                machinery retired with the drawer. "What can this touch" lives permanently on
                the rail's Access section header; the panel toggle is the one entry. */}
          </div>
          {/* Step 5 (D15) took the title out of the middle of this strip and gave it to the content
              column's own header (`.session-head` inside `.main-chat`) — the shape WorkBuddy and
              Codex share. Step 13 (D24) then moved that header INTO this strip's band and made it
              span the whole column, so the strip carries ONE cluster: the collapsed-nav tools on
              the left. */}
          {/* Right: EMPTY, and that is the state — not a gap waiting for a control.

              Step 13 (D24, 2026-09-17), owner direction: "目前 顶部这里有问题，我们不需要显示
              判断资产". The session's standing judgment fact USED to be a chip here. It is gone from
              the top strip and is NOT re-homed to a second standing chip: the fact now lives in ONE
              place — the side panel's 判断 view, which the message identity row already opens per
              turn (D7①, the frozen step-6/7 work). Nothing was dropped; a second copy of one fact
              was. The cluster stays in the DOM (empty) as the strip's drag surface, and the chips
              that describe the session (title / model / space) moved DOWN into the conversation
              header, which now lives in this strip's own band — see `.session-head`. */}
          {/* The top strip's right cluster stays EMPTY, and that is the state (D22/D24): the
              conversation's own controls live in its header's action group (`.session-actions`),
              which owns this same corner once a conversation has history. 阶段 17m's overview door
              went THERE rather than here — see the session head below — because a second cluster in
              this corner would either duplicate it or sit underneath it. */}
          <div className="main-topbar-side main-topbar-actions" onPointerDown={beginWindowDrag} />
        </div>
        {/* 阶段 17m (owner direction 2026-09-21): the overview CARD lives here — one level up from
            the button that opens it, because the button lives in the conversation header and an
            EMPTY conversation deliberately has no header (D18). The card is absolutely positioned
            (`.hud-panel`), so it floats over the column and takes no layout: opening or closing it
            cannot move the panel, the transcript or the composer. Its doors are the only
            interactive things inside it, and every one of them goes to the surface that OWNS the
            fact — the card itself writes nothing. */}
        <div
          className={"main-workspace" + (railHidden ? " rail-hidden" : "")}
          onClick={(event) => {
            const target = event.target as HTMLElement | null;
            if (!target?.closest) return;
            if (target.closest('[data-testid="trace-pill-memory"], [data-testid="active-context-memory"]')) {
              openChatDrawer("memory");
            } else if (target.closest('[data-testid="active-context-soul-status"]')) {
              openSoulScreen();
            }
          }}
        >
          {/* Step 8 (D18): `first-screen` switches this column into the centred hero layout —
              the whole group (title / segment / chips / box / strip) is centred as ONE block in
              the column instead of being stacked at its bottom. A conversation (and every other
              surface) keeps the top-anchored column untouched. */}
          <div data-testid={assistantConversation && !employeeSurface ? "super-assistant-page" : undefined} className={"main-chat" + (employeeSurface ? " employee-chat" : "") + (idle && !hasCurrentResponse && !assistantConversation && !employeeSurface && agent === "cowork" ? " first-screen" : "")}>
            {/* 会话头部 (step 5 / D15, 2026-09-16): the title on the content column's LEFT edge
                — the layout WorkBuddy, Codex and every agent shell in this family share — with
                the facts line under it (the model stopped being a top-strip headline) and the
                session's own action group on the right. Only controls that already exist are
                drawn: 搜索 opens the existing cross-conversation search (this build has no
                in-conversation message search, and the button says so in its title rather than
                implying one). */}
            {/* Step 8 (D18): an EMPTY conversation renders no head at all. The title would read
                「新任务」 (the hero already says what this screen is for) and its search button
                would be a second search next to the rail's own — two duplicate affordances on
                the one screen that has the least to say. A conversation with history keeps the
                head, and since step 13 (D24) that head IS the top strip's band rather than a
                second row under it: the owner's own screenshot showed the title and the three
                buttons ~61px below the line the rail's tools sit on ("标题和右上角的按钮目前
                太低了"), because an empty 48px strip was holding the space above them.
                `data-tauri-drag-region` + onPointerDown keep the band draggable now that it is
                covered by real content: pressing the title drags the window, pressing a control
                does not (the actions group stops propagation, like the strip's own cluster). */}
            {/* B2 (R15, 2026-09-21) — the band is rendered in EVERY state now, and the standing
                head inside it carries the overview door plus three facts. D18's reason for hiding
                the head on an empty conversation (a duplicate 「新任务」 title and a second search
                button) is preserved below: the title still only exists once there is history, and
                so does the action group. What D18 did NOT anticipate is that hiding the whole band
                also hid the ONLY door to the overview — the first screen had six readable facts and
                zero visible controls (17m adversarial audit, accepted as an open item). R15 closes
                that. The band is absolutely positioned over the 48px `.main-chat` already reserves,
                so rendering it here moves no layout. */}
            <div
              /* Owner 22:2x：员工面顶部不该再挂着"你好"那条会话的标题；Owner 22:5x：但**右上角那几个
                 控件要留着**（尤其"展开／收起右侧显示区"这颗——它是所有面共享显示区的开关）。
                 ⇒ 员工面里只藏**标题与"这条会话自己的"两个动作**（搜索／历史），控件簇留着。 */
              className="session-head"
              data-testid="session-head"
              data-tauri-drag-region
              onPointerDown={beginWindowDrag}
            >
              {/* The inner box spans the WHOLE content column (step 13 / D24), not the 48rem
                  reading column it used to share with the composer card. That is deliberate and it
                  is why the title is no longer on the input box's left edge: WorkBuddy's header —
                  the owner's reference — spans the column too, with the title 0.0267 W in and the
                  last icon 0.0214 W from the right. The measured contract lives in `styles.css`. */}
              <div className="session-head-inner">
                <div className="session-head-main">
                  {/* D18 kept: the title is a fact about a conversation, so an empty one has none.
                      员工面（Owner 23:0x）：这一屏也有标题——就是**这个人**（会话页顶部是标题，
                      员工页同形），只是它不叫"会话标题"。 */}
                  {(hasHistory || activeOpeningHistory || employeeSurface || assistantConversation) && (
                  <h1
                    className={"session-title" + (employeeSurface || activeInfo ? "" : " title-ghost")}
                    title={employeeSurface ? employeeTitle : assistantConversation ? assistant.snapshot?.identity?.name : activeTitle}
                    data-testid="session-title"
                  >
                    {employeeSurface ? employeeTitle : assistantConversation ? assistant.snapshot?.identity?.name || t("superAssistant.role") : activeTitle}
                  </h1>
                  )}
                </div>
                {/* Status details live in the overview; keep only its always-available door. */}
                <div
                  className="session-right"
                  onPointerDown={(e) => e.stopPropagation()}
                >
                  {assistantConversation && !employeeSurface ? <div className="session-role-actions" ref={setAssistantActionsTarget} /> : <ResidentHead
                    hudOpen={employeeSurface ? !!projectPage : hudOpen}
                    onToggleHud={() => {
                      if (!employeeSurface) setHudOpen(open=>!open);
                      else if (projectPage) closeProjectPage();
                      else if (projectSelection) openProjectPage(projectSelection.id);
                    }}
                    openLabel={employeeSurface ? t("employeeView.projectPanelOpen") : undefined}
                    closeLabel={employeeSurface ? t("employeeView.projectPanelClose") : undefined}
                    controls={employeeSurface && projectPage ? "project-home-panel" : undefined}
                  />}
                  {/* D18 kept: the conversation's own controls (search / history / panel) stay tied
                      to a conversation that has history. Mirrors the strip's own cluster too: a
                      press that lands on a control is a press on the control, never the start of a
                      window drag. */}
                  {(
                <div
                  className="session-actions"
                  role="group"
                  aria-label={t("shell.sessionActions")}
                  data-testid="session-actions"
                  onPointerDown={(e) => e.stopPropagation()}
                >
                  {canChooseTemporary && (
                    <button type="button" className="session-action-btn session-text-action"
                      data-testid="session-temporary-toggle" aria-pressed={ephemeral}
                      aria-label={t("composer.ephemeralToggle")}
                      title={t("composer.ephemeralTitle")}
                      onClick={() => { setTemporarySession(ephemeral ? null : sessionId); setMutedSoulSession(null); }}>
                      <Icon name="clock" size={15} />
                      <span>{t("composer.ephemeralToggle")}</span>
                    </button>
                  )}
                  {regularWorkSessionSurface && ephemeral && !canChooseTemporary && (
                    <span className="session-temporary-status" title={t("composer.ephemeralTitle")}
                      data-testid="session-temporary-status">
                      <Icon name="clock" size={14} />
                      <span>{t("composer.ephemeralStatus")}</span>
                    </span>
                  )}
                  {regularWorkSessionSurface && (
                    <button type="button" className="session-action-btn session-text-action" ref={judgmentPanelToggle}
                      data-testid="work-judgment-panel-toggle" aria-controls="session-judgment-panel"
                      aria-label={t("workJudgment.panelTitle")} title={t("workJudgment.panelTitle")}
                      aria-expanded={judgmentPanelOpen && !railMaximized} onClick={() => {
                        if (judgmentPanelOpen) closeJudgmentPanel();
                        else { setHudOpen(false); setJudgmentPanelSession(sessionId); }
                      }}>
                      <Icon name="diamond" size={15} />
                      <span>{t("workJudgment.panelTitle")}</span>
                    </button>
                  )}
                  {!employeeSurface && (hasHistory || activeOpeningHistory) && (
                  <button
                    className="session-action-btn"
                    data-testid="session-action-search"
                    aria-label={t("shell.searchThisChat")}
                    title={t("shell.searchThisChatHint")}
                    onClick={() => setSearchOpen(true)}
                  >
                    {/* Step 13 (D24): 15 → 18px, the top of the owner's range for matching
                        WorkBuddy's row. The 28px hit area is untouched — only the glyph grows, and
                        because the SVG stroke scales with the box it also closes most of the
                        stem-weight gap the side-by-side showed. The reference's ICON INK measures
                        14x14px native; ours is ~12.2px at this box size (the glyph occupies ~0.68
                        of a 24px grid), so exact ink parity would need ~21px. That is outside the
                        owner's stated 17–18px and is recorded as an open lever, not taken. */} 
                    <Icon name="search" size={18} />
                  </button>
                  )}
                  {/* 历史 (step 12 / D22): this conversation's turns. The button exists only when
                      there IS a turn — a conversation that has only produced prompts, or none at
                      all, gets no button rather than one that opens an empty shell. */}
                  {!employeeSurface && turnIndex.length > 0 && (
                    <button
                      className="session-action-btn"
                      data-testid="session-action-history"
                      aria-label={t("shell.history")}
                      title={t("shell.historyHint")}
                      aria-expanded={historyOpen}
                      aria-haspopup="true"
                      onClick={() => setHistoryOpen((v) => !v)}
                    >
                      <Icon name="clock" size={18} />
                    </button>
                  )}
                  {/* 展开折叠 (step 12 / D22): the panel toggle, moved here from the topbar — the
                      third of the three buttons WorkBuddy keeps at the conversation's top right
                      (search / share / history / panel, minus share). */}
                  {/* WF-42 后半: the local preview this session is serving. Like the history button
                      above, the door appears only when there is something behind it — a session
                      that never started a preview gets no button instead of an empty frame. */}
                  {!employeeSurface && preview?.running && preview.url && (
                    <button
                      className="session-action-btn"
                      data-testid="session-action-preview"
                      aria-label={t("shell.previewHint")}
                      title={t("shell.previewHint")}
                      aria-pressed={previewOpen && !railHidden}
                      onClick={() => {
                        previewDismissed.current = true;
                        focusRailTab("preview");
                      }}
                    >
                      <Icon name="file" size={18} />
                    </button>
                  )}
                  {!employeeSurface && hasBrowserActivity && (
                    <button
                      className="session-action-btn"
                      data-testid="session-action-browser"
                      aria-label={t("shell.openBrowserRail")}
                      title={t("shell.openBrowserRail")}
                      onClick={() => focusRailTab("browser")}
                    >
                      <Icon name="globe" size={18} />
                    </button>
                  )}
                  {!employeeSurface && <button
                    className="session-action-btn"
                    data-testid="session-action-drawer"
                    aria-label={t("chatDrawer.drawerBtnLabel")}
                    title={t("chatDrawer.drawerBtnHint")}
                    aria-expanded={chatDrawerOpen}
                    onClick={() => openChatDrawer("history")}
                  >
                    <Icon name="book" size={18} />
                  </button>}
                  {(
                    <button
                      className="session-action-btn"
                      data-testid="session-action-panel"
                      aria-label={t("shell.togglePanel")}
                      title={t("shell.togglePanel")}
                      aria-pressed={!railHidden}
                      onClick={event=>{event.currentTarget.focus({preventScroll:true});if (railHidden) setProjectPage(null);setRailOpen(railHidden);}}
                    >
                      <Icon name="sidebarRight" size={18} />
                    </button>
                  )}
                  {/* 阶段 17m's overview door used to live HERE. B2 (R15) moved it out of this
                      group and into `.session-facts` (see `ResidentHead`), because this group only
                      exists once a conversation has history — and the screen that needed the door
                      most was the empty one. One door, every state: the card it opens is still a
                      FLOATING overlay (`.hud-panel` is absolute), so opening it changes no layout,
                      and ⌘⇧I still does the same thing from every state. */}
                  {!employeeSurface && historyOpen && turnIndex.length > 0 && (
                    <TurnHistoryMenu
                      turns={turnIndex}
                      sessionId={sessionId}
                      onJump={jumpToTurn}
                      onRewindComplete={() => {
                        void refreshRailBoard();
                      }}
                      onClose={() => setHistoryOpen(false)}
                    />
                  )}
                </div>
                  )}
                </div>
              </div>
            </div>
            {/* Automation-run context (owner ask 2026-07-04): a __run__ session looked like any
                other chat with no way back to the runs list. Lives INSIDE the chat column (which
                is padded to clear the absolute glass topbar — rendering above .main-workspace put
                it underneath the topbar; owner-reported CSS bug). */}
            {sessionId.startsWith("__run__") && (
              <div
                className="flex items-center gap-2 px-4 py-2 mb-1 rounded-lg text-[12.5px] border border-line bg-accentSoft/40"
                data-testid="run-banner"
              >
                <Icon name="clock" size={14} className="text-accent shrink-0" />
                <span className="truncate text-muted">
                  {t("auto.runBanner")}
                  {runContext?.title ? (
                    <>
                      {" — "}
                      <span className="text-ink font-medium">{runContext.title}</span>
                    </>
                  ) : null}{" "}
                  · {t("auto.runBannerSource")}
                </span>
                <button
                  className="ml-auto shrink-0 text-accent font-medium hover:underline"
                  onClick={() => {
                    if (runContext) setScheduledOpenId(runContext.id);
                    setSurface("scheduled");
                  }}
                >
                  {t("auto.backToRuns")}
                </button>
              </div>
            )}
            {/* Step 4 (D13): on the Cowork first screen the intro block is pushed to the bottom
                of this scroll area (`.main-scroll.first-screen .intro { margin-top: auto }`), so
                the title/chips sit right above the input box instead of floating at the top with
                a dead band in the middle. Every other state of this column is untouched. */}
            {/* **Owner 22:5x（结构更正）**：内容列＝[记录/流] ＋ 本面自己的面板（员工面才有）。
                这一层是**内容区**，不是最右边那个所有面共享的显示区。 */}
            <div className={"main-chat-body" + (employeeSurface ? " employee-work-body" : "")}>
            {/* **P0 回归修复（2026-09-27 第 21 回合）**：这一层是**内容列自己**（只作布局用）。
                背景：`d5b5aa8b` 为把员工面板放进内容区给外层加了 `.main-chat-body { display: flex }`，
                于是它的每个直接子节点都成了**同一行里的 flex item**——`.main-scroll`、跳到底部那颗、
                计划行（`TurnProgress`）、`abandonPending` 通知、员工面板 ⇒ 计划行（本按"整列宽"写：
                `.turn-progress { max-width: 48rem; margin: 0 auto }`）被压成**一根竖条**，
                记录流也被挤窄（普通会话面同样中招）。修法＝**把 [记录流 ＋ 跳到底部 ＋ 计划行 ＋ 通知]
                包回一列**，**面板作这一列的兄弟**——外层那个 `display: flex` 的语义（"面板在内容列边上"）一个字没改。 */}
            <div className={
              "main-column"
              + (employeeSurface ? " employee-work-column" : "")
              + (idle && !hasCurrentResponse && assistantConversation && !employeeSurface ? " is-assistant-empty" : "")
            }>
            <div
              className={"main-scroll"
                + (idle && !hasCurrentResponse && !assistantConversation && !employeeSurface && agent === "cowork" ? " first-screen" : "")
                /* Employee records share the scrolling column and input boundary. */
                + (employeeSurface ? " employee-surface" : "")}
              ref={scrollRef}
              onScroll={handleScroll}
              onWheel={reading.handleWheel}
              onKeyDown={reading.handleKeyDown}
              onTouchStart={reading.handleTouchStart}
              onTouchMove={reading.handleTouchMove}
            >
              {/* **员工面优先于"空会话落点"**（2026-09-27 修：窗里"点了成员、内容区却是助手落地页"）：
                  内容列的形状原来分叉成 `idle ? 落地页/首屏 : 会话`，于是**空会话**时选中一个人 ⇒
                  渲染的是助手欢迎页，`EmployeeView` 那张卡根本挂不上（`employee-surface-start` 取不到面）。
                  现在选中的成员**先判**：只要这个面选中了人，内容区就是**他那一面**，与"会话空不空"无关。
                  界面零改动：只是把同一个 `<EmployeeView>` 从 idle 分叉的**里面**提到外面。 */}
              {employeeSurface ? (
                !employeeDetail ? <div className="employee-stream-status" role={employeeDetailFailed ? "alert" : "status"}>
                  <p>{t(employeeDetailFailed ? "projectDetail.loadFailed" : "common.loading")}</p>
                  {employeeDetailFailed && <button className="assistant-text-button" onClick={() => void refreshRailBoard()}>{t("common.retry")}</button>}
                </div> : <EmployeeView
                  key={employeeDraftKey}
                  detail={employeeDetail}
                  memberId={selectedEmployeeId || ""}
                  assistantName={assistant.snapshot?.identity?.name}
                  onContactAssistant={() => void openAssistant()}
                  onOpenMember={id => setProjectSelection({id:employeeDetail.project.id, memberId:id})}
                  showHeader={false}
                  conversation={employeeHistoryReady ? {sessionId:employeeSessionId,items,render:(part,tail)=>(
                      <ArtifactOpenContext.Provider value={path=>{
                        if(employeeAccess.current.sessionId!==employeeSessionId)return;
                        setSourceArtifact({sessionId:employeeSessionId,path,key:Date.now(),context:railContextKey});setRailOpen(true);
                      }}>
                        <Transcript items={part} running={tail && employeeSessionReady && running} onRetry={tail&&employeeSessionReady?retry:undefined} sessionId={sessionId}
                          onApprove={(decision) => respondToPrompt(pendingApproval?.kind === "approval" ? pendingApproval.prompt : undefined,
                            promptSession, (socket, identity) => socket.approve(decision, identity))}
                          onRemember={employeeSessionReady?statement => savePersonalMemory(statement, sessionId):undefined}
                          onQuote={text => prefillComposer(quotePrefill(text))} lastTurnMs={tail?lastTurnMs:undefined}
                          streamingText={tail&&liveStreamMode === "quiet" ? streaming : undefined} />
                      </ArtifactOpenContext.Provider>
                  )} : undefined}
                  recordSelection={employeeRecordSelection?.account===draftOwner&&(!employeeSessionId||employeeSessionId===sessionId)?employeeRecordSelection:undefined}
                  recordReadings={employeeReadingRows}
                  onRecordToggle={reading.holdPosition}
                  onRecordLoading={deferEmployeeRecord}
                  onRecordPositioned={receipt=>{
                    const owner=employeeRecordOwner.current;
                    if(!owner.active||owner.account!==draftOwner||owner.projectId!==receipt.projectId||owner.memberId!==receipt.memberId)return;
                    setEmployeeRecordSelection(current=>current?.account===draftOwner&&current.key===receipt.key
                      &&current.projectId===receipt.projectId&&current.memberId===receipt.memberId
                      &&current.taskId===receipt.taskId&&current.sessionId===receipt.sessionId?undefined:current);
                  }}
                  visible={!railMaximized && !kdnaMode}
                  readOnly={!employeeWritable || !!employeeDetail.assistant_managed}
                  onOpenInbox={()=>setSurface("inbox")}
                  onOpenArtifact={openEmployeeRecordArtifact}
                  responseTarget={recordResponseTarget}
                >
                  {startWorkError?.projectId===projectSelection?.id&&<p role="alert">{startWorkError?.text}</p>}
                  {!managedEmployee && memberBinding.status!=="ready" && <div className="employee-stream-status" role={memberBinding.status==="failed"?"alert":"status"}>
                    <p>{memberBinding.status === "readonly"
                      ? t("employeeView.conversationReadOnly")
                      : memberBinding.error || t("employeeView.conversationConnecting")}</p>
                    {memberBinding.status==="failed"&&<button className="assistant-text-button" onClick={memberBinding.retry}>{t("common.retry")}</button>}
                  </div>}
                  {!employeeSessionId ? null
                    : !employeeHistoryReady ? <div className="employee-stream-status" role={employeeHistory?.status === "failed" ? "alert" : "status"}>
                      <p>{t(employeeHistory?.status === "failed" ? "employeeView.loadFailed" : "employeeView.loading")}</p>
                      {employeeHistory?.status === "failed" && <button className="assistant-text-button" onClick={() => void selectSession(employeeSessionId, employeeDetail.project.workspace || "", "", true)}>{t("common.retry")}</button>}
                    </div> : <>
                      <AssistantActivity items={items} todo={todo} running={running} pending={assistantPending}
                        compacting={compacting} streaming={!!streaming} subagents={subagentsRunning} startedAt={turnStartedAt}
                        onRespond={focusResponses} />
                      {streaming && liveStreamMode === "answer" && <div className="transcript"><div className="bubble-assistant"><Markdown text={streaming} /><span className="stream-cursor">▍</span></div></div>}
                    </>}
                </EmployeeView>
              ) : activeOpeningHistory ? (
                <div className="employee-stream-status" role={activeOpeningHistory.status === "failed" ? "alert" : "status"}>
                  <p>{t(activeOpeningHistory.status === "failed" ? "app.historyLoadFailed" : "common.loading")}</p>
                  {activeOpeningHistory.status === "failed" && <button className="assistant-text-button" onClick={() => {
                    if (currentSessionId.current === activeOpeningHistory.ticket.sessionId && canApplyTranscriptHistory(activeOpeningHistory.ticket))
                      void selectSession(activeOpeningHistory.ticket.sessionId,activeOpeningHistory.workspace,activeOpeningHistory.agent);
                  }}>{t("common.retry")}</button>}
                </div>
              ) : idle && !hasCurrentResponse && !workOverview ? (
                assistantConversation ? (
                  <AssistantWelcome
                    name={assistant.snapshot?.identity?.name}
                    modelReady={modelReady}
                    onConfigureModel={() => openSettings("models")}
                    onPickPrompt={(prompt) => prefillComposer(prompt)}
                  />
                ) : agent === "cowork" ? (
                  <SessionIntro />
                ) : (
                  <div className="hero">
                    {/* The same brand mark as the boot splash (D10) — the empty state and the
                        launch screen must not wear two different symbols. */}
                    {/* <h1> for the same reason as the 任务 hero (D18): with no session head on an
                        empty conversation, this is the page's top-level heading. */}
                    <h1 className="greeting greeting-brand">
                      {/* Step 8 (D18): the mark drops the boot splash's dark disc here too — on
                          the light theme the disc read as a blot on paper. Same symbol, same
                          source, no ground. */}
                      <BrandMark size={30} mode="static" variant="ink" className="greeting-mark" />
                      <span>{agent === "chat" ? t("app.greetingChat") : t("app.greetingCode")}</span>
                    </h1>
                    {/* Step 10 (D20): the code form a git-repo space adopts lost the capsule too.
                        Modes are chosen in the rail now; from a code session the way back to the
                        Coworker form is the 新任务 row's persona menu, which was already there. */}
                    {needsWorkspace(agent) && (
                      <div className="suggestions">
                        <div className="suggest-head">{t("app.tryTask")}</div>
                        {suggestionDefs(t).map((s, i) => (
                          <div className="suggest" key={i} onClick={() => workspace && send(s.text)}>
                            <span className="ico">{s.ico}</span>
                            {s.text}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )
              ) : (
                <>
                  {/* 员工面**不在这里判**——它已提到上面（高于 `idle` 分叉）：选中的人优先于"空会话落点"。 */}
                  {(
                  <Transcript
                    items={items}
                    onApprove={(decision) => respondToPrompt(pendingApproval?.kind === "approval" ? pendingApproval.prompt : undefined,
                      promptSession, (socket, identity) => socket.approve(decision, identity))}
                    running={running}
                    activity={assistantConversation ? { pending: assistantPending, compacting, streaming: !!streaming } : undefined}
                    workProgress={regularWorkSessionSurface ? { pending: !!assistantPending, overview: workOverview } : undefined}
                    onRetry={retry}
                    sessionId={sessionId}
                    replyArtifacts={!!replyArtifactSession}
                    onRemember={assistantConversation ? undefined : (statement) => savePersonalMemory(statement, sessionId)}
                    onDistillJudgment={assistantConversation ? undefined : ({ text, turnIndex: itemIndex }) => {
                      const activeSel = workJudgment?.receipt?.selection;
                      setFeedbackSheet({
                        taskId: sessionId || "session",
                        turnId: `turn-${itemIndex + 1}`,
                        feedbackText: text,
                        assetId: activeSel?.asset_id,
                        assetVersion: activeSel?.asset_version,
                        judgmentId: activeSel?.judgment_ids?.[0],
                      });
                    }}
                    // Step 5 (D15): 引用 puts the message into the input box through the SAME
                    // prefill channel the KDNA panel and the starter chips use — no new
                    // mechanism, and nothing is sent until the user says so.
                    onQuote={(text) => prefillComposer(quotePrefill(text))}
                    // The conversation shows the measured duration on that turn's process.
                    lastTurnMs={lastTurnMs}
                    // Step 12 (D22): …and the bubble the history popover just jumped to.
                    flashItem={flashItem}
                    liveReadTrace={liveReadTrace}
                    livePersonalContextTrace={livePersonalContextTrace}
                    onOpenCitation={openCitationInReader}
                    onOpenSoulTopic={(topicId) => openSoulScreen(topicId)}
                    soulMuted={regularWorkSessionSurface ? soulMuted : false}
                    onToggleSoulMuted={regularWorkSessionSurface ? toggleSoulMuted : undefined}
                    onOpenJudgment={judgment => {
                      if (judgment.asset_id) {
                        openCitationInReader({
                          assetId: judgment.asset_id,
                          version: judgment.version ?? undefined,
                          judgmentId: judgment.judgment_ids?.find(id => id !== "*"),
                          title: judgment.title,
                        });
                      } else {
                        focusRailTab("kdna");
                      }
                    }}
                    onCorrectJudgment={assistantConversation ? undefined : ({ kdna, text, turnIndex: answerTurnIndex }) => {
                      const activeSel = workJudgment?.receipt?.selection;
                      setFeedbackSheet({
                        taskId: sessionId || "session",
                        turnId: `turn-${answerTurnIndex}`,
                        feedbackText: text.trim().slice(0, 600) || kdna.title || kdna.asset_id || "",
                        assetId: kdna.asset_id || activeSel?.asset_id,
                        assetVersion: kdna.version || activeSel?.asset_version,
                        judgmentId: kdna.judgment_ids?.[0] || activeSel?.judgment_ids?.[0],
                      });
                    }}
                    checkpointsByTurn={assistantConversation || employeeSurface ? undefined : checkpointsByTurn}
                    onCompareChanges={assistantConversation || employeeSurface ? undefined : (checkpointId) => {
                      setReviewCheckpointId(checkpointId);
                      focusRailTab("review");
                    }}
                    onOpenBrowser={() => focusRailTab("browser")}
                    // §33 ref #3: sub-threshold streamed text renders INSIDE the live turn
                    // group (header when collapsed, quiet line when expanded) — never as a
                    // floating paragraph.
                    streamingText={!compactWorkTurn && liveStreamMode === "quiet" ? streaming : undefined}
                  />
                  )}
                  {assistantConversation && <AssistantProjectUpdates key={assistant.snapshot?.context} connected={connected}
                    onOpen={(id, taskId) => { setProjectSelection({id, taskId}); setSurface("employee"); }}
                    onOpenFile={(attemptId, path) => {
                      setSourceArtifact({sessionId:attemptId, path, key:Date.now(), context:railContextKey});
                      setRailOpen(true);
                    }} />}
                  {(!compactWorkTurn || showingLiveWorkAnswer) && streaming && liveStreamMode === "answer" && (
                    <div className="transcript">
                      <div className="bubble-assistant">
                        <Markdown text={streaming} artifactReply={replyArtifactSession
                          ? { sessionId: replyArtifactSession, replyId: null } : undefined} />
                        <span className="stream-cursor">▍</span>
                      </div>
                    </div>
                  )}
                </>
              )}
            </div>

            {/* Scrolled up while the transcript is still growing → offer the way back down.
                Zero-height strip keeps the pill floating over the scroll area, above the
                composer, without reserving layout space. */}
            {!following && (running || !!streaming || !!managedMessageScope) && (
              <div className="relative h-0 z-10">
                <button
                  className="absolute bottom-3 left-1/2 -translate-x-1/2 flex items-center gap-1.5 px-3 py-1.5 rounded-full border border-line bg-panel shadow-md text-[12px] text-muted hover:text-ink cursor-pointer whitespace-nowrap"
                  data-testid="jump-to-latest"
                  onClick={followLatest}
                >
                  <Icon name="chevronDown" size={13} />
                  {t("app.jumpToLatest")}
                </button>
              </div>
            )}

            {abandonPending?.sessionId === sessionId && (!employeeSurface || employeeSessionReady) ? (
              <div className="assistant-notice" role="alertdialog" data-testid="abandon-pending-confirm"
                   aria-label={t("composer.abandonPendingConfirm", { count: assistantPendingCount })}>
                <p>{t("composer.abandonPendingConfirm", { count: assistantPendingCount })}</p>
                <button className="assistant-text-button" data-testid="abandon-pending-confirm-yes"
                        onClick={confirmAbandonAndSend}>{t("composer.sendAnyway")}</button>
                <button className="assistant-text-button" data-testid="abandon-pending-confirm-no"
                        onClick={keepPendingAbandon}>{t("composer.keepPending")}</button>
              </div>
            ) : null}

            {/* Transport/permission state changes the input area, never the coordinates of
                restored history. Keep both role variants beside the shared composer. */}
            {employeeSurface && employeeSessionId === sessionId && !!employeeSessionId && !assistantConversation && sessionConnectionReady && (pendingMode||modeError||modeCheckingSlow)&&<div className="assistant-connection shrink-0" role={modeError?"alert":"status"} data-testid="permission-mode-status" aria-live="polite">
              <span>{modeError||t(pendingMode?"composer.modeWait":"composer.modeChecking")}</span>
              {modeError&&<button className="assistant-text-button" onClick={()=>{reconnectState.current.attempts=0;setModeConnectionEpoch(value=>value+1);}}>{t("composer.modeReconnect")}</button>}
            </div>}
            {assistantConversation&&sessionConnectionReady&&(reconnecting||pendingMode||modeError)&&<div className="assistant-connection shrink-0" role={modeError?"alert":"status"} data-testid="assistant-connection-status">
              <span>{reconnecting?t("composer.reconnecting"):modeError||t("composer.modeWait")}</span>
              {modeError&&!reconnecting&&<button className="assistant-text-button" onClick={()=>{reconnectState.current.attempts=0;setModeConnectionEpoch(value=>value+1);}}>{t("composer.modeReconnect")}</button>}
            </div>}
            {/* One response surface for every role, outside the history scrollport. The record
                portal target stays mounted even when the current conversation has no prompt. */}
            <section id="conversation-responses" className="conversation-response-dock" tabIndex={-1}
              aria-label={t("assistantDesk.responses")} data-testid="conversation-response-dock">
              <div className="conversation-response-column mx-auto w-full max-w-3xl">
                {hasCurrentResponse && <div className="conversation-current-responses" data-session-id={sessionId}>{responseSlot}</div>}
                <div ref={setRecordResponseTarget} className="conversation-record-responses" data-testid="conversation-record-responses" />
              </div>
            </section>
            {assistantQuestionOpen && currentStopInConversation && <div className="assistant-question-actions">
              <button type="button" className="assistant-text-button" onClick={() => void interrupt()}
                disabled={stoppingSessionId === sessionId || stoppingSessionId === "__all__"}>{t("composer.stop")}</button>
            </div>}
            <div className="composer-dock" data-testid="composer-dock-full" hidden={assistantQuestionOpen}>
              {employeeSurface && managedEmployee && selectedEmployee && composerDraft instanceof WorkTextDraft
                ? <ProjectMemberComposer key={JSON.stringify([employeeDraftKey, restoredDraftRevision])}
                    projectId={employeeDetail.project.id} memberId={selectedEmployee.id} name={employeeTitle}
                    writable={canMessageManagedMember} draft={composerDraft} onRefresh={refreshRailBoard}
                    onSendStart={followLatest}/>
                : composerNode}
            </div>
            </div>{/* /main-column: shared transcript and input column */}
            {assistantConversation && !employeeSurface && <AssistantSessionPanel
              visible={!kdnaMode && !railMaximized} actionsTarget={assistantActionsTarget}
              assistantName={assistant.snapshot?.identity?.name || ""}
              running={running}
              modelReady={modelReady}
              model={composerModel}
              models={models}
              modelLabels={modelLabels}
              modelLabel={modelLabels[composerModel] || composerModel || ""}
              onModelChange={(nextModel) => {
                changeModel(nextModel);
                void setDefaultModel(nextModel).catch(() => {}).then(() => {
                  return loadSettings().then(() => assistantModelSetup.refresh());
                });
              }}
              workspace={workspace || baseSpace || ""}
              onConfigureModel={() => openSettings("models")}
              onPreferencesVisibilityChange={setAssistantSettingsActive}
              phoneReturnKey={assistantPhoneReturn} onClosePreferences={()=>setAssistantPhoneReturn(0)}
              scope={assistant.snapshot?.context || ""} railOpen={!railHidden}
              responseCount={assistantPendingCount} responseState={promptError ? "failed" : inboxLoading || !sessionEntryReady ? "loading" : "ready"} responses={null} onOpenResponses={focusResponses}
              preferences={<AssistantPreferences settingsRef={setAssistantSettingsTarget} phoneOpen={assistantPhoneReturn>0} snapshot={assistant.snapshot} onSave={assistant.save} phoneRequests={assistantPhoneRequests}
          companionEdge={productCapabilities.companion_edge}
          configuration={assistantModelSetup.configuration} onRefreshModel={assistantModelSetup.refresh} onConfigureModel={openAssistantModelSettings}
          onPrepareTask={prepareAssistantTask} onKeepDraft={showAssistantPhone}
          onOpenMemorySettings={() => openSettings("memory")}
          onOpenKdnaLibrary={() => { setKdnaLibraryKey((k) => k + 1); setSurface("kdna"); }}
          onOpenInbox={(id,taskId)=>{setInboxFocusId(id);setInboxReturnTaskId(taskId || null);setSurface("inbox");}}/>} />}
        {hudOpen && !judgmentPanelOpen && !activeOpeningHistory && !assistantConversation && !employeeSurface && (
          <HudPanel
            visible={!kdnaMode && !railMaximized}
            onClose={() => setHudOpen(false)}
            onOpenPanel={(tab) => {
              setHudOpen(false);
              focusRailTab(tab);
            }}
            onOpenInbox={() => {
              setHudOpen(false);
              setSurface("inbox");
            }}
            onOpenIntegrations={() => {
              setHudOpen(false);
              setSurface("integrations");
            }}
          />
        )}

            {regularWorkSessionSurface && (
              <aside id="session-judgment-panel" className="session-judgment-panel"
                hidden={!judgmentPanelOpen || railMaximized} aria-labelledby="session-judgment-title"
                onKeyDown={event => {
                  if (event.key !== "Escape" || event.defaultPrevented || !event.currentTarget.contains(event.target as Node)) return;
                  event.preventDefault(); event.stopPropagation(); closeJudgmentPanel();
                }}>
                <header>
                  <h2 id="session-judgment-title">{t("workJudgment.panelTitle")}</h2>
                  <button type="button" className="session-action-btn" ref={judgmentPanelClose}
                    aria-label={t("common.close")} onClick={closeJudgmentPanel}>×</button>
                </header>
                <div className="session-judgment-content">
                  {!connected && !workJudgment && !showAutoJudgmentTrace && (
                    <p className="session-judgment-status" role="status">{t("workJudgment.panelLoading")}</p>
                  )}
                  {showAutoJudgmentTrace && <p className="session-judgment-status" role="status" data-testid="work-judgment-auto-outcome">
                    {autoJudgmentTrace.assets.length === 0 ? t("workJudgment.autoReceiptEmpty") : autoJudgmentTrace.assets.length === 1
                      ? t("workJudgment.autoReceiptOne", { title: autoJudgmentTrace.assets[0].title || autoJudgmentTrace.assets[0].asset_id })
                      : t("workJudgment.autoReceiptMulti", { count: autoJudgmentTrace.assets.length })}
                  </p>}
                  {connected && !showAutoJudgmentTrace && (!workJudgment || (running && !workJudgment.receipt)) && (
                    <p className="session-judgment-status" role="status">{t("workJudgment.panelWaitingEvidence")}</p>
                  )}
                  {workJudgment && composerDraft && (
                    <WorkJudgmentControl key={sessionId} draft={composerDraft.current.judgment} receipt={workJudgment.receipt}
                      allowProtected targetModel={composerModel}
                      readRequest={workReadRequest?.sessionId === sessionId && workReadRequest.owner === draftOwner ? workReadRequest.key : undefined}
                      editable={!running} onDraft={judgment => {
                        composerDraft.current = { ...composerDraft.current, judgment };
                      }} />
                  )}
                  {ephemeral && (
                    <div className="session-judgment-temporary">
                      <p>{t(soulMuted ? "composer.ephemeralBannerMuted" : "composer.ephemeralBanner")}</p>
                      <button type="button" className="btn" data-testid="ephemeral-soul-mute-toggle"
                        onClick={toggleSoulMuted}>
                        {t(soulMuted ? "composer.ephemeralSoulRestore" : "composer.ephemeralSoulMute")}
                      </button>
                    </div>
                  )}
                </div>
              </aside>
            )}

            {projectPage && !railMaximized && !kdnaMode && (
              <ProjectHomePanel onClose={closeProjectPage}>
                <ProjectDetailView
                  selection={projectPage}
                  onBack={closeProjectPage}
                  floating
                  backLabel={t("employeeView.projectPanelClose")}
                  onComposeFeedback={composeFeedback}
                  feedbackContextKey={assistant.snapshot?.context||""}
                  readingState={projectReadings.current.get(projectReadingKey)}
                  onTitle={title=>setProjectPage(current=>current?.id===projectPage.id&&current.title!==title?{...current,title}:current)}
                  onMember={memberId=>{
                    setProjectSelection({id:projectPage.id,memberId});
                    setSurface("employee");setProjectPage(null);
                  }}
                  onOpenRecord={target=>{
                    if(target.projectId!==projectPage.id)return;
                    reading.holdPosition();
                    setEmployeeRecordSelection({...target,key:++employeeRecordSequence.current,account:draftOwner});
                    setProjectSelection({id:target.projectId,memberId:target.memberId});
                    setRailMaximized(false);setSurface("employee");setProjectPage(null);
                  }}
                  onViewArtifact={(source,path,record,taskTitle,protectedSource,backLabel)=>{
                    const context=railContextKey;
                    const onRevise=record&&employeeSessionReady&&projectSelection?.id===projectPage.id ? ()=>{
                      if(!employeeAccess.current.ready||railContext.current!==context)return;
                      prefillComposer(t("projectHome.modifyPrompt",{project:projectPage.title||projectPage.id,
                        task:taskTitle||record.task_id,id:record.id,source,path,sha:record.sha256}));
                    } : undefined;
                    setSourceArtifact({sessionId:source,path,key:Date.now(),context,registered:true,protectedSource,
                      provenance:record?.sha256,onRevise,returnTo:{label:backLabel,open:()=>{
                        if(railContext.current!==context)return;
                        setSourceArtifact(undefined);openProjectPage(projectPage.id);
                      }}});
                    setProjectPage(null);focusRailTab("artifacts");
                  }}
                  teamControls={employeeDetail?.project.id===projectPage.id&&subjectOfProjectDetail(employeeDetail,selectedEmployeeId)==="coordinator" && (
                    <EmployeePanel teamOnly detail={employeeDetail} subject="coordinator" memberId={selectedEmployeeId}
                      onOpenFace={tab=>{if(tab!=="project")focusRailTab(tab);}}
                      onOpenTask={id=>openProjectPage(projectPage.id,id)}
                      onOpenMember={memberId=>{setProjectSelection({id:projectPage.id,memberId});setProjectPage(null);}}
                      onAddMember={async (name, roleId) => {
                        const result=await addProjectMember(projectPage.id,{name,role_id:roleId});
                        if(result.ok)await refreshRailBoard();
                        return result;
                      }}
                      onRenameMember={async (memberId, name) => {
                        const result=await updateProjectMember(projectPage.id,memberId,{name});
                        if(result.ok)await refreshRailBoard();
                        return result;
                      }}
                      onRemoveMember={async memberId => {
                        const result=await removeProjectMember(projectPage.id,memberId);
                        if(result.ok)await refreshRailBoard();
                        return result;
                      }}
                    />
                  )}
                />
              </ProjectHomePanel>
            )}
            </div>
            {/* 立项弹窗（定稿 §四／§9.2）：名字／目标／人／角色／判据 ＋ 只创建(默认)／创建并运行。 */}
            <PromotionDialog
              open={promoteOpen}
              view={promotionViewOf(promotePlan)}
              choice={promoteChoice}
              busy={promoteBusy}
              error={promoteError}
              onChoice={setPromoteChoice}
              onConfirm={() => void confirmPromotion()}
              onClose={() => setPromoteOpen(false)}
            />
                  </div>
          <RightRail
            /* 统一显示区：会话／员工／超级助手同一份（Owner 23:1x）。 */
            active={surface === "session" && !railHidden}
            onLocalPreviewViewChange={setPreviewOpen}
            localPreview={preview?.running && preview.url ? {
              url: preview.url,
              onHide: () => { previewDismissed.current = true; },
              onStop: stopPreview,
            } : undefined}
            artifactIntent={sourceArtifact?.context===railContextKey?sourceArtifact:undefined}
            contentOnly={employeeSurface}
            hostsArtifacts={surface === "session"}
            onArtifactOutcome={(outcome) => { if (railContext.current === railContextKey && railSessionReady) reportArtifactOutcome(outcome); }}
            contextKey={railContextKey}
            startOnTools={!employeeSurface && !activeOpeningHistory && items.length === 0}
            sessionAvailable={railSessionReady && !!railSessionId}
            sessionStatus={employeeSurface ? t(!employeeSessionId ? "employeeView.sessionUnavailable" : employeeHistory?.status === "failed" ? "employeeView.loadFailed" : "employeeView.loading") : activeOpeningHistory ? t(activeOpeningHistory.status === "failed" ? "app.historyLoadFailed" : "common.loading") : undefined}
            projectArtifacts={employeeArtifacts}
            onRefreshProject={employeeSurface ? refreshRailBoard : undefined}
            sessionId={railSessionId}
            refreshKey={browserRefreshKey}
            toolNames={railSessionReady ? items.filter((i) => i.kind === "tool").map((i: any) => i.name) : []}
            /* **F-10 ①（2026-09-27）**：最右「计划」面＝**历史计划记录**——由本会话转录里历次
               `todo_write` 快照现算（`src/planHistory.ts`，只读投影、零新字段），**不再读那份活的 `todo`**。 */
            planHistory={railSessionReady ? planHistory : []}
            running={railSessionReady && running}
            onPreviewChange={(open) => { if (railContext.current === railContextKey) onArtifactPreview(open); }}
            showArtifacts={employeeSurface || agent === "cowork"}
            personaId={agent}
            projectScoped={isProjectScoped(personaOf(agent))}
            workspace={employeeSurface ? employeeDetail?.project.workspace || undefined : workspace || undefined}
            focusTab={focusTab?.context === railContextKey ? focusTab : undefined}
            onFocusTabConsumed={key => setFocusTab(current => current?.key === key ? undefined : current)}
            spaceLocked={employeeSurface || !!activeOpeningHistory || items.length > 0}
            onOpenIntegrations={() => setSurface("integrations")}
            model={model}
            turnNonce={kdnaTurnNonce}
            kdnaLoad={railSessionReady ? kdnaFact : {state:"loading",record:null}}
            onRetryKdna={reloadKdnaFact}
            onOpenPacks={() => {
              setKdnaLibraryKey((k) => k + 1);
              setSurface("kdna");
            }}
            onOpenKdnaCreate={() => setCreateKdnaOpen(true)}
            sessionKdna={railSessionReady ? sessionKdna : null}
            workJudgment={railSessionReady && regularWorkSessionSurface ? workJudgment?.receipt : undefined}
            onOpenWorkJudgment={openWorkJudgment}
            ephemeral={regularWorkSessionSurface ? ephemeral : false}
            soulMuted={regularWorkSessionSurface ? soulMuted : false}
            onToggleSoulMuted={regularWorkSessionSurface ? toggleSoulMuted : undefined}
            personalContextTrace={railSessionReady ? (livePersonalContextTrace ?? latestTraceFromItems.personalContextTrace) : null}
            readTrace={railSessionReady ? (liveReadTrace ?? latestTraceFromItems.readTrace) : null}
            onOpenCitation={openCitationInReader}
            turnKdna={railSessionReady ? turnKdna : null}
            kdnaPerTurnKnown={railSessionReady && kdnaPerTurnKnown}
            // Step 5 (D14/D16): the panel's own top strip (widen / close) and the artifact
            // rows' two actions (接着做 → the composer's prefill channel).
            // Step 12 (D23): …and the strip's width control is now the user's own drag plus a
            // Codex-style maximize; the two-stop switch it carried is retired.
            railWidth={railWidth}
            onResizeWidth={applyRailWidth}
            railMinWidth={railMinimum}
            railMaxWidth={railMaximum}
            railDefaultWidth={wideRailView ? previewDefaultWidth : RAIL_DEFAULT_W}
            railMaximized={railMaximized}
            onToggleMaximized={toggleRailMaximized}
            onClosePanel={() => setRailOpen(false)}
            onPrefill={(text, attachments) => { if (railContext.current === railContextKey && railSessionReady && railSessionId) prefillComposer(text, attachments); }}
            protectedSession={assistantConversation || employeeSurface}
            reviewCheckpointId={railSessionReady ? reviewCheckpointId : null}
            onTurnChangesRestored={(_result, mode) => {
              const access = accountAccess.current;
              const ownsConversation = () => access.ready && accountAccess.current === access &&
                railContext.current === railContextKey && currentSessionId.current === railSessionId &&
                transcriptHistory.current.account === draftOwner;
              // Navigation can reserve the new transcript before React renders its view.
              const openingSession = transcriptHistory.current.sessionId;
              if (!railSessionId || !ownsConversation() || (openingSession && openingSession !== railSessionId)) return;
              setBrowserRefreshKey((k) => k + 1);
              refreshSessionCheckpoints(railSessionId);
              if (mode !== "files_and_conversation") return;
              const ticket = beginTranscriptHistory(railSessionId);
              void getSessionMessages(railSessionId)
                .then((messages) => {
                  if (!ownsConversation() || !canApplyTranscriptHistory(ticket)) return;
                  turnTiming.clear();
                  setItems(itemsFromMessages(messages, modelLabels));
                  setUsage(applyCachedSessionLimits(railSessionId, usageFromMessages(messages)));
                })
                .catch(() => {});
            }}
          />
        </div>
      </div>
      </>
      )}
      </HudFactsProvider>
      </main>

      {/* Search from the conversation header. */}
      {createKdnaOpen && (
        <CreateKdnaModal
          onClose={() => setCreateKdnaOpen(false)}
          onStartConversation={startKdnaCreation}
          onManual={() => {
            setCreateKdnaOpen(false);
            setKdnaCreateKey((k) => k + 1);
            setSurface("kdna");
          }}
        />
      )}
      {searchOpen && (
        <SearchModal
          sessions={sessions}
          personas={personas ?? undefined}
          onSelect={(id, ws, ag) => {
            setSearchOpen(false);
            selectSession(id, ws, ag);
          }}
          onClose={() => setSearchOpen(false)}
        />
      )}
      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        sessions={sessions}
        currentSessionId={sessionId}
        onSelectSession={(id, ws, ag) => {
          setPaletteOpen(false);
          void selectSession(id, ws, ag);
        }}
        projects={paletteProjects}
        currentProjectId={projectSelection?.id}
        onSelectProject={(projectId) => {
          setPaletteOpen(false);
          setProjectSelection({ id: projectId });
          setSurface("employee");
        }}
        onQuickCapture={() => {
          setPaletteOpen(false);
          setQuickCaptureOpen(true);
        }}
        onNewTask={() => {
          setPaletteOpen(false);
          announceNewTask();
          startNewSession();
        }}
        onOpenBrowser={() => {
          setPaletteOpen(false);
          if (rawSurface !== "session") setSurface("session");
          focusRailTab("browser");
        }}
        onAttachJudgment={() => {
          setPaletteOpen(false);
          if (rawSurface !== "session") setSurface("session");
          setHudOpen(false);
          setJudgmentPanelSession(sessionId);
        }}
        workspacePath={workspace || undefined}
        onOpenWorkspace={() => {
          setPaletteOpen(false);
          openSpace();
        }}
        latestCheckpoint={latestTurnCheckpoint}
        onRewindLatestTurn={() => {
          setPaletteOpen(false);
          if (turnIndex.length > 0) setHistoryOpen(true);
          else openSettings("appearance");
        }}
        autonomyMode={(["discuss", "plan", "interactive", "auto"].includes(mode) ? mode : "interactive") as WorkspaceAutonomyMode}
        onChangeAutonomyMode={(nextMode) => {
          setPaletteOpen(false);
          changeMode(nextMode);
        }}
        onOpenMemory={() => {
          setPaletteOpen(false);
          openSettings("memory");
        }}
        onOpenSettings={() => {
          setPaletteOpen(false);
          openSettings("appearance");
        }}
        onOpenAssistant={() => {
          setPaletteOpen(false);
          void openAssistant();
        }}
        onOpenGoals={() => {
          setPaletteOpen(false);
          setSurface("goals");
        }}
        onOpenEmployees={() => {
          setPaletteOpen(false);
          setSurface("employees");
        }}
        onOpenAudit={() => {
          setPaletteOpen(false);
          setSurface("audit");
        }}
        onOpenKdnaDomains={() => {
          setPaletteOpen(false);
          setKdnaAssetRequest((value) => ({ key: value.key + 1, view: "manage", scope: kdnaScope }));
          setSurface("kdna");
        }}
        onOpenKdnaInsights={() => {
          setPaletteOpen(false);
          setKdnaAssetRequest((value) => ({ key: value.key + 1, view: "manage", scope: kdnaScope }));
          setSurface("kdna");
        }}
      />
      <QuickCaptureModal
        open={quickCaptureOpen}
        onClose={() => setQuickCaptureOpen(false)}
        workspaceLabel={workspace ? baseName(workspace) : undefined}
        onSaveNote={async (text) => {
          const res = await createNote({ text, domain_id: null, origin: "quick_capture" });
          if (res.ok) {
            window.dispatchEvent(new CustomEvent("coworker:notes-updated"));
            if ((res.soul_candidates_added || 0) > 0) {
              setSoulCandidateCount((c) => Math.max(c, res.soul_candidates_added || 0));
              window.dispatchEvent(new CustomEvent("coworker:soul-candidates-updated"));
            }
            return { ok: true };
          }
          return { ok: false, error: res.error || t("quickCapture.submitFailed") };
        }}
        onSaveMemory={async (text) => {
          try {
            const res = await createUnifiedMemory({ category: "preference", content: text });
            if (res.ok) {
              window.dispatchEvent(new CustomEvent("coworker:memory-updated"));
              return { ok: true };
            }
          } catch {
            // Fall back to legacy personal memory endpoint when sidecar lacks unified route.
          }
          return savePersonalMemory(text);
        }}
        onSubmitTask={(text) => {
          if (
            surface === "session" &&
            !assistantConversation &&
            !employeeSurface &&
            connected &&
            modeReady &&
            !running
          ) {
            const sent = send(text);
            if (!sent) return { ok: false, error: t("quickCapture.submitFailed") };
            return { ok: true };
          }
          const targetSessionId = startNewSession("cowork");
          pendingPromptRef.current = { sessionId: targetSessionId, text };
          return { ok: true };
        }}
        onSavePreference={(text) => savePersonalMemory(text)}
      />
      <ChatHistoryMemoryDrawer
        open={chatDrawerOpen}
        initialTab={chatDrawerTab}
        onClose={() => setChatDrawerOpen(false)}
        sessions={sessions}
        activeSessionId={sessionId}
        onSelectSession={(id, ws, ag) => {
          void selectSession(id, ws, ag);
        }}
        onRenameSession={renameConversation}
        onDeleteSession={deleteConversation}
        onOpenNotes={openNotesScreen}
      />
      {feedbackSheet && (
        <FeedbackToJudgmentSheet
          open
          taskId={feedbackSheet.taskId}
          turnId={feedbackSheet.turnId}
          feedbackText={feedbackSheet.feedbackText}
          assetId={feedbackSheet.assetId}
          assetVersion={feedbackSheet.assetVersion}
          judgmentId={feedbackSheet.judgmentId}
          onClose={() => setFeedbackSheet(null)}
          onConfirmed={() => {
            setFeedbackSheet(null);
            reloadKdnaFact();
          }}
          onOpenInStudio={(seed) => {
            setFeedbackSheet(null);
            openCreationStudioWithSeed(seed);
          }}
        />
      )}

      {!booting && !wallChecking && !onboarding && folderGateNeeded && surface === "session" && (
        <FolderGate
          create={gateCreate}
          onChoose={(path) => chooseWorkspace(path)}
          onCancel={
            workspace
              ? () => {
                  setShowGate(false);
                  setGateCreate(false);
                }
              : undefined
          }
        />
      )}
      {workspaceTrustRequest && (
        <WorkspaceTrustPrompt
          request={workspaceTrustRequest}
          onClose={() => setWorkspaceTrustRequest(null)}
        />
      )}
    </div>
  );
}

function isPromptItem(item: Item): item is Extract<Item, { kind: "approval" | "dirreq" | "planreq" | "question" }> {
  return ["approval", "dirreq", "planreq", "question"].includes(item.kind);
}

function readPromptIdentity(data: Partial<PromptIdentity>, kind: PromptKind, sessionId: string): PromptIdentity | undefined {
  if (!["approval", "question", "directory", "plan"].includes(kind) ||
      data.prompt_kind !== kind || data.session_id !== sessionId ||
      typeof data.prompt_id !== "string" || !data.prompt_id.trim()) return undefined;
  return { prompt_id: data.prompt_id, prompt_kind: kind, session_id: sessionId };
}

function promptKey(prompt?: PromptIdentity): string {
  return prompt ? JSON.stringify([prompt.session_id, prompt.prompt_kind, prompt.prompt_id]) : "unbound";
}

function samePrompt(left: PromptIdentity | undefined, right: PromptIdentity): boolean {
  return !!left && promptKey(left) === promptKey(right);
}

function resolvePrompt(item: Item, identity: PromptIdentity, resolution: unknown): Item {
  if (!isPromptItem(item) || !samePrompt(item.prompt, identity) || isResolvedPrompt(item)) return item;
  if (item.kind === "approval") {
    const decisions: Record<string, ApprovalDecision> = { allow: "once", once: "once", always: "always_tool",
      always_tool: "always_tool", always_command: "always_command", always_task: "always_task",
      project_scope: "project_scope", deny: "deny" };
    const decision = typeof resolution === "string" && Object.prototype.hasOwnProperty.call(decisions, resolution) ? decisions[resolution] : undefined;
    return decision ? { ...item, resolved: decision } : item; // Unknown is never rendered as approved.
  }
  if (item.kind === "question") return typeof resolution === "string" ? { ...item, resolved: resolution, answered: true } : item;
  if (typeof resolution === "string") {
    try { resolution = JSON.parse(resolution); } catch { return item; }
  }
  if (!resolution || typeof resolution !== "object") return item;
  const value = resolution as { granted?: unknown; approved?: unknown };
  if (item.kind === "dirreq" && typeof value.granted === "boolean")
    return { ...item, resolved: value.granted ? "granted" : "denied" };
  if (item.kind === "planreq" && typeof value.approved === "boolean")
    return { ...item, resolved: value.approved ? "approved" : "rejected" };
  return item;
}

function isResolvedPrompt(item: Extract<Item, { kind: "approval" | "dirreq" | "planreq" | "question" }>): boolean {
  return !!item.resolved || (item.kind === "question" && item.answered === true);
}

function acceptedPlanMode(resolution: unknown): "interactive" | "auto" | undefined {
  if (typeof resolution === "string") {
    try { resolution = JSON.parse(resolution); }
    catch { return undefined; } // A malformed acknowledgement is not proof of a mode change.
  }
  if (!resolution || typeof resolution !== "object") return undefined;
  const value = resolution as { approved?: unknown; mode?: unknown };
  return value.approved === true && (value.mode === "interactive" || value.mode === "auto") ? value.mode : undefined;
}
