import type { Attachment, GroupedQuestion, QuestionOption, SessionInfo, WsEvent } from "./types";
import type { StudioDocument } from "./components/KdnaStudioTypes";
import type { DeliverableStack, ReviewEvidenceChip } from "./api/projectDeliverables";
import type { ProtectedTaskAuthorizationRequest } from "./api/protectedTask";
import i18n from "./i18n";
import { sanitizeProviderError } from "./providers/errorSanitize";
export { MODELS_CHANGED, announceModelsChanged } from "./modelEvents";
export { sanitizeProviderError };

declare const __COWORKER_DEV_TOKEN__: string;

// Endpoint resolution order: runtime-injected globals (Tauri sets `window.__COWORKER_HTTP__`
// for its dynamically-chosen sidecar port) → Vite env → the 127.0.0.1:8765 dev default. This
// keeps a single codebase: browser `npm run dev` hits 8765; the desktop shell hits its sidecar.
const httpBase = (): string =>
  (globalThis as any).__COWORKER_HTTP__ ||
  (import.meta as any).env?.VITE_COWORKER_HTTP ||
  "http://127.0.0.1:8765";
const wsBase = (): string =>
  (globalThis as any).__COWORKER_WS__ ||
  (import.meta as any).env?.VITE_COWORKER_WS ||
  "ws://127.0.0.1:8765";
const apiToken = (): string =>
  (globalThis as any).__COWORKER_API_TOKEN__ ||
  (import.meta as any).env?.VITE_COWORKER_API_TOKEN ||
  (typeof __COWORKER_DEV_TOKEN__ === "string" ? __COWORKER_DEV_TOKEN__ : "");

export function getSidecarReadConnection() {
  return { httpBase: httpBase(), authToken: apiToken };
}

let assistantContext = "";
export const ASSISTANT_CONTEXT_CHANGED = "coworker:assistant-context-changed";
const assistantSessions = new Set<string>();
let assistantConversation: {session_id:string;workspace?:string} | undefined;
const assistantBlobs = new Set<string>();
export function setAssistantContext(context = "") {
  const changed = context !== assistantContext;
  if (changed) {
    assistantSessions.clear();
    assistantConversation = undefined;
    for (const url of assistantBlobs) URL.revokeObjectURL(url);
    assistantBlobs.clear();
  }
  assistantContext = context;
  if (changed && typeof window !== "undefined") window.dispatchEvent(new Event(ASSISTANT_CONTEXT_CHANGED));
}
export function isAssistantSession(id: string) { return assistantSessions.has(id); }
export function knownAssistantConversation(context: string) { return context === assistantContext ? assistantConversation : undefined; }

// All local REST calls pass through this module, so a module-local wrapper applies launch
// authentication without asking every endpoint helper to remember the security header.
const fetch = (
  input: RequestInfo | URL,
  init: RequestInit = {},
): Promise<Response> => {
  const headers = new Headers(init.headers);
  const token = apiToken();
  if (token) headers.set("X-Kdna-Work-Token", token);
  if (assistantContext) headers.set("X-Assistant-Context", assistantContext);
  return globalThis.fetch(input, { ...init, headers });
};

const openWebSocket = (url: string): WebSocket => {
  const token = apiToken();
  return token
    ? new WebSocket(url, ["kdna-work", token])
    : new WebSocket(url);
};

/** **一个"连不上"的替身**（2026-09-27）：URL 本身不成立时（`new WebSocket` 会抛）用它顶住 `this.ws`，
 *  让**既有**那条"断开／重连"的呈现去说话（`handlers.onClose?.()`）——**不许把整页打崩**。
 *  它不新增任何界面元素或文案：`readyState = CLOSED` ⇒ 既有的早退分支照常（`send`／`close` 都不会炸）。 */
function unreachableSocket(): WebSocket {
  const noop = () => {};
  return {
    readyState: 3, // CLOSED
    onmessage: null, onopen: null, onclose: null, onerror: null,
    send: noop, close: noop, addEventListener: noop, removeEventListener: noop,
    dispatchEvent: () => false,
  } as unknown as WebSocket;
}

export interface Health {
  status: string;
  default_workspace: string | null;
  model: string;
}

export interface RecentWorkspace {
  path: string;
  name: string;
  exists: boolean;
}

export interface WorkspaceCommandTrust {
  workspace: string;
  requested_commands: string[];
  trusted: boolean;
  required: boolean;
  exists?: boolean;
}

export async function getHealth(): Promise<Health> {
  const res = await fetch(`${httpBase()}/v1/health`);
  return res.json();
}

export interface SuperAssistantIdentity {
  id: string;
  name: string;
  created_at: number;
  updated_at: number;
}
export interface SuperAssistantSnapshot {
  ok: true;
  authenticated: boolean;
  identity: SuperAssistantIdentity | null;
  context?: string;
  capabilities?: { conversation: boolean; memory: boolean; judgment: boolean; learning: boolean; delegation?: boolean };
}
const isAssistantIdentity = (v: any): v is SuperAssistantIdentity =>
  !!v && typeof v.id === "string" && /^sa-[a-f0-9]{32}$/.test(v.id) &&
  typeof v.name === "string" && v.name.trim().length > 0 &&
  typeof v.created_at === "number" && typeof v.updated_at === "number";

export async function getSuperAssistant(): Promise<SuperAssistantSnapshot> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8000);
  try {
    const response = await fetch(`${httpBase()}/v1/super-assistant`, { cache: "no-store", signal: controller.signal });
    const data = await response.json();
    if (!response.ok || data?.ok !== true || typeof data.authenticated !== "boolean" ||
        (data.identity !== null && !isAssistantIdentity(data.identity)) ||
        (!data.authenticated && data.identity !== null) ||
        (data.authenticated && typeof data.context !== "string")) throw new Error("assistant_unavailable");
    return data;
  } finally { clearTimeout(timeout); }
}

export async function nameSuperAssistant(name: string, context: string, id?: string): Promise<SuperAssistantIdentity> {
  const response = await fetch(`${httpBase()}/v1/super-assistant`, {
    method: id ? "PATCH" : "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(id ? { name, id, context } : { name, context }), cache: "no-store",
  });
  const data = await response.json();
  if (!response.ok) refreshRejectedAssistantContext(data, context);
  if (!response.ok || data?.ok !== true || !isAssistantIdentity(data.identity)) throw new Error("assistant_save_failed");
  return data.identity;
}

function refreshRejectedAssistantContext(data: any, submittedContext: string) {
  // A sidecar restart can revoke the in-memory lease while the ordinary session
  // remains connected. Recheck only the still-current request's lease and never
  // replay the mutation on a fresh context.
  if (data?.code === "account_context_changed" && submittedContext && submittedContext === assistantContext)
    announceWallRecheck();
}

export async function createAssistantSession(context: string): Promise<string> {
  const response = await fetch(`${httpBase()}/v1/super-assistant/sessions`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ context }),
  });
  const data = await response.json();
  if (!response.ok) refreshRejectedAssistantContext(data, context);
  if (!response.ok || !data.ok || typeof data.session_id !== "string" || context !== assistantContext)
    throw new Error("assistant_session_unavailable");
  assistantSessions.add(data.session_id);
  return data.session_id;
}

export async function getAssistantSessions(): Promise<SessionInfo[]> {
  const context = assistantContext;
  const response = await fetch(`${httpBase()}/v1/super-assistant/sessions`, { cache: "no-store" });
  const data = await response.json();
  if (!response.ok) refreshRejectedAssistantContext(data, context);
  if (!response.ok || context !== assistantContext) throw new Error("assistant_session_unavailable");
  const sessions: SessionInfo[] = data.sessions || [];
  for (const row of sessions) assistantSessions.add(row.session_id);
  return sessions;
}

export async function openAssistantConversation(context: string): Promise<{session_id: string; workspace?: string}> {
  const data = await phoneRequest("conversation", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({context})});
  if (typeof data.session_id !== "string") throw new Error("assistant_session_unavailable");
  assistantSessions.add(data.session_id);
  assistantConversation = {session_id:data.session_id,workspace:data.workspace};
  return data;
}
export interface AssistantEntry {
  id:string; kind:"plan" | "memory"; title:string; content:string; due_at:string;
  status:"active" | "completed" | "cancelled"; revision:string; created_at:number; updated_at:number;
}
export type AssistantEntryDraft = Pick<AssistantEntry,"kind" | "title" | "content" | "due_at" | "status">;
export async function getAssistantWorkspace():Promise<AssistantEntry[]> {
  const data = await phoneRequest("workspace");
  if (!Array.isArray(data.entries)) throw new Error("workspace_unavailable");
  return data.entries;
}
export interface SuperAssistantActivityItem {
  id: string;
  kind: "session" | "plan" | "automation" | string;
  title: string;
  status: string;
  updated_at: string | number | null;
}
export interface SuperAssistantStatus {
  ok: boolean;
  identity: SuperAssistantIdentity | null;
  local_mode: boolean;
  authenticated: boolean;
  machine: {
    hostname: string;
    os: string;
    arch: string;
  };
  model: {
    model: string | null;
    label: string | null;
    ready: boolean;
    has_key: boolean;
    connected_providers: string[];
  };
  workspace: {
    current: string | null;
    base_space: string | null;
  };
  counts: {
    active_plans: number;
    assistant_memories: number;
    local_memories: number;
    active_automations: number;
    pending_inbox: number;
    active_projects: number;
    paired_devices: number;
  };
  recent_activity: SuperAssistantActivityItem[];
}
export async function getSuperAssistantStatus(): Promise<SuperAssistantStatus> {
  const context = assistantContext;
  const response = await fetch(`${httpBase()}/v1/super-assistant/status`, { cache: "no-store" });
  const data = await response.json();
  if (!response.ok) refreshRejectedAssistantContext(data, context);
  if (context !== assistantContext || !response.ok || data?.ok !== true)
    throw new Error(typeof data?.code === "string" ? data.code : "assistant_status_unavailable");
  return data as SuperAssistantStatus;
}
export async function saveAssistantEntry(draft:AssistantEntryDraft, entry?:AssistantEntry):Promise<AssistantEntry> {
  return (await phoneRequest(`workspace${entry ? "/"+encodeURIComponent(entry.id) : ""}`, {
    method:entry ? "PATCH" : "POST", headers:{"Content-Type":"application/json"},
    body:JSON.stringify({...draft, ...(entry ? {revision:entry.revision} : {})}),
  })).entry;
}
export async function deleteAssistantEntry(entry:AssistantEntry):Promise<void> {
  await phoneRequest(`workspace/${encodeURIComponent(entry.id)}`, {method:"DELETE",headers:{"Content-Type":"application/json"},body:JSON.stringify({revision:entry.revision})});
}

export interface AssistantProjectAuthority {
  project_id:string;title:string;workspace:string;execution_policy:"ask"|"project-local-trusted";
  running:boolean;phase:"implementation"|"review"|null;can_revoke:boolean;
  scope:{writable_roots:string[];read_only_roots:string[];network:string;backend:string}|null;
}
export async function getAssistantProjectAuthorities():Promise<AssistantProjectAuthority[]> {
  const context=assistantContext;
  const response=await fetch(`${httpBase()}/v1/super-assistant/project-authorities`,{cache:"no-store"});
  const data=await response.json();
  if(context!==assistantContext||!response.ok||!Array.isArray(data.projects))throw new Error("project_authorities_unavailable");
  if(!data.projects.every((row:any)=>row&&typeof row.project_id==="string"&&typeof row.title==="string"&&typeof row.workspace==="string"&&typeof row.running==="boolean"&&["ask","project-local-trusted"].includes(row.execution_policy)&&typeof row.can_revoke==="boolean"))throw new Error("project_authorities_unavailable");
  return data.projects;
}
export async function revokeAssistantProjectAuthority(projectId:string):Promise<void> {
  const context=assistantContext;
  const response=await fetch(`${httpBase()}/v1/super-assistant/project-authorities/${encodeURIComponent(projectId)}/revoke`,{
    method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({context}),cache:"no-store",
  });
  const data=await response.json();
  if(!response.ok)refreshRejectedAssistantContext(data,context);
  if(context!==assistantContext||!response.ok||data.ok!==true||data.project_id!==projectId||data.execution_policy!=="ask")throw new Error("project_authority_revoke_unconfirmed");
}
export async function grantAssistantProjectAuthority(projectId:string):Promise<void> {
  const context=assistantContext;
  const response=await fetch(`${httpBase()}/v1/super-assistant/project-authorities/${encodeURIComponent(projectId)}/grant`,{
    method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({context}),cache:"no-store",
  });
  const data=await response.json();
  if(!response.ok)refreshRejectedAssistantContext(data,context);
  if(context!==assistantContext||!response.ok||data.ok!==true||data.project_id!==projectId||data.execution_policy!=="project-local-trusted")throw new Error("project_authority_grant_unconfirmed");
}
export interface AssistantProjectUpdate {
  id:string;project_id:string;title:string;task_id:string;attempt_id:string|null;
  phase:"coordination"|"implementation"|"review"|"review_reported"|"reported";state:"queued"|"running"|"reported"|"interrupted";
  summary:string;review_status:"assessment_recorded"|"needs_work"|"unverified"|null;accepted:false;
  owner_decision?: { attempt: string; status: "accepted" | "returned" | "partial";
    accepted: number; returned: number; undecided: number };
  waiting_for:{item_id:string;kind:string;title:string}[];
  activity?: {status:"starting"|"working"|"between"|"stepFailed"|"finishing"|"problem"; tool?:string} | null;
  // WF-30: why the last execution stopped (the record's own words, never a canned sentence) and
  // the one action that continues the project. Optional on purpose — a backend that does not send
  // them yet simply renders a row without them, so the two sides can be updated separately.
  failed_reason?:string|null;
  next_action?:{action:string;project_id:string;task_id:string}|null;
}
export async function getAssistantProjectUpdates():Promise<AssistantProjectUpdate[]> {
  const context=assistantContext;
  const response=await fetch(`${httpBase()}/v1/super-assistant/project-updates`,{cache:"no-store"});
  const data=await response.json();
  if(context!==assistantContext||!response.ok||!Array.isArray(data.updates)||!data.updates.every((row:any)=>row&&typeof row.project_id==="string"&&typeof row.task_id==="string"&&typeof row.title==="string"&&typeof row.summary==="string"&&["implementation","review","review_reported","reported"].includes(row.phase)&&["queued","running","reported","interrupted"].includes(row.state)&&[null,"assessment_recorded","needs_work","unverified"].includes(row.review_status)&&row.accepted===false&&Array.isArray(row.waiting_for)))throw new Error("project_updates_unavailable");
  return data.updates;
}

export interface AssistantPhoneDevice {
  device_id: string; display_name: string; platform: string; state: string;
  consent_state: "ungranted" | "authorized" | "revoked" | "expired"; revision: string;
}
export interface AssistantPhoneTask extends DispatchedTask {
  inbox_item_id: string; delivery_pending: boolean; delivery_retired: boolean;
}
export interface AssistantPhoneRequest { device_id: string; revision: string; task_id: string; text: string }
async function phoneRequest(path: string, init?: RequestInit) {
  const context = assistantContext;
  if (!context) throw new Error("account_context_changed");
  const response = await fetch(`${httpBase()}/v1/super-assistant/${path}`, { ...init, cache: "no-store" });
  const data = await response.json();
  if (context !== assistantContext) throw new Error("account_context_changed");
  if (!response.ok) {
    refreshRejectedAssistantContext(data, context);
    throw new Error(typeof data.code === "string" ? data.code : "assistant_phone_unavailable");
  }
  if (data?.ok !== true) throw new Error("assistant_phone_unavailable");
  return data;
}
export async function getAssistantPhoneDevices(): Promise<AssistantPhoneDevice[]> {
  return (await phoneRequest("devices")).devices;
}
export async function changeAssistantPhoneConsent(device: AssistantPhoneDevice, revoke = false): Promise<AssistantPhoneDevice> {
  return (await phoneRequest(`devices/${encodeURIComponent(device.device_id)}/grant`, {
    method: revoke ? "DELETE" : "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ revision: device.revision }),
  })).device;
}
export async function getAssistantPhoneTasks(deviceId: string): Promise<AssistantPhoneTask[]> {
  return (await phoneRequest(`tasks?device_id=${encodeURIComponent(deviceId)}`)).tasks;
}
export async function createAssistantPhoneTask(request: AssistantPhoneRequest): Promise<{created: boolean; task: AssistantPhoneTask}> {
  return phoneRequest("tasks", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request) });
}

export async function getRecentWorkspaces(): Promise<RecentWorkspace[]> {
  const res = await fetch(`${httpBase()}/v1/workspaces/recent`);
  return (await res.json()).workspaces ?? [];
}

/** Ask the LOCAL sidecar to open the OS folder picker — the browser GUI can't obtain absolute
 * paths from web file dialogs. Blocks until the user picks or cancels; null on cancel/unavailable. */
export async function pickFolderViaServer(reportErrors = false): Promise<string | null> {
  try {
    const res = await fetch(`${httpBase()}/v1/workspaces/pick`, { method: "POST" });
    const d = await res.json();
    if (reportErrors && (!res.ok || (!d.ok && !d.canceled))) throw new Error(d.error || i18n.t("api.httpStatus", { status: res.status }));
    return d.ok && d.path ? d.path : null;
  } catch (error) {
    if (reportErrors) throw error;
    return null;
  }
}

export async function openWorkspace(
  path: string,
  create = false,
): Promise<{
  path: string;
  ok: boolean;
  error?: string;
  git_branch?: string | null;
  command_trust?: WorkspaceCommandTrust;
}> {
  const res = await fetch(`${httpBase()}/v1/workspaces/open`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path, create }),
  });
  return res.json();
}

export async function getTrustedWorkspaces(): Promise<WorkspaceCommandTrust[]> {
  const res = await fetch(`${httpBase()}/v1/workspaces/trusted`);
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  return (await res.json()).workspaces ?? [];
}

export async function setWorkspaceTrusted(
  path: string,
  trusted: boolean,
): Promise<{ ok: boolean; error?: string } & WorkspaceCommandTrust> {
  const res = await fetch(`${httpBase()}/v1/workspaces/trust`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path, trusted }),
  });
  return res.json();
}

export async function getSessions(workspace?: string): Promise<SessionInfo[]> {
  const context = assistantContext;
  const q = workspace ? `?workspace=${encodeURIComponent(workspace)}` : "";
  const res = await fetch(`${httpBase()}/v1/sessions${q}`);
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  const sessions: SessionInfo[] = (await res.json()).sessions;
  if (!Array.isArray(sessions)) throw new Error(i18n.t("api.providerNoResponse"));
  if (context !== assistantContext) throw new Error("account_context_changed");
  for (const row of sessions) if (row.assistant_id) assistantSessions.add(row.session_id);
  return sessions;
}

export interface SessionGrantSnapshot {
  ok: true;
  session_id: string;
  mode: PermissionMode;
  running: boolean;
  tools: string[];
  commands: string[];
}

export class SessionGrantsError extends Error {
  constructor(message: string, public status: number, public code: string) {
    super(message);
    this.name = "SessionGrantsError";
  }
}

async function readSessionGrants(res: Response, sessionId: string): Promise<SessionGrantSnapshot> {
  const body = await res.json();
  if (!res.ok || body?.ok !== true) {
    throw new SessionGrantsError(
      // R3 语言一致：客户端**不发明英文句**。服务器给了 error 就用它（那是产品自己的话），
      // 没给就留空 —— 由界面用 `sessionGrants.failed` 说产品的话，而不是把引擎/传输的英文
      // 直接摆到人眼前（该兜底句原先正是这么上屏的，见 SessionGrants.tsx 的 `fail()`）。
      typeof body?.error === "string" ? body.error : "",
      res.status, typeof body?.code === "string" ? body.code : "invalid_response",
    );
  }
  const strings = (value: unknown): value is string[] =>
    Array.isArray(value) && value.every((item) => typeof item === "string" && item.length > 0);
  if (body.session_id !== sessionId || !isPermissionMode(body.mode) ||
      typeof body.running !== "boolean" || !strings(body.tools) || !strings(body.commands)) {
    throw new SessionGrantsError("", res.status, "invalid_response");
  }
  return body;
}

export async function getSessionGrants(sessionId: string): Promise<SessionGrantSnapshot> {
  return readSessionGrants(await fetch(`${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/grants`,
    { cache: "no-store", redirect: "error" }), sessionId);
}

export async function revokeSessionGrant(
  sessionId: string, kind: "tool" | "command", value: string,
): Promise<SessionGrantSnapshot> {
  if (typeof value !== "string" || value.length === 0 || (kind !== "tool" && kind !== "command")) {
    throw new Error(i18n.t("api.grantInvalid"));
  }
  const snapshot = await readSessionGrants(await fetch(`${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/grants/revoke`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ kind, value }), redirect: "error",
  }), sessionId);
  if (snapshot[kind === "tool" ? "tools" : "commands"].includes(value)) {
    throw new SessionGrantsError("", 200, "invalid_response");
  }
  return snapshot;
}

export interface BoundedWorkOffer {
  attempt_id: string; context_id: string; prompt_id: string;
  project_id: string; member_id: string; member_name: string; work_title: string;
  root: string; action_classes: string[]; ttl_seconds: number;
}
export interface BoundedWorkSnapshot {
  ok: true; session_id: string; available: boolean; reason?: string;
  offer: BoundedWorkOffer | null;
  bounded_work: {
    attempt_id: string; context_id: string; active: boolean; work_title: string; member_name: string;
    contract: { root: string; expires_at: number; project_id: string; member_id: string; attempt_id: string; action_classes: string[] };
  } | null;
}
export interface ProjectBoundedWorkSnapshot { ok: true; project_id: string; rows: BoundedWorkSnapshot[] }
export class BoundedWorkError extends Error {
  constructor(public code: string, public status = 0) { super(code); this.name = "BoundedWorkError"; }
}
export function isProjectEmployeeSession(sessionId: string): boolean {
  return /^p[0-9a-f]{12}#[^#]+#.+$/.test(sessionId);
}
const workText = (value: unknown): value is string => typeof value === "string" && value.trim().length > 0;
const workClasses = (value: unknown): value is string[] => Array.isArray(value) && value.length > 0 &&
  value.every((entry) => ["read", "compute", "write", "check", "small_edit"].includes(entry));

function validateBoundedWork(body: any, sessionId: string): BoundedWorkSnapshot {
  const [projectId, memberId] = sessionId.split("#");
  const invalid = () => { throw new BoundedWorkError("invalid_response"); };
  if (!isProjectEmployeeSession(sessionId) || body?.ok !== true || body.session_id !== sessionId ||
      typeof body.available !== "boolean" || (body.reason !== undefined && typeof body.reason !== "string") ||
      !(body.offer === null || typeof body.offer === "object") ||
      !(body.bounded_work === null || typeof body.bounded_work === "object")) invalid();
  const offer = body.offer;
  if (offer !== null && (!workText(offer.attempt_id) || !workText(offer.context_id) || !workText(offer.prompt_id) ||
      offer.project_id !== projectId || offer.member_id !== memberId || !workText(offer.member_name) ||
      !workText(offer.work_title) || !workText(offer.root) || !offer.root.startsWith("/") ||
      !workClasses(offer.action_classes) || offer.ttl_seconds !== 1800)) invalid();
  if (body.available !== (offer !== null)) invalid();
  const work = body.bounded_work;
  if (work !== null) {
    const contract = work.contract;
    if (!workText(work.attempt_id) || !workText(work.context_id) || typeof work.active !== "boolean" ||
        !workText(work.work_title) || !workText(work.member_name) || !contract ||
        !workText(contract.root) || !contract.root.startsWith("/") ||
        typeof contract.expires_at !== "number" || !Number.isFinite(new Date(contract.expires_at * 1000).getTime()) ||
        contract.project_id !== projectId || contract.member_id !== memberId ||
        contract.attempt_id !== work.attempt_id || !workClasses(contract.action_classes)) invalid();
    if (offer && (offer.attempt_id !== work.attempt_id || offer.context_id !== work.context_id)) invalid();
  }
  return body;
}
async function readBoundedWork(res: Response): Promise<any> {
  let body: any;
  try { body = await res.json(); } catch { throw new BoundedWorkError("invalid_response", res.status); }
  if (!res.ok || body?.ok !== true) throw new BoundedWorkError(typeof body?.code === "string" ? body.code : "request_failed", res.status);
  return body;
}
const boundedWorkUrl = (sessionId: string) => {
  if (!isProjectEmployeeSession(sessionId)) throw new BoundedWorkError("not_project_employee");
  return `${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/bounded-work`;
};
export async function getSessionBoundedWork(sessionId: string): Promise<BoundedWorkSnapshot> {
  return validateBoundedWork(await readBoundedWork(await fetch(boundedWorkUrl(sessionId), { cache: "no-store", redirect: "error" })), sessionId);
}
export async function grantSessionBoundedWork(sessionId: string, offer: BoundedWorkOffer): Promise<BoundedWorkSnapshot & { approval_resolved: boolean; accepted_work?: BoundedWorkSnapshot["bounded_work"] }> {
  validateBoundedWork({ ok: true, session_id: sessionId, available: true, offer, bounded_work: null }, sessionId);
  const body = await readBoundedWork(await fetch(`${boundedWorkUrl(sessionId)}/grant`, {
    method: "POST", headers: { "Content-Type": "application/json" }, redirect: "error",
    body: JSON.stringify({ attempt_id: offer.attempt_id, context_id: offer.context_id, prompt_id: offer.prompt_id }),
  }));
  const snapshot = validateBoundedWork(body, sessionId);
  const work: BoundedWorkSnapshot["bounded_work"] = body.accepted_work ?? snapshot.bounded_work;
  if (body.accepted_work !== undefined && body.accepted_work !== null) validateBoundedWork({
    ok: true, session_id: sessionId, available: false, offer: null, bounded_work: body.accepted_work,
  }, sessionId);
  const sameWork = (candidate: NonNullable<BoundedWorkSnapshot["bounded_work"]>) => candidate.attempt_id === offer.attempt_id &&
    candidate.context_id === offer.context_id && candidate.work_title === offer.work_title && candidate.member_name === offer.member_name &&
    candidate.contract.root === offer.root && candidate.contract.action_classes.length === offer.action_classes.length &&
    candidate.contract.action_classes.every((entry) => offer.action_classes.includes(entry));
  if (typeof body.approval_resolved !== "boolean" || !work || !sameWork(work) ||
      (snapshot.bounded_work && !sameWork(snapshot.bounded_work)) ||
      (snapshot.offer && (snapshot.offer.attempt_id !== offer.attempt_id || snapshot.offer.context_id !== offer.context_id || snapshot.offer.prompt_id !== offer.prompt_id))) throw new BoundedWorkError("source_changed");
  return body;
}
export async function revokeSessionBoundedWork(sessionId: string, attemptId: string, contextId: string): Promise<BoundedWorkSnapshot> {
  if (!workText(attemptId) || !workText(contextId)) throw new BoundedWorkError("invalid_request");
  const snapshot = validateBoundedWork(await readBoundedWork(await fetch(`${boundedWorkUrl(sessionId)}/revoke`, {
    method: "POST", headers: { "Content-Type": "application/json" }, redirect: "error",
    body: JSON.stringify({ attempt_id: attemptId }),
  })), sessionId);
  const work = snapshot.bounded_work;
  if ((work && (work.active || work.attempt_id !== attemptId || work.context_id !== contextId)) ||
      (snapshot.offer && (snapshot.offer.attempt_id !== attemptId || snapshot.offer.context_id !== contextId))) throw new BoundedWorkError("source_changed");
  return snapshot;
}
export async function getProjectBoundedWork(projectId: string): Promise<ProjectBoundedWorkSnapshot> {
  if (!/^p[0-9a-f]{12}$/.test(projectId)) throw new BoundedWorkError("not_project");
  const body = await readBoundedWork(await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/bounded-work`, { cache: "no-store", redirect: "error" }));
  if (body.project_id !== projectId || !Array.isArray(body.rows)) throw new BoundedWorkError("invalid_response");
  const seen = new Set<string>();
  for (const row of body.rows) {
    if (typeof row?.session_id !== "string" || !row.session_id.startsWith(`${projectId}#`) || seen.has(row.session_id)) throw new BoundedWorkError("invalid_response");
    validateBoundedWork(row, row.session_id); seen.add(row.session_id);
  }
  return body;
}

// A structured connector-delivered inbound message (§3.1). Attached to the user message it framed,
// for display only — the model still sees the framed `content`; this drives the ConnectorMessageCard.
export interface MessageSource {
  connector: string; // platform id, e.g. "slack"
  kind: "channel" | "dm";
  channel_id: string; // e.g. "C0BD7KZ1AH5"
  channel_name: string; // resolved; may equal the id (e.g. "#ocw-test")
  sender_id: string;
  sender_name: string; // resolved; may equal the id
  ts: number; // epoch seconds
  text: string; // the RAW message (what the card shows)
}

// A transcript message from GET /v1/sessions/{id}/messages. Kept permissive (open shape) because
// itemsFromMessages reads several role-specific fields; `source` is the optional connector sidecar.
export interface ConversationMessage {
  role: string;
  content?: any;
  tool_calls?: any[];
  tool_call_id?: string;
  artifact_reply_id?: string | null;
  artifact_paths?: string[];
  artifact_linked_writes?: import("./types").LinkedArtifactWrite[];
  source?: MessageSource;
  // Token counts for the round-trip that produced an assistant message
  // ({model, input, output, cache_read, cache_write}); absent on older servers.
  usage?: import("./types").TurnUsage;
  // Compact body-free per-turn KDNA judgment attribution persisted on assistant messages.
  kdna?: Record<string, unknown> | null;
  read_trace?: import("./types").ReadTrace | null;
  personal_context_trace?: import("./types").PersonalContextTrace | null;
  [key: string]: any;
}

export interface SessionHistory {
  messages: ConversationMessage[];
  response_revision: string | null;
  latest_response: {text: string; ts: number | null} | null;
}

export async function getSessionHistory(sessionId: string): Promise<SessionHistory> {
  const context = assistantContext;
  const res = await fetch(`${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/messages`);
  const data = await res.json();
  if (!res.ok || context !== assistantContext) throw new Error("conversation_unavailable");
  return {messages: data.messages ?? [], response_revision: data.response_revision ?? null,
    latest_response: data.latest_response ?? null};
}

export async function getSessionMessages(sessionId: string): Promise<ConversationMessage[]> {
  return (await getSessionHistory(sessionId)).messages;
}

export async function renameSession(sessionId: string, title: string): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title }),
  });
  return res.json();
}

export async function setSessionFlags(
  sessionId: string,
  flags: { pinned?: boolean; archived?: boolean },
): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(flags),
  });
  return res.json();
}

export async function deleteSession(sessionId: string): Promise<{ ok: boolean; error?: string }> {
  const fallback = i18n.t("shell.deleteFailed");
  try {
    const res = await fetch(`${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}`, { method: "DELETE" });
    return await readProviderResult(res, fallback);
  } catch {
    return { ok: false, error: fallback };
  }
}

export interface ArtifactInfo {
  path: string; // workspace-relative (the display/API identifier)
  abs_path?: string; // absolute — what "Copy path" copies
  name: string;
  kind: "markdown" | "html" | "image" | "code" | "text" | string;
  size: number | null;
  modified_at: number | null;
  history_status?: "recorded" | "unknown";
}

export interface ArtifactContent {
  ok: boolean;
  error?: string;
  code?: string;
  historical?: boolean;
  path: string;
  kind: string;
  content?: string;
  data_url?: string;
  truncated?: boolean;
  abs_path?: string;
  size?: number;
  mime?: string;
  // kind === "folder": a directory listing (models sometimes link a whole package dir).
  entries?: { name: string; dir: boolean; size: number }[];
}

/** WF-29: the one action that resumes a parked project. The click IS the explicit decision; a
 * refusal comes back with a reason and changes nothing, so the card can show why.
 * `code`／`reason` 一并回给调用方：这**不是**给人看的文案，而是让调用方能分清"拒绝的类型"
 * （例：`assistant_project_not_queued` ＝ 这个项目没有被助手建过，这条链对它不适用 ⇒ 该走"按任务开工"那条）。 */
export async function continueProject(projectId: string, taskId?: string): Promise<{ ok: boolean; error?: string; code?: string; reason?: string }> {
  const res = await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/continue`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(taskId ? { task_id: taskId } : {}), cache: "no-store",
  });
  let data: any = {};
  try { data = await res.json(); } catch { data = {}; }
  if (!res.ok || data?.ok !== true) {
    return { ok: false,
      code: typeof data?.code === "string" ? data.code : undefined,
      reason: typeof data?.reason === "string" ? data.reason : undefined,
      error: String(data?.error || `续工失败（${res.status}）`) };
  }
  return { ok: true };
}

/** **W3 后端三条路由的客户端**（D-17 解冻后接上界面）：加人 / 改（部分更新）/ 删（软删＝归档）。
 *  拒绝的形状与后端同款：**人话进 `error`、机器码进 `code`** ⇒ 界面只显示人话（用户发起的动作不许"点了没反应"）。 */
export interface MemberWriteResult {
  ok: boolean;
  error?: string;
  code?: string;
  agent?: { id: string; name: string };
  changed?: string[];
  unassigned_tasks?: { id: string; title: string }[];
}

async function readMemberWrite(res: Response): Promise<MemberWriteResult> {
  let data: any = {};
  try { data = await res.json(); } catch { data = {}; }
  if (!res.ok || data?.ok !== true) {
    return { ok: false, code: typeof data?.code === "string" ? data.code : undefined,
      error: String(data?.error || "") };
  }
  return { ok: true, agent: data.agent, changed: data.changed, unassigned_tasks: data.unassigned_tasks };
}

export async function addProjectMember(
  projectId: string,
  input: { name: string; role_id: string; domain?: string; force_new?: boolean },
): Promise<MemberWriteResult> {
  const res = await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/members`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input), cache: "no-store",
  });
  return readMemberWrite(res);
}

/** **部分更新**：只把给到的字段放进 PATCH（没给的后端一个都不动）。 */
export async function updateProjectMember(
  projectId: string,
  agentId: string,
  patch: { name?: string; role_id?: string },
): Promise<MemberWriteResult> {
  const res = await fetch(
    `${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/members/${encodeURIComponent(agentId)}`,
    { method: "PATCH", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch), cache: "no-store" },
  );
  return readMemberWrite(res);
}

/** **软删（归档，可恢复）**：名下有活正在跑 ⇒ 后端 4xx＋原因（原样回给界面显示）。 */
export async function removeProjectMember(
  projectId: string,
  agentId: string,
  reason = "",
): Promise<MemberWriteResult> {
  const res = await fetch(
    `${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/members/${encodeURIComponent(agentId)}`,
    { method: "DELETE", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(reason ? { reason } : {}), cache: "no-store" },
  );
  return readMemberWrite(res);
}

/** **W25 两种"停"的动作**（Owner 16:3x 已批形状 · 第 69 回合）：请求形状沿用邻居那三条成员写。
 *
 *  人话进 `error`、机器码进 `code`（都与后端逐字同源）——**界面把 `error` 原样显示**，
 *  所以后端那句人话就是屏上那句（同一句话，不是两处各写一遍）。 */
export interface ProjectActionResult {
  ok: boolean;
  /** 后端稳定 code（`project_not_running`／`member_missing` …）；成功时是状态字。 */
  code?: string;
  error?: string;
  /** 成功后的那个状态字（项目级＝ `active`／`paused`；员工级＝ `assignment.status`）。 */
  status?: string;
}

async function readProjectAction(res: Response): Promise<ProjectActionResult> {
  let data: any = {};
  try { data = await res.json(); } catch { data = {}; }
  if (!res.ok || data?.ok !== true) {
    return {
      ok: false,
      code: typeof data?.code === "string" ? data.code : undefined,
      error: String(data?.error || ""),
    };
  }
  return { ok: true, status: String(data?.status || data?.project?.status || "") };
}

/** 项目级暂停（总指挥面板那一处徽标要的动作）。**归档的项目** ⇒ `project_archived`（人话回给界面）。 */
export async function pauseProject(
  projectId: string,
  input: { by?: string; reason?: string } = {},
): Promise<ProjectActionResult> {
  const res = await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/pause`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ by: input.by ?? "user", ...(input.reason ? { reason: input.reason } : {}) }),
    cache: "no-store",
  });
  return readProjectAction(res);
}

/** 恢复＝显式"继续"；**只有暂停的能恢复**（否则 `project_not_paused`，人话原样显示）。 */
export async function resumeProject(projectId: string): Promise<ProjectActionResult> {
  const res = await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/resume`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: "{}", cache: "no-store",
  });
  return readProjectAction(res);
}

/** 员工级暂停：**只影响这个人**（别人照常领活）；身份/产物/审批不动 ⇒ 暂停 ≠ 移出。 */
export async function pauseProjectMember(
  projectId: string,
  agentId: string,
  reason = "",
): Promise<ProjectActionResult> {
  const res = await fetch(
    `${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/members/${encodeURIComponent(agentId)}/pause`,
    { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(reason ? { reason } : {}), cache: "no-store" },
  );
  return readProjectAction(res);
}

export async function resumeProjectMember(
  projectId: string,
  agentId: string,
): Promise<ProjectActionResult> {
  const res = await fetch(
    `${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/members/${encodeURIComponent(agentId)}/resume`,
    { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}", cache: "no-store" },
  );
  return readProjectAction(res);
}

/** **立即停**＝中断正在跑的那一轮（复用后端既有中断语义：标 `interrupted`，恢复走显式重试）。
 *
 *  **项目的 `status` 不改**（中断 ≠ 暂停 ≠ 归档）；没在跑 ⇒ 后端如实拒绝（人话原样显示）。 */
export async function stopProjectTask(projectId: string): Promise<ProjectActionResult> {
  const res = await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/stop`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: "{}", cache: "no-store",
  });
  return readProjectAction(res);
}

/** 更新项目显示元信息（重命名 / 置顶）；普通与超级助手创建的项目均放行。 */
export async function updateProjectMetadata(
  projectId: string,
  patch: { title?: string; pinned?: boolean },
): Promise<ProjectActionResult & { project?: { id: string; title: string; pinned: boolean; pinned_at: number; status: string } }> {
  const res = await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(projectId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
    cache: "no-store",
  });
  const data = await res.json().catch(() => null);
  if (!res.ok || data?.ok !== true) {
    return {
      ok: false,
      code: typeof data?.code === "string" ? data.code : undefined,
      error: String(data?.error || ""),
    };
  }
  announceProjectsChanged();
  return { ok: true, status: String(data?.project?.status || ""), project: data.project };
}

/** 归档项目（绝不删任何本地文件；可随时一键取消归档）。 */
export async function archiveProject(projectId: string): Promise<ProjectActionResult> {
  const res = await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/archive`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
    cache: "no-store",
  });
  const result = await readProjectAction(res);
  if (result.ok) announceProjectsChanged();
  return result;
}

/** 取消归档项目（恢复到活跃项目列表）。 */
export async function unarchiveProject(projectId: string): Promise<ProjectActionResult> {
  const res = await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/unarchive`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
    cache: "no-store",
  });
  const result = await readProjectAction(res);
  if (result.ok) announceProjectsChanged();
  return result;
}

/** 删除项目控制面记录（成员对话/待处理审批/项目卡片），铁律：绝不删除本地工作目录中的任何文件。 */
export async function deleteProject(
  projectId: string,
): Promise<ProjectActionResult & { workspace?: string; workspace_preserved?: boolean }> {
  const res = await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(projectId)}`, {
    method: "DELETE",
    cache: "no-store",
  });
  const data = await res.json().catch(() => null);
  if (!res.ok || data?.ok !== true) {
    return {
      ok: false,
      code: typeof data?.code === "string" ? data.code : undefined,
      error: String(data?.error || ""),
    };
  }
  announceProjectsChanged();
  return {
    ok: true,
    workspace: typeof data?.workspace === "string" ? data.workspace : "",
    workspace_preserved: data?.workspace_preserved !== false,
  };
}

/** 在系统文件管理器中打开该项目的工作目录。 */
export async function revealProjectWorkspace(
  projectId: string,
): Promise<ProjectActionResult & { workspace?: string }> {
  const res = await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/workspace/reveal`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
    cache: "no-store",
  });
  const data = await res.json().catch(() => null);
  if (!res.ok || data?.ok !== true) {
    return {
      ok: false,
      code: typeof data?.code === "string" ? data.code : undefined,
      error: String(data?.error || ""),
    };
  }
  return { ok: true, workspace: typeof data?.workspace === "string" ? data.workspace : "" };
}

export async function getArtifacts(sessionId: string, history = false): Promise<ArtifactInfo[]> {
  const res = await fetch(`${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/artifacts${history ? "?history=true" : ""}`);
  if (!res.ok) throw new Error(i18n.t("api.fileListFailed", { status: res.status }));
  const rows: ArtifactInfo[] = (await res.json()).artifacts ?? [];
  return history ? rows.map(row => row.history_status ? row : {
    ...row, abs_path: undefined, size: null, modified_at: null, history_status: "unknown",
  }) : rows;
}

function artifactFileQuery(path: string, history: boolean, replyId?: string): URLSearchParams {
  const q = new URLSearchParams({ path });
  if (history || replyId !== undefined) q.set("history", "true");
  if (replyId !== undefined) q.set("reply_id", replyId);
  return q;
}

export async function readArtifact(sessionId: string, path: string, history = false, replyId?: string): Promise<ArtifactContent> {
  const context = assistantContext;
  const q = artifactFileQuery(path, history, replyId);
  const res = await fetch(`${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/artifacts/read?${q.toString()}`);
  if (!res.ok && (replyId === undefined || res.status !== 404)) throw new Error(i18n.t("api.filePreviewFailed", { status: res.status }));
  const body = res.ok ? await res.json() as ArtifactContent : null;
  if (context !== assistantContext) throw new Error("account_context_changed");
  if (!body || ((history || replyId !== undefined) && body.historical !== true)) {
    return {ok: false, path, kind: "", code: "task_artifact_version_unknown"};
  }
  return body;
}

// W-7 T2 (video source, 硬性): the range-request streaming URL a <video>/<img>
// element points at. The browser's media elements can't set the token header, so
// it rides as a query param; never a data_url (large binaries stay off history).
export function artifactStreamUrl(sessionId: string, path: string, history = false, replyId?: string): string {
  const q = artifactFileQuery(path, history, replyId);
  const token = apiToken();
  if (token) q.set("token", token);
  return `${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/artifacts/stream?${q.toString()}`;
}

/** Fetch protected bytes with account headers; account changes revoke the resulting Blob URL. */
export async function assistantArtifactBlob(sessionId: string, path: string, signal?: AbortSignal): Promise<string> {
  const context = assistantContext;
  const q = new URLSearchParams({ path });
  const res = await fetch(`${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/artifacts/stream?${q}`, { signal, cache: "no-store" });
  if (!res.ok) throw new Error(i18n.t("api.fileFetchFailed", { status: res.status }));
  const blob = await res.blob();
  if (!context || context !== assistantContext || signal?.aborted) throw new Error("account_context_changed");
  const url = URL.createObjectURL(blob);
  assistantBlobs.add(url);
  return url;
}

/** Ordinary downloads retain the existing header preflight followed by the original stream URL. */
export async function prepareArtifactDownload(sessionId: string, path: string, history = false, replyId?: string): Promise<string> {
  const historical = history || replyId !== undefined;
  if (!historical && isAssistantSession(sessionId)) return assistantArtifactBlob(sessionId, path);
  const q = artifactFileQuery(path, history, replyId);
  q.set("download", "true");
  const endpoint = `${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/artifacts/stream?${q}`;
  const res = await fetch(endpoint, { method: "HEAD" });
  if (!res.ok && (replyId === undefined || res.status !== 404)) throw new Error(i18n.t("api.fileDownloadFailed", { status: res.status }));
  if (historical && (!res.ok || res.headers.get("X-Kdna-Work-Artifact-History") !== "verified")) {
    throw new Error(i18n.t(replyId === undefined ? "rail.taskArtifactVersionUnknown" : "rail.replyArtifactVersionUnknown"));
  }
  const token = apiToken();
  if (token) q.set("token", token);
  return `${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/artifacts/stream?${q}`;
}

/** Show the artifact in the OS file manager ("reveal") or open it with its default app ("open"). */
export async function revealArtifact(
  sessionId: string,
  path: string,
  mode: "reveal" | "open" = "reveal",
): Promise<{ ok: boolean; error?: string; action?: string; mode?: string }> {
  const res = await fetch(`${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/artifacts/reveal`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path, mode }),
  });
  if (!res.ok) throw new Error(i18n.t("api.fileActionFailed", { status: res.status }));
  return res.json();
}

// -- session roots (orphan Cowork: scratch + added folders) -------------------
export interface RootInfo {
  path: string;
  writable: boolean;
  label: string;
  primary: boolean;
  exists: boolean;
}

export async function getRoots(sessionId: string): Promise<RootInfo[]> {
  const res = await fetch(`${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/roots`);
  return (await res.json()).roots ?? [];
}

export async function addRoot(
  sessionId: string,
  path: string,
  writable: boolean,
): Promise<{ ok: boolean; error?: string; roots?: RootInfo[] }> {
  const res = await fetch(`${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/roots`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path, writable }),
  });
  return res.json();
}

export async function removeRoot(
  sessionId: string,
  path: string,
): Promise<{ ok: boolean; error?: string; roots?: RootInfo[] }> {
  const q = new URLSearchParams({ path });
  const res = await fetch(
    `${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/roots?${q.toString()}`,
    { method: "DELETE" },
  );
  return res.json();
}

// -- MCP servers --------------------------------------------------------------
export interface McpServer {
  name: string;
  enabled: boolean;
  transport: string;
  requires_approval: boolean;
  // B5 §3 trust tier: "trusted" | "gated" | "blocked" (authoritative for approval).
  trust?: "trusted" | "gated" | "blocked";
  // B5 §6: the exact local process a stdio server starts at session open ("" for http).
  stdio_command?: string;
  source?: string;
  // "connected" | "configured" | "disabled" | and for auth:"oauth" servers:
  // "needs_auth" (no tokens yet) | "authorizing" (browser sign-in in flight)
  status: string;
  auth?: "oauth" | null;
  last_error?: string | null;
  tool_count: number | null;
  config: Record<string, any>;
}

export async function getMcpServers(): Promise<McpServer[]> {
  const res = await fetch(`${httpBase()}/v1/mcp`);
  // 阶段 17m 对抗审计 R5-a（第二形态）：non-2xx 是**失败**，不是"没有服务器"。缺这条时
  // 调用方会把失败渲染成一个自信的 0。每条事实源都必须能区分"没有"和"读不到"。
  if (!res.ok) throw new Error(`mcp: HTTP ${res.status}`);
  const servers = (await res.json()).servers;
  if (!Array.isArray(servers)) throw new Error(i18n.t("api.providerNoResponse"));
  return servers;
}

export async function addMcpServer(name: string, config: Record<string, any>) {
  const res = await fetch(`${httpBase()}/v1/mcp`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, config }),
  });
  return res.json();
}

export async function patchMcpServer(name: string, changes: Record<string, any>) {
  const res = await fetch(`${httpBase()}/v1/mcp/${encodeURIComponent(name)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(changes),
  });
  return res.json();
}

export async function deleteMcpServer(name: string) {
  const res = await fetch(`${httpBase()}/v1/mcp/${encodeURIComponent(name)}`, { method: "DELETE" });
  return res.json();
}

export async function getMcpTools(
  name: string,
): Promise<{ ok: boolean; error?: string; tools: { name: string; description: string }[] }> {
  const res = await fetch(`${httpBase()}/v1/mcp/${encodeURIComponent(name)}/tools`);
  return res.json();
}

export async function reloadMcp() {
  const res = await fetch(`${httpBase()}/v1/mcp/reload`, { method: "POST" });
  return res.json();
}

/** Connect one MCP server now. For OAuth servers this opens the system browser;
 * poll getMcpServers() for the status flip (authorizing → connected / needs_auth). */
export async function connectMcp(name: string): Promise<{ ok: boolean; started?: boolean }> {
  const res = await fetch(`${httpBase()}/v1/mcp/${encodeURIComponent(name)}/connect`, {
    method: "POST",
  });
  return res.json();
}

/** Drop ONE server's live connection (B5 §2.2 — config stays, next session reconnects). */
export async function disconnectMcp(name: string): Promise<{ ok: boolean }> {
  const res = await fetch(`${httpBase()}/v1/mcp/${encodeURIComponent(name)}/disconnect`, {
    method: "POST",
  });
  return res.json();
}

/** Drop the connection and forget the stored OAuth tokens. */
export async function signoutMcp(name: string): Promise<{ ok: boolean }> {
  const res = await fetch(`${httpBase()}/v1/mcp/${encodeURIComponent(name)}/signout`, {
    method: "POST",
  });
  return res.json();
}

// -- connectors ---------------------------------------------------------------
export interface ConnectorField {
  key: string;
  label: string;
  secret: boolean;
  required: boolean;
  help: string;
  placeholder: string;
  // 邮件向导 2026-09-20: folded behind "advanced options" instead of standing in front of the
  // user. The field still exists — the decision does not. (Email: 7 fields → 2 asked, 5 folded.)
  advanced?: boolean;
}

// A message from a sender not (yet) on the allow-list — parked instead of dropped (§19).
export interface ParkedMessage {
  id: string;
  platform: string;
  chat_id: string;
  chat_name: string | null;
  user_id: string;
  user_name: string | null;
  chat_type: string;
  text: string;
  ts: number;
  team_id?: string | null; // workspace (managed Slack relay); null on manual Socket Mode
}

// One connected Slack workspace (managed relay is multi-workspace; ids are workspace-scoped,
// so each workspace carries its OWN allow-list).
export interface SlackWorkspace {
  team_id: string;
  account: string;
  domain?: string; // slack.com subdomain — unique even when display names collide
  allowed_users: string[];
  allow_all: boolean;
  allowed_user_names?: Record<string, string | null>;
  approval_owner_ids?: string[];
  approval_owner_names?: Record<string, string | null>;
  // Who installed this workspace (authed_user) — pre-added to the allow-list on
  // connect (UX-027); the GUI marks their chip "you" and keys the setup card copy.
  installer_user_id?: string;
  installer_name?: string;
}

// One connected GitHub App installation (managed relay is multi-installation;
// sender logins are global but each installation keeps its OWN allow-list).
export interface GithubInstallation {
  installation_id: string;
  account_login: string; // the org/user the App is installed on
  account_type: string; // "Organization" | "User"
  repo_selection: string; // "all" | "selected"
  github_login: string; // the connecting user's own login
  allowed_users: string[]; // sender logins allowed to trigger work
  allow_all: boolean;
}

// One connected HubSpot portal (multi-portal: `hubspot:portal:<hub_id>` profiles).
export interface HubSpotPortal {
  hub_id: string;
  name: string;
  sandbox: boolean;
  default: boolean;
  managed: boolean;
  access: "read" | "write" | ""; // consent tier granted ("" = manual token, unknown)
}

// One connected Google account (multi-account: `gmail:account:<email>` /
// `google_calendar:account:<email>` profiles — same shape for both).
export interface GmailAccount {
  email: string;
  default: boolean;
  managed: boolean;
  scopes: string;
  needs_reauth: boolean;
}

// "Never show agents" — enforced locally in the tool layer; agents see silent
// omissions, the user sees counts on tool cards + Activity rows.
export interface GmailFilters {
  senders: string[];
  labels: string[];
}

// One account of a generic multi-account connector (`<name>:account:<id>`
// profiles — Notion workspaces, PostHog projects, …). Gmail/Calendar predate
// the generic layer and keep their email-keyed shape above.
export interface AccountRow {
  account_id: string;
  name: string; // display identity captured at connect (workspace name, email, …)
  default: boolean;
  managed: boolean;
}

export type TelegramInboundStatus = "unavailable" | "not_listening" | "listening";

export interface Connector {
  name: string;
  title: string;
  icon: string;
  blurb: string;
  // Pre-connect detail page copy (UX-DECISIONS §38): optional About paragraph
  // (empty → group omitted) + honest Access bullets.
  about?: string;
  access?: string[];
  auth: string;
  two_way: boolean;
  inbound_status?: TelegramInboundStatus;
  // Chat-platform capability, narrower than two_way: sessions can subscribe to channels.
  channels: boolean;
  available: boolean;
  fields: ConnectorField[];
  // The wizard can ask the server to fill some fields from what the user typed (email servers
  // from the address domain) — data, not client-side knowledge of any provider.
  autofill?: boolean;
  // A connector that can only send owes the user this sentence, verbatim (设计 §4.4).
  one_way_note?: string;
  instructions: string[];
  connected: boolean;
  account: string | null;
  enabled: boolean;
  brand_color: string; // hex brand color, e.g. "#611f69" (fallback gray "#6b7280")
  logo: string; // stable logo id keyed into the frontend registry (empty → fallback glyph)
  aliases?: string[]; // extra typeahead terms ("calendar" surfaces Outlook)
  mcp?: boolean; // MCP-backed one-click (vendor-hosted MCP + local OAuth — no cloud sign-in)
  allowed_users: string[]; // the allow-list (managed inline in the Connectors tab)
  allowed_user_names?: Record<string, string | null>; // id → display name (people directory)
  approval_owner_ids?: string[]; // Manual Slack: humans allowed to resolve approvals
  approval_owner_names?: Record<string, string | null>;
  recent?: RecentSender[]; // recently-seen senders on a connected two-way connector
  unauthorized?: ParkedMessage[]; // parked messages from unallowed senders (§19)
  tools: ConnectorTool[];
  managed: boolean; // one-click managed OAuth available (needs cloud sign-in)
  managed_paused?: boolean; // one-click temporarily off (e.g. Google CASA pending) — badge "Coming soon"
  managed_profile: boolean; // current profile came from managed OAuth (vs manual paste)
  mode?: string; // "relay" for the managed cloud path; "" for manual/token connect
  workspaces?: SlackWorkspace[]; // Slack only: connected workspaces (managed relay)
  // Gmail/Calendar: email-keyed rows; generic account connectors (notion,
  // attio, posthog, …): AccountRow. The detail pages narrow by connector.
  accounts?: GmailAccount[] | AccountRow[];
  filters?: GmailFilters; // Gmail only: "Never show agents" senders/labels
  portals?: HubSpotPortal[]; // HubSpot only: connected portals (multi-portal)
  hidden_fields?: string[]; // HubSpot only: properties stripped from agent reads
  installations?: GithubInstallation[]; // GitHub only: App installations (managed relay)
}

// Legacy managed-connector status shape (upstream cloud identity is retired;
// local manual connector configuration works without any cloud account).
export interface CloudStatus {
  signed_in: boolean;
  account: string;
  user_id: string;
  telemetry_enabled?: boolean;
}

export async function connectManaged(
  name: string,
  options?: { access?: "read" | "write" },
): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(
    `${httpBase()}/v1/connectors/${encodeURIComponent(name)}/connect-managed`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      // `access` names a broker-defined consent tier (hubspot read | write).
      // GitHub needs no flow choice: the broker is authorize-first — one connect
      // links an existing App installation or redirects on to the install page.
      body: JSON.stringify({
        ...(options?.access ? { access: options.access } : {}),
      }),
    },
  );
  return res.json();
}

/** One-click connect for an MCP-backed connector (monday, asana, jira): the sidecar
 * opens the vendor's sign-in in the browser (local OAuth, no cloud account needed);
 * poll getConnectors until the card flips to connected. */
export async function connectMcpBacked(name: string): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(
    `${httpBase()}/v1/connectors/${encodeURIComponent(name)}/mcp-connect`,
    { method: "POST" },
  );
  return res.json();
}

export interface ConnectorTool {
  name: string;
  label: string;
  kind: "read" | "write" | string;
  description: string;
  enabled: boolean;
  requires_approval: boolean;
}

export async function getConnectors(): Promise<Connector[]> {
  const res = await fetch(`${httpBase()}/v1/connectors`);
  // A non-2xx is a FAILURE, not an empty list — without this guard an error
  // body would read as `[]` and sticky consumers (e.g. the Integrations
  // sub-nav count poll) would snap a known count to 0.
  if (!res.ok) throw new Error(`connectors: HTTP ${res.status}`);
  const connectors = (await res.json())?.connectors;
  if (!Array.isArray(connectors) || connectors.some(item => !item || typeof item.name !== "string")) {
    throw new Error(i18n.t("api.providerNoResponse"));
  }
  return connectors;
}

export async function connectConnector(
  name: string,
  fields: Record<string, string>,
): Promise<{ ok: boolean; account?: string; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/connectors/${encodeURIComponent(name)}/connect`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ fields }),
  });
  return res.json();
}

export async function disconnectConnector(name: string): Promise<{ ok: boolean }> {
  const res = await fetch(`${httpBase()}/v1/connectors/${encodeURIComponent(name)}/disconnect`, {
    method: "POST",
  });
  return res.json();
}

// -- the channel surface (渠道面 2026-09-20) -------------------------------------
// "Can it talk to me on Telegram?" is a different question from "is this tool connected", so it
// has its own surface, its own four verbs, and its own payload. The list, the required fields, the
// instructions and the error reasons all arrive from the server, which generates them from the
// connector descriptors — the GUI never decides which channels exist or what they need.
export type ChannelStatus = "disconnected" | "connected" | "connected_unverified" | "needs_reauth";

export type ChannelTransportMode = "websocket" | "long_polling" | "socket_mode" | string;
export type ChannelDmPolicy = "pairing" | "allowlist";
export type ChannelSoulPolicy = "local_soul" | "mute_soul";

export interface ChannelPendingPairing {
  id: string;
  code: string;
  channel: string;
  sender_id: string;
  sender_name: string;
  preview: string;
  created_at: string;
  expires_at: string;
}

export interface ChannelDefaultDmTarget {
  kind: "super_assistant" | "session";
  session_id: string | null;
  label: string;
}

export interface ChannelContact {
  user_id: string;
  name: string;
  target: string; // "telegram:555" — the address a test message goes to
  live: boolean; // true = seen by the running listener, false = remembered from the profile
}

export interface Channel {
  name: string;
  title: string;
  icon: string;
  blurb: string;
  logo: string;
  brand_color: string;
  configured?: boolean; // saved credentials may be usable when a listener is down
  connected: boolean;
  inbound_status?: TelegramInboundStatus | "";
  inbound_ready?: boolean;
  transport_mode?: ChannelTransportMode;
  requires_public_ip?: boolean;
  pending_pairings?: ChannelPendingPairing[];
  dm_policy?: ChannelDmPolicy;
  soul_policy?: ChannelSoulPolicy;
  allow_soul_extraction?: boolean;
  identity: string; // e.g. "@my_bot" — captured at connect time, never a secret
  status: ChannelStatus;
  status_reason: string; // named probe failure code, e.g. "invalid_token"
  status_reason_text: string; // its human sentence (the server's copy; t() may override)
  last_probe_at: string;
  required_fields: ConnectorField[];
  optional_fields: ConnectorField[]; // folded: the wizard shows these only when asked
  instructions: string[]; // copyable "how to get the credential" lines (descriptors.py)
  setup_url: string; // the official page that hands you the credential
  docs: string; // this repo's per-channel page (setup + troubleshooting)
  default_employee: string;
  contacts: ChannelContact[];
  contact: ChannelContact | null;
  learned_users: Record<string, { name?: string; target?: string; at?: string; via?: string }>;
}

export type ChannelItem = Channel;

export interface UnsupportedChannel {
  name: string;
  label: string; // 飞书 / Lark, 企业微信, 邮件, Discord, WhatsApp
  reason: string; // "not_supported" | "one_way"
  reason_text: string;
  has_entry: boolean;
}

export interface ChannelCatalog {
  channels: Channel[];
  unsupported: UnsupportedChannel[];
  default_dm_target?: ChannelDefaultDmTarget;
  capabilities?: ProductCapabilities;
}

export type ChannelsResponse = ChannelCatalog;

export interface ChannelPairingApprovePayload {
  code?: string;
  request_id?: string;
  deliver?: boolean;
}

export interface ChannelPairingApproveResult {
  ok: boolean;
  sender_id?: string;
  delivered?: boolean;
  error?: string;
  reason?: string;
  message?: string;
}

export interface ChannelPairingRejectPayload {
  code?: string;
  request_id?: string;
}

export interface ChannelPairingRejectResult {
  ok: boolean;
  error?: string;
  reason?: string;
  message?: string;
}

export interface ChannelPolicyUpdatePayload {
  dm_policy?: ChannelDmPolicy;
  soul_policy?: ChannelSoulPolicy;
  allow_soul_extraction?: boolean;
}

export interface ChannelPolicyUpdateResult {
  ok: boolean;
  dm_policy?: ChannelDmPolicy;
  soul_policy?: ChannelSoulPolicy;
  allow_soul_extraction?: boolean;
  error?: string;
  reason?: string;
  message?: string;
}

export interface ChannelProbeResult {
  ok: boolean;
  name: string;
  identity: string;
  reason: string;
  message: string;
  detail: string; // scrubbed provider text — never carries a credential
  status?: number | null; // the HTTP status the service answered with (null = never reached it)
  transport: string; // "listening" | "not_listening" | "unavailable" | ""
  checked_at: string;
}

export interface ChannelTestResult {
  ok: boolean;
  reason?: string;
  error?: string;
  message?: string; // the server's sentence for `reason` (the GUI localizes by code)
  detail?: string; // the raw service line, shown as support detail — never as the headline
  status?: number | null;
  target?: string;
  text?: string;
  message_id?: string;
}

export async function getChannels(): Promise<ChannelCatalog> {
  const res = await fetch(`${httpBase()}/v1/channels`);
  // Non-2xx is a FAILURE, never an empty list: a silent [] on this surface would read as
  // "you have no channels", which is a lie about the product.
  if (!res.ok) throw new Error(`channels: HTTP ${res.status}`);
  const body = await res.json();
  if (!body || body.ok === false || !Array.isArray(body.channels) || !Array.isArray(body.unsupported)) {
    throw new Error(i18n.t("api.providerNoResponse"));
  }
  return {
    channels: body.channels,
    unsupported: body.unsupported,
    ...(body.default_dm_target && typeof body.default_dm_target === "object"
      ? { default_dm_target: body.default_dm_target as ChannelDefaultDmTarget }
      : {}),
    ...(body.capabilities && typeof body.capabilities === "object"
      ? { capabilities: normalizeProductCapabilities(body.capabilities) }
      : {}),
  };
}

/** Connect through the channel surface: the same setup path the Connectors page uses. */
export async function connectChannel(
  name: string,
  fields: Record<string, string>,
): Promise<{
  ok: boolean;
  account?: string;
  error?: string;
  reason?: string;
  message?: string;
  detail?: string;
  status?: number | null;
}> {
  const res = await fetch(`${httpBase()}/v1/channels/${encodeURIComponent(name)}/connect`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ fields }),
  });
  return res.json();
}

/** Probe: one real API call. The answer is the identity, or a named failure. */
export async function probeChannel(name: string): Promise<ChannelProbeResult> {
  const res = await fetch(`${httpBase()}/v1/channels/${encodeURIComponent(name)}/probe`, {
    method: "POST",
  });
  return res.json();
}

/** What the connector can fill in from what the user has typed so far (email servers from the
 * address domain). Pure local lookup on the server: `known: false` means the wizard must ask the
 * user for the server fields instead of the client inventing one. */
export async function autofillConnector(
  name: string,
  fields: Record<string, string>,
): Promise<{
  ok: boolean;
  supported?: boolean;
  known: boolean;
  values: Record<string, string>;
  note: string;
  source?: string;
}> {
  const res = await fetch(`${httpBase()}/v1/connectors/${encodeURIComponent(name)}/autofill`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ fields }),
  });
  return res.json();
}

/** 试聊: send one real message into the channel, through the existing sender. */
export async function sendChannelTestMessage(
  name: string,
  options?: { text?: string },
): Promise<ChannelTestResult> {
  const res = await fetch(`${httpBase()}/v1/channels/${encodeURIComponent(name)}/test-message`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...(options?.text ? { text: options.text } : {}) }),
  });
  return res.json();
}

export async function removeChannel(name: string): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/channels/${encodeURIComponent(name)}/remove`, {
    method: "POST",
  });
  return res.json();
}

async function parseChannelMutationResponse<T extends { ok: boolean; error?: string }>(
  res: Response,
): Promise<T> {
  let body: Record<string, unknown> | null = null;
  try {
    const parsed = await res.json();
    if (parsed && typeof parsed === "object") body = parsed as Record<string, unknown>;
  } catch {
    body = null;
  }
  if (!res.ok) {
    return {
      ...(body || {}),
      ok: false,
      error: String(body?.error || body?.message || `HTTP ${res.status}`),
    } as T;
  }
  return (body ? body : { ok: true }) as T;
}

export async function approveChannelPairing(
  channel: string,
  payload: ChannelPairingApprovePayload,
): Promise<ChannelPairingApproveResult> {
  const res = await fetch(`${httpBase()}/v1/channels/${encodeURIComponent(channel)}/pairing/approve`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseChannelMutationResponse<ChannelPairingApproveResult>(res);
}

export async function rejectChannelPairing(
  channel: string,
  payload: ChannelPairingRejectPayload,
): Promise<ChannelPairingRejectResult> {
  const res = await fetch(`${httpBase()}/v1/channels/${encodeURIComponent(channel)}/pairing/reject`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseChannelMutationResponse<ChannelPairingRejectResult>(res);
}

export async function updateChannelPolicy(
  channel: string,
  payload: ChannelPolicyUpdatePayload,
): Promise<ChannelPolicyUpdateResult> {
  const res = await fetch(`${httpBase()}/v1/channels/${encodeURIComponent(channel)}/policy`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseChannelMutationResponse<ChannelPolicyUpdateResult>(res);
}

export async function updateConnectorTools(
  name: string,
  enabled: Record<string, boolean>,
): Promise<{ ok: boolean; error?: string; tools?: Record<string, boolean> }> {
  const res = await fetch(`${httpBase()}/v1/connectors/${encodeURIComponent(name)}/tools`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled }),
  });
  return res.json();
}

export interface AuditEvent {
  id: number;
  timestamp: string;
  session_id: string;
  agent: string;
  workspace: string;
  connector: string;
  tool: string;
  stage: string;
  status: string;
  approval: string;
  args: Record<string, any>;
  result_preview: string;
  reason: string;
  resource: string;
}

export async function getAudit(params: {
  limit?: number;
  session_id?: string;
  connector?: string;
  tool?: string;
} = {}): Promise<AuditEvent[]> {
  const q = new URLSearchParams();
  if (params.limit) q.set("limit", String(params.limit));
  if (params.session_id) q.set("session_id", params.session_id);
  if (params.connector) q.set("connector", params.connector);
  if (params.tool) q.set("tool", params.tool);
  const res = await fetch(`${httpBase()}/v1/audit${q.toString() ? "?" + q.toString() : ""}`);
  return (await res.json()).events ?? [];
}

// ---- W10.2 goal-loop + subagent task-card read surface --------------------- #
// Read-only mirrors of the GoalStore / SubagentStore (the agent-tool path is
// the write surface; the GUI never spawns or advances).

export interface GoalSummary {
  goal_id: string;
  title: string;
  state: string;
  iteration: number;
  paused: boolean;
  updated_at: string;
  waste_suspect: boolean;
  parked_count: number;
  blocked_improvement_attempts: number;
  recommended_count: number;
  adopted_count: number;
}

export interface GoalRecord extends GoalSummary {
  contract: Record<string, any>;
  budget: { max_rounds: number; max_tool_calls: number };
  usage: {
    rounds: number;
    tool_calls: number;
    tokens: { input: number; output: number; cache_read: number; cache_write: number };
  };
  verify_status: { passed: boolean | null; kind: string | null; command?: string; exit_code?: number | null; at: string } | null;
  parking_lot: {
    item_id: string;
    item: string;
    source: string;
    reason: string;
    parked_at: string;
    status: string; // parked | consumed | archived
    destination: string | null;
    archived_at: string | null;
  }[];
  blocked_improvement_attempts: number;
  flags?: { waste_suspect?: boolean; no_progress_round?: number };
  timeline: { phase: string; at: string; note: string }[];
  execution?: {
    runs: {
      at: string;
      iteration: number;
      outcome: string;
      verify: Record<string, any> | null;
      subagents: {
        subagent_id: string;
        state: string;
        verdict: string | null;
        tool_calls: number;
        compliance_assets: { asset_id: string; version?: string; digest?: string }[];
        deviations: { asset_id: string; digest?: string; entry: string; reason: string }[];
      }[];
    }[];
  };
  decision_audit?: Record<string, any> | null;
}

export interface SubagentSummary {
  subagent_id: string;
  kind: string;
  goal_id: string | null;
  state: string;
  verdict: string | null;
  model: string | null;
  tool_calls: number;
  budget?: { max_rounds: number; max_tool_calls: number } | null;
  updated_at: string;
}

export interface SubagentRecord extends SubagentSummary {
  package: Record<string, any>;
  workspace_info: { isolation: string; path: string; branch?: string } | null;
  report: string | null;
  cost: { tokens: { input: number; output: number; cache_read: number; cache_write: number } };
  deviations: { asset_id: string; digest?: string; entry: string; reason: string }[];
  compliance_assets: { asset_id: string; version?: string; digest?: string }[];
  verdict_reason: string | null;
  timeline: { state: string; at: string; note: string }[];
}

const workQuery = (sessionId?: string) => sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
async function workRequest(path: string, sessionId?: string, init?: RequestInit): Promise<any> {
  const context = assistantContext;
  const res = await fetch(`${httpBase()}/v1/kdna/${path}${workQuery(sessionId)}`, init);
  const body = await res.json();
  if (context !== assistantContext || !res.ok || body.ok === false)
    throw new Error(body.error || body.detail || body.code || `work: HTTP ${res.status}`);
  return body;
}

export async function goalsList(sessionId?: string): Promise<GoalSummary[]> {
  return (await workRequest("goals", sessionId)).goals ?? [];
}

export async function goalGet(goalId: string, sessionId?: string): Promise<GoalRecord | null> {
  return (await workRequest(`goals/${encodeURIComponent(goalId)}`, sessionId)).goal ?? null;
}

export async function subagentsList(sessionId?: string): Promise<SubagentSummary[]> {
  return (await workRequest("subagents", sessionId)).subagents ?? [];
}

export async function subagentGet(subagentId: string, sessionId?: string): Promise<SubagentRecord | null> {
  return (await workRequest(`subagents/${encodeURIComponent(subagentId)}`, sessionId)).subagent ?? null;
}

// -- 阶段 17m: the right rail's HUD fact sources -------------------------------
// Both are READ-ONLY projections of state that already exists: the background tasks the agent
// started (`coworker.tools.shell`) and the git state of the session's workspace (the same
// commands the prompt's environment block runs). Neither endpoint can start, stop or write
// anything, and reading them does not consume a task's output.
export interface BackgroundTask {
  task_id: string;
  command: string;
  cwd: string;
  session_id: string;
  started_at: number;
  status: string; // running | draining | exited | error | unknown
  exit_code: number | null;
}

// 阶段 17m 对抗审计 R5-d：登记表是**进程级**的，裸读会让一场对话的卡片列出**另一场**的命令。
// `sessionId` 把这次读限定在这张卡所属的会话上（过滤在服务端做）；响应另外报告"没有任何会话
// 归属"的条数，让界面**据实说明**，而不是把它们悄悄丢掉。
export interface BackgroundTaskSnapshot {
  tasks: BackgroundTask[];
  unscoped: number;
}

export async function getBackgroundTasks(sessionId?: string): Promise<BackgroundTaskSnapshot> {
  const q = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  const res = await fetch(`${httpBase()}/v1/background-tasks${q}`);
  if (!res.ok) throw new Error(`background tasks: HTTP ${res.status}`);
  const body = await res.json();
  return { tasks: body.tasks ?? [], unscoped: body.unscoped ?? 0 };
}

export interface SessionEnvironment {
  available: boolean;
  reason?: string;
  path?: string;
  is_repo?: boolean;
  branch?: string | null;
  detached?: boolean;
  changed?: number;
  insertions?: number;
  deletions?: number;
  untracked?: number;
  upstream?: string | null;
  ahead?: number | null;
  behind?: number | null;
}

export async function getSessionEnvironment(
  sessionId: string,
  workspace?: string,
): Promise<SessionEnvironment> {
  const q = workspace ? `?workspace=${encodeURIComponent(workspace)}` : "";
  const res = await fetch(
    `${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/environment${q}`,
  );
  if (!res.ok) throw new Error(`environment: HTTP ${res.status}`);
  return (await res.json()) as SessionEnvironment;
}

/** WF-42 后半: the session's own local preview, as its host-side runner reports it. */
export interface SessionPreview {
  available: boolean;
  port: number | null;
  running: boolean;
  url: string | null;
  owned_listener?: boolean;
  started_by?: string;
  logs_tail?: string[];
  reason?: string;
}

/** Read-only: the server itself is started by the session's own tool, never by this call. */
export async function getSessionPreview(sessionId: string): Promise<SessionPreview> {
  const res = await fetch(`${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/preview`);
  if (!res.ok) throw new Error(`session preview: HTTP ${res.status}`);
  return (await res.json()) as SessionPreview;
}

/** Stop it and free the port — the same lifecycle call the runner's owner answers to. */
export async function stopSessionPreview(
  sessionId: string,
): Promise<{ ok: boolean; reason?: string }> {
  const res = await fetch(
    `${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/preview/stop`,
    { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" },
  );
  if (!res.ok) throw new Error(`session preview stop: HTTP ${res.status}`);
  return (await res.json()) as { ok: boolean; reason?: string };
}

export interface SatelliteStatus {
  id: string;
  name: string;
  version?: string;
  present: boolean;
  mounted: boolean;
  status: string; // connected | available | degraded
  schema_ok?: boolean;
}

export async function getSatellites(): Promise<SatelliteStatus[]> {
  const res = await fetch(`${httpBase()}/v1/satellites`);
  if (!res.ok) throw new Error(`satellites: HTTP ${res.status}`);
  return (await res.json()).satellites ?? [];
}

// W10.3 task-card action surface. These are WRITE endpoints; the server
// refuses every one without an explicit confirmed:true. A button click in the
// GUI IS the user's explicit confirmation (the cancel button additionally
// double-confirms in the UI — an irreversible terminal write is never a
// single casual click), so the requests carry confirmed:true.
function workAction(path: string, sessionId?: string, reason?: string): Promise<Record<string, any>> {
  return workRequest(path, sessionId, {method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({confirmed: true, ...(reason === undefined ? {} : {reason})})});
}
export function goalPause(goalId: string, sessionId?: string) {
  return workAction(`goals/${encodeURIComponent(goalId)}/pause`, sessionId);
}
export function goalResume(goalId: string, sessionId?: string) {
  return workAction(`goals/${encodeURIComponent(goalId)}/resume`, sessionId);
}
export function goalCancel(goalId: string, reason: string, sessionId?: string) {
  return workAction(`goals/${encodeURIComponent(goalId)}/cancel`, sessionId, reason);
}
export function subagentCancel(subagentId: string, reason: string, sessionId?: string) {
  return workAction(`subagents/${encodeURIComponent(subagentId)}/cancel`, sessionId, reason);
}

export type SharedBrowserSessionState =
  | "agent-driving"
  | "human-driving"
  | "paused"
  | "closed";

export interface BrowserEventSummary {
  id?: string;
  seq?: number;
  kind: string;
  frm?: string;
  body?: string;
  at?: number;
  refs?: Record<string, unknown>;
}

export interface BrowserActionResult {
  ok?: boolean;
  error?: string;
  state?: BrowserState;
  session_state?: SharedBrowserSessionState;
  voided_approvals?: string[] | number;
  voided_approval_count?: number;
  url?: string;
}

export interface BrowserState {
  open: boolean;
  url: string;
  title: string;
  status: string;
  last_action: string;
  last_result: string;
  last_error: string;
  screenshot_data_url: string;
  updated_at: string | null;
  controls: any[];
  session_state?: SharedBrowserSessionState;
  surface_id?: string;
  owner?: string;
  pending_approval_count?: number;
  voided_approvals?: string[] | number;
  voided_approval_count?: number;
  recent_events?: BrowserEventSummary[];
  cdp_available?: boolean;
}

export async function getBrowserState(): Promise<BrowserState> {
  const res = await fetch(`${httpBase()}/v1/browser/state`);
  return res.json();
}

export async function takeBrowserScreenshot(): Promise<BrowserState & { ok?: boolean; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/browser/screenshot`, { method: "POST" });
  return res.json();
}

export async function closeBrowser(): Promise<{ ok?: boolean; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/browser/close`, { method: "POST" });
  return res.json();
}

async function postBrowserAction(
  path: string,
  body?: Record<string, unknown>,
): Promise<BrowserActionResult> {
  const res = await fetch(`${httpBase()}${path}`, {
    method: "POST",
    ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
  });
  let data: BrowserActionResult | null = null;
  try {
    data = (await res.json()) as BrowserActionResult;
  } catch {
    data = null;
  }
  if (!res.ok) {
    return {
      ok: false,
      error: data?.error || i18n.t("api.httpStatus", { status: res.status }),
    };
  }
  return data ?? { ok: true };
}

export async function takeOverBrowser(): Promise<BrowserActionResult> {
  return postBrowserAction("/v1/browser/take-over");
}

export async function handBackBrowser(): Promise<BrowserActionResult> {
  return postBrowserAction("/v1/browser/hand-back");
}

export async function pauseBrowser(): Promise<BrowserActionResult> {
  return postBrowserAction("/v1/browser/pause");
}

export async function resumeBrowser(): Promise<BrowserActionResult> {
  return postBrowserAction("/v1/browser/resume");
}

export async function navigateBrowser(url: string): Promise<BrowserActionResult> {
  return postBrowserAction("/v1/browser/navigate", { url });
}

export interface HardStopResult {
  ok: boolean;
  session_id?: string;
  killed_foreground?: boolean;
  killed_background?: number;
  killed_pids?: number[];
  voided_approvals?: number;
  stopped_sessions?: string[];
  error?: string;
}

/** Out-of-band hard stop for one session (bypasses WebSocket backpressure/disconnect). */
export async function hardStopSession(sessionId: string): Promise<HardStopResult> {
  const res = await fetch(
    `${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/stop`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ hard: true }),
      cache: "no-store",
    },
  );
  let data: HardStopResult | null = null;
  try {
    data = (await res.json()) as HardStopResult;
  } catch {
    data = null;
  }
  if (!res.ok) {
    return {
      ok: false,
      error: data?.error || i18n.t("api.httpStatus", { status: res.status }),
    };
  }
  return data ?? { ok: true, session_id: sessionId };
}

/** Out-of-band emergency hard stop across all active sessions. */
export async function hardStopAll(): Promise<HardStopResult> {
  const res = await fetch(`${httpBase()}/v1/stop-all`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ hard: true }),
    cache: "no-store",
  });
  let data: HardStopResult | null = null;
  try {
    data = (await res.json()) as HardStopResult;
  } catch {
    data = null;
  }
  if (!res.ok) {
    return {
      ok: false,
      error: data?.error || i18n.t("api.httpStatus", { status: res.status }),
    };
  }
  return data ?? { ok: true };
}

// -- settings (model API key, default model, onboarding) ----------------------
export interface SurfaceVisibility {
  cowork: boolean; // always true
  chat: boolean;
  code: boolean;
}

export interface ModelSettings {
  provider: string;
  model: string;
  models: string[];
  has_key: boolean;
  model_ready: boolean; // can the default model's provider actually run (any provider)?
  source: "env" | "store" | null;
  onboarded: boolean;
  surfaces: SurfaceVisibility;
  scratch_base: string;
  // The app's base space (~/.kdnawork): the default session space until a workspace
  // folder is specified. Optional so the GUI is robust to an older backend.
  base_space?: string;
  secrets_path: string;  // OS-native on-disk location the server reports (not hardcoded)
  // Sidebar layout preference (§7): "flat" = the persona accordions / today's list; "grouped" =
  // bounded per-persona cards. Defaults to "flat" (absent → flat) so the GUI is robust to an older
  // backend that hasn't shipped the field yet.
  nav_layout?: "flat" | "grouped";
  // Sidebar: sessions shown per group before "Show more" (default 5, 1–50).
  sessions_peek?: number;
  // Composer: show the context-window fill bar (default FALSE; absent → the chip shows
  // the session total). The usage popover keeps both numbers regardless.
  context_bar?: boolean;
  // Curated-matrix display names ({full id → "GLM-5.2 · via Together"}); custom models absent.
  model_labels?: Record<string, string>;
  // {full id → context window in tokens}, verified matrix entries only — drives the
  // composer's context-fill meter (absent id → the meter hides). Optional for older backends.
  model_context_windows?: Record<string, number>;
  // Token savings (PDF attachments): fallback for models without native PDF support,
  // and attach-time thresholds. Optional so the GUI is robust to an older backend.
  pdf_fallback?: "text" | "images";
  pdf_max_pages?: number; // default 20, 1–100
  pdf_max_mb?: number; // default 10, 1–10
  // Auto-compaction of long histories (OPE-27): trigger = min(threshold% × context
  // window, cap tokens); model pins the summarizer ("" → the session's own model).
  // Optional so the GUI is robust to an older backend.
  compaction_threshold_pct?: number; // default 0.8, 0.10–0.95
  compaction_cap_tokens?: number; // default 250000
  compaction_model?: string;
  // KDNA injection rendering selection (by model tier, B1-measured). Optional so
  // the GUI is robust to an older backend.
  kdna_injection?: KdnaInjectionSettings;
  // Personal memory (Phase 2): master switch + context-bloat tripwire. Optional so
  // the GUI is robust to an older backend.
  memory_enabled?: boolean;
  memory_over_tripwire?: boolean;
}

/** Which capsule rendering each model tier gets, + what the current default gets. */
export interface KdnaInjectionSettings {
  policy: "by-model-tier";
  small_tier: { rendering: "compact" | "full"; models: string[] };
  cloud_tier: { rendering: "compact" | "full" };
  current_model: string;
  current_rendering: "compact" | "full";
}

export interface PdfSettings {
  pdf_fallback: "text" | "images";
  pdf_max_pages: number;
  pdf_max_mb: number;
}

/** Persist the Token-savings PDF settings (fallback mode + attach thresholds). */
export async function setPdfSettings(
  patch: Partial<PdfSettings>,
): Promise<{ ok: boolean; error?: string } & Partial<PdfSettings>> {
  const res = await fetch(`${httpBase()}/v1/settings/pdf`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  return res.json();
}

export interface CompactionSettings {
  compaction_threshold_pct: number;
  compaction_cap_tokens: number;
  compaction_model: string;
}

/** Persist the auto-compaction overrides (threshold %, token cap, summarizer model). */
export async function setCompactionSettings(
  patch: Partial<CompactionSettings>,
): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/settings/compaction`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  return res.json();
}

/** Local page/size probe for a PDF data URL — the composer's attach-time threshold check. */
export async function inspectPdf(
  dataUrl: string,
): Promise<{ ok: boolean; pages?: number; bytes?: number; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/attachments/inspect-pdf`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ data_url: dataUrl }),
  });
  return res.json();
}

/** Persist whether the composer shows the context-window fill bar. */
export async function setContextBar(
  shown: boolean,
): Promise<{ ok: boolean; context_bar?: boolean; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/settings/context-bar`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ context_bar: shown }),
  });
  return res.json();
}

/** Persist how many sessions a sidebar group shows before "Show more". */
export async function setSessionsPeek(
  n: number,
): Promise<{ ok: boolean; sessions_peek?: number; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/settings/sessions-peek`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sessions_peek: n }),
  });
  return res.json();
}

/** Personal-memory master switch (Phase 2): user-owned on/off. */
export async function setMemoryEnabled(
  enabled: boolean,
): Promise<{ ok: boolean; memory_enabled?: boolean; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/settings/memory`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled }),
  });
  return res.json();
}

export interface PersonalMemorySaveResult {
  ok: boolean;
  saved?: boolean;
  already_present?: boolean;
  error?: string;
}

export interface PersonalMemoryEntry {
  one_sentence: string;
  full_statement?: string;
  why?: string;
  applies_when?: string[];
}

export type BoundedMemoryKind = "user_profile" | "agent_notes";

export interface BoundedMemoryFile {
  kind: BoundedMemoryKind;
  entries: string[];
  entry_count?: number;
  chars: number;
  char_limit: number;
  remaining?: number;
  full?: boolean;
}

export interface BoundedMemoryStatus {
  user_profile?: BoundedMemoryFile;
  agent_notes?: BoundedMemoryFile;
  [key: string]: unknown;
}

export interface MemoryMutationResult {
  ok: boolean;
  error?: string;
  saved?: boolean;
  already_present?: boolean;
  removed?: number;
  merged?: number;
  replaced?: boolean;
  entries?: number;
  chars?: number;
  char_limit?: number;
  over_by?: number;
}

/** Read saved personal preferences (`GET /v1/memory/personal`). */
export async function getPersonalMemory(): Promise<PersonalMemoryEntry[]> {
  const res = await fetch(`${httpBase()}/v1/memory/personal`);
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  const data = (await res.json()) as { memory?: PersonalMemoryEntry[] };
  return Array.isArray(data?.memory) ? data.memory : [];
}

/** User-initiated "记住这条": save one fact/preference into the personal asset. */
export async function savePersonalMemory(
  statement: string, sessionId?: string,
): Promise<PersonalMemorySaveResult> {
  if (sessionId && isAssistantSession(sessionId))
    return { ok: false, error: "assistant_memory_not_enabled" };
  const res = await fetch(`${httpBase()}/v1/memory/personal`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ statement, ...(sessionId ? { session_id: sessionId } : {}) }),
  });
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  return res.json();
}

/** Forget one saved personal preference (`POST /v1/memory/personal/forget`). */
export async function forgetPersonalMemory(subject: string): Promise<MemoryMutationResult> {
  const res = await fetch(`${httpBase()}/v1/memory/personal/forget`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ subject }),
  });
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  return res.json();
}

/** Read bounded memory aggregate status (`GET /v1/memory/bounded`). */
export async function getBoundedMemoryStatus(): Promise<BoundedMemoryStatus> {
  const res = await fetch(`${httpBase()}/v1/memory/bounded`);
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  return res.json();
}

/** Read one bounded memory file (`GET /v1/memory/bounded/{kind}`). */
export async function getBoundedMemory(kind: BoundedMemoryKind): Promise<BoundedMemoryFile> {
  const res = await fetch(`${httpBase()}/v1/memory/bounded/${encodeURIComponent(kind)}`);
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  return res.json();
}

/** Append entries to one bounded memory file (`POST /v1/memory/bounded/{kind}`). */
export async function addBoundedMemory(
  kind: BoundedMemoryKind,
  entries: string[] | string,
): Promise<MemoryMutationResult> {
  const res = await fetch(`${httpBase()}/v1/memory/bounded/${encodeURIComponent(kind)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ entries: Array.isArray(entries) ? entries : [entries] }),
  });
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  return res.json();
}

/** Replace all entries of one bounded memory file (`POST /v1/memory/bounded/{kind}/replace`). */
export async function replaceBoundedMemory(
  kind: BoundedMemoryKind,
  entries: string[],
): Promise<MemoryMutationResult> {
  const res = await fetch(`${httpBase()}/v1/memory/bounded/${encodeURIComponent(kind)}/replace`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ entries }),
  });
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  return res.json();
}

/** Merge 1-based indexed entries into one concise line (`POST /v1/memory/bounded/{kind}/merge`). */
export async function mergeBoundedMemory(
  kind: BoundedMemoryKind,
  indices: number[],
  merged: string,
): Promise<MemoryMutationResult> {
  const res = await fetch(`${httpBase()}/v1/memory/bounded/${encodeURIComponent(kind)}/merge`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ indices, merged }),
  });
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  return res.json();
}

/** Delete matching entry from one bounded memory file (`POST /v1/memory/bounded/{kind}/forget`). */
export async function forgetBoundedMemory(
  kind: BoundedMemoryKind,
  subject: string,
): Promise<MemoryMutationResult> {
  const res = await fetch(`${httpBase()}/v1/memory/bounded/${encodeURIComponent(kind)}/forget`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ subject }),
  });
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  return res.json();
}

export async function setScratchBase(
  path: string,
): Promise<{ ok: boolean; error?: string; scratch_base?: string }> {
  const res = await fetch(`${httpBase()}/v1/settings/scratch-base`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path }),
  });
  return res.json();
}

export async function setSurfaces(
  flags: { chat?: boolean; code?: boolean },
): Promise<{ ok: boolean; surfaces: SurfaceVisibility }> {
  const res = await fetch(`${httpBase()}/v1/settings/surfaces`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(flags),
  });
  return res.json();
}

/** Persist the sidebar layout preference (flat ↔ grouped-by-persona); read back from getSettings. */
export async function setNavLayout(
  layout: "flat" | "grouped",
): Promise<{ ok: boolean; nav_layout?: "flat" | "grouped"; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/settings/nav-layout`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ nav_layout: layout }),
  });
  return res.json();
}

// Fired after a cloud sign-in/out completes so the account row (§26) refreshes without
// waiting for the next window focus.
export const CLOUD_CHANGED = "coworker:cloud-changed";
export function announceCloudChanged() {
  window.dispatchEvent(new CustomEvent(CLOUD_CHANGED));
}

// Fired after a login-wall sign-in/out completes: the wall session is the app's
// aiKDNA account, so the account row AND the App gate both refresh on this.
export const WALL_CHANGED = "coworker:wall-changed";
export function announceWallChanged(signedOut = false) {
  setAssistantContext();
  window.dispatchEvent(new CustomEvent(WALL_CHANGED, { detail: { signedOut } }));
}

// Losing an in-memory lease requires a new local status check before admitting
// private work. The account credentials may still belong to the same subject.
export const WALL_RECHECK = "coworker:wall-recheck";
function announceWallRecheck() {
  window.dispatchEvent(new CustomEvent(WALL_RECHECK));
  setAssistantContext();
}

// Fired the first time Inbox machinery is engaged (an item parks, or a session goes
// Unattended) — the account row's inbox chip unlocks stickily on it (§26).
export const INBOX_UNLOCK = "coworker:inbox-unlock";
export function announceInboxUnlock() {
  window.dispatchEvent(new CustomEvent(INBOX_UNLOCK));
}

// Fired when the user starts a new task with the accelerator (⌘N, step 16 D29). The command is
// global — it works with the cursor inside the composer or inside an open menu — so the rail's
// transient popovers have to be told to close; otherwise the fresh conversation appears with a
// menu still hanging over it, which reads as "the key did nothing". One-way announcement: the
// rail owns its own open/closed state, and this never becomes a second source of it.
export const NEW_TASK = "coworker:new-task";
export function announceNewTask() {
  window.dispatchEvent(new CustomEvent(NEW_TASK));
}

// -- Personas -----------------------------------------------------------------

// Fired after any persona mutation (enable/disable/install/delete) so always-mounted
// consumers (the sidebar's new-session picker) refetch instead of going stale.
export const PERSONAS_CHANGED = "coworker:personas-changed";
function announcePersonasChanged() {
  window.dispatchEvent(new CustomEvent(PERSONAS_CHANGED));
}

// WS-incremental data refresh events (perf §9.8). The app keeps ONE /ws/events
// socket; when the server broadcasts a `data_changed` scope it re-dispatches the
// matching local event below so the visible view refetches immediately instead of
// waiting for its next fixed-interval REST poll. Views opt in by subscribing to
// exactly the scope they render.
export const SESSIONS_CHANGED = "coworker:sessions-changed";
export function announceSessionsChanged() {
  window.dispatchEvent(new CustomEvent(SESSIONS_CHANGED));
}
export const INBOX_CHANGED = "coworker:inbox-changed";
export function announceInboxChanged() {
  window.dispatchEvent(new CustomEvent(INBOX_CHANGED));
}
export const PROJECTS_CHANGED = "coworker:projects-changed";
export function announceProjectsChanged() {
  window.dispatchEvent(new CustomEvent(PROJECTS_CHANGED));
}
export const GOALS_CHANGED = "coworker:goals-changed";
export function announceGoalsChanged() {
  window.dispatchEvent(new CustomEvent(GOALS_CHANGED));
}
// 阶段 10: a dispatched task moved (accepted here or on a phone, taken over, cancelled, finished).
// Same mechanism as the other scopes -- the server's `data_changed` broadcast is re-dispatched as
// a local event, and the one view that renders tasks subscribes to it.
export const TASKS_CHANGED = "coworker:tasks-changed";
export function announceTasksChanged() {
  window.dispatchEvent(new CustomEvent(TASKS_CHANGED));
}
export const DEVICES_CHANGED = "coworker:devices-changed";
export function announceDevicesChanged() {
  window.dispatchEvent(new CustomEvent(DEVICES_CHANGED));
}

export interface Persona {
  id: string;
  name: string;
  icon: string;
  tagline: string;
  needs_workspace: boolean;
  builtin: boolean;
  family: string;
  workspace: string; // "git" | "project" | "deliverable" | "none" — drives project-scoping
  tools: string[];
  enabled: boolean;
  enabled_explicit?: boolean;
  surfaced: boolean;
  default: boolean;
}

export interface PersonaConsent {
  id: string;
  name: string;
  description: string;
  tools: string[];
  risk: string[];
  connectors: boolean;
  mcp: string[];
  messaging: boolean;
  recommended_mode: string;
  recommended_models: string[];
  source: string | null;
  builtin: boolean;
}

export async function getPersonas(): Promise<Persona[]> {
  const res = await fetch(`${httpBase()}/v1/personas`);
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  const personas = (await res.json()).personas;
  if (!Array.isArray(personas)) throw new Error(i18n.t("api.providerNoResponse"));
  return personas;
}

export async function updatePersona(
  id: string,
  body: { enabled?: boolean; surfaced?: boolean; default?: boolean },
): Promise<{ ok: boolean; personas?: Persona[]; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/personas/${encodeURIComponent(id)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const out = await res.json();
  if (out.ok !== false) announcePersonasChanged();
  return out;
}

/** Uninstall a non-builtin persona (its snapshot + state). Local; works signed out. */
export async function deletePersona(
  id: string,
): Promise<{ ok: boolean; personas?: Persona[]; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/personas/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
  const out = await res.json();
  if (out.ok) announcePersonasChanged();
  return out;
}

// A curated persona card from the cloud gallery (metadata only — the manifest
// is fetched server-side at install and runs through the normal consent flow).
export interface GalleryPersona {
  slug: string;
  version: number;
  name: string;
  icon: string;
  tagline: string;
  description: string;
  family: string;
  workspace: string;
  publisher: string;
  recommended_connectors: string[];
  risk_summary: string;
  featured?: boolean; // publisher-flagged for the gallery's featured carousel
}

// Solo page for one gallery coworker. `capabilities` is the desktop's own
// consent summary derived from the manifest (same parser as install), so the
// page shows exactly what installing would ask the user to approve.
export interface GalleryDetail {
  ok: boolean;
  error?: string;
  card?: GalleryPersona & { pitch_markdown: string };
  capabilities?: {
    tools: string[];
    risk: string[];
    connectors: boolean;
    mcp: string[];
    messaging: boolean;
    recommended_mode: string;
    recommended_models: string[];
  };
  recommends?: { kind: string; ref: string; reason: string; tier: string }[];
}

export async function installPersona(
  body: { dir?: string; git_url?: string; gallery_slug?: string },
): Promise<{ ok: boolean; consent?: PersonaConsent[]; personas?: Persona[]; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/personas/install`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const out = await res.json();
  if (out.ok) announcePersonasChanged();
  return out;
}

// -- Persona detail + connection defaults (§5) --------------------------------
// A persona's declared recommendation (manifest `recommends`): a connector or MCP server it works
// best with, with a reason + tier (core/optional). `connected` is annotated server-side from the
// connector list so the detail page can show connect state without a second round-trip.
export interface PersonaRecommendation {
  kind: string; // "connector" | "mcp" | …
  ref: string; // connector id (e.g. "github") or mcp/server name
  reason: string;
  tier: string; // "core" | "optional"
  connected: boolean;
}

// A persona-default connection (the middle of the §4 hierarchy): for a connected connector, whether
// new sessions of this persona get it enabled by default.
export interface PersonaDefaultConnection {
  connector: string; // connector id
  enabled: boolean; // persona-default on/off
  connected: boolean; // is the account actually connected (else the toggle is disabled)
}

export interface PersonaDetail {
  id: string;
  name: string;
  icon: string;
  tagline: string;
  description: string;
  enabled: boolean; // persona on/off (shown in the picker)
  tools: string[];
  recommended_models: string[];
  default_permission_mode: string;
  workspace: string;
  recommends: PersonaRecommendation[];
  default_connections: PersonaDefaultConnection[];
}

export async function getPersonaDetail(id: string): Promise<PersonaDetail> {
  const res = await fetch(`${httpBase()}/v1/personas/${encodeURIComponent(id)}`);
  return res.json();
}

/** Set a persona-default connection (new sessions of this persona get it on/off by default). */
export async function setPersonaConnection(
  id: string,
  connector: string,
  enabled: boolean,
): Promise<{ ok: boolean; default_connections?: PersonaDefaultConnection[]; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/personas/${encodeURIComponent(id)}/connections`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ connector, enabled }),
  });
  return res.json();
}

/** Enable/disable the persona (whether it surfaces in the new-session picker). */
export async function setPersonaEnabled(
  id: string,
  enabled: boolean,
): Promise<{ ok: boolean; personas?: Persona[]; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/personas/${encodeURIComponent(id)}/enable`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled }),
  });
  const out = await res.json();
  if (out.ok) announcePersonasChanged();
  return out;
}

// -- Per-session connections (Sources bar + drawer, §6) -----------------------
// An effective-enabled connector for a session, with a short human detail (e.g. "#ocw-test · DMs").
// `enabled` reflects the session override/persona default so the drawer toggle shows correct state.
export interface SessionConnectedConnector {
  connector: string;
  enabled: boolean;
  detail: string;
}

// A persona-recommended connector not yet connected (drives the `⚠ N` attention count).
export interface SessionRecommendedConnector {
  connector: string;
  reason: string;
  tier: string;
  connected: boolean;
}

export interface SessionConnections {
  connected: SessionConnectedConnector[];
  recommended: SessionRecommendedConnector[];
  attention: number; // ⚠ count = recommended connectors not yet connected
}

/** `persona` = the active persona hint — required for brand-new sessions (no server-side
 * record yet), otherwise the view resolves to the default persona's defaults/recommends. */
export async function getSessionConnections(
  sessionId: string,
  persona?: string,
): Promise<SessionConnections> {
  const q = persona ? `?persona=${encodeURIComponent(persona)}` : "";
  const res = await fetch(
    `${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/connections${q}`,
  );
  return res.json();
}

/**
 * Set a per-session connection override (mute/unmute a connector for THIS session). Pass
 * `clear: true` to drop the override and inherit the persona default again.
 */
export async function setSessionConnection(
  sessionId: string,
  connector: string,
  enabled: boolean,
  clear = false,
): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/connections`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ connector, enabled, ...(clear ? { clear: true } : {}) }),
  });
  return res.json();
}

// -- Skills (SKILLS-SPEC §4) ----------------------------------------------------
// Scope = folder location: "global" (every session) or "project" (one workspace).
// The session endpoints resolve the effective menu (Settings disables + session mutes).

// Track G · G4 ①: the curator's live lifecycle for one skill, as the listing reports it — its
// own status (by the configured stale/archive windows) plus the numbers behind it. Optional
// because an older server, or a curation state that cannot be read, simply has nothing to say.
export interface SkillLifecycle {
  status?: "active" | "stale" | "pinned" | "archived" | string;
  archive_due?: boolean;
  pinned?: boolean;
  use_count?: number;
  age_days?: number;
  last_used_at?: string;
  stale_after_days?: number;
  archive_after_days?: number;
}

export interface SkillRow {
  name: string;
  description: string;
  instructions: string;
  scope: "global" | "project";
  source: string; // "local" | "uploaded"
  enabled: boolean;
  path: string;
  files?: number; // bundled resources beyond SKILL.md (§6 — rich skills are visible)
  lifecycle?: SkillLifecycle;
}

export interface SessionSkillRow {
  name: string;
  description: string;
  scope: "global" | "project";
  enabled: boolean; // false = muted for this session only
}

export interface SkillUploadPreview {
  ok: boolean;
  error?: string;
  token?: string;
  name?: string;
  description?: string;
  instructions?: string;
  files?: string[];
}

const skillUrl = (path = "") => `${httpBase()}/v1/skills${path}`;
const jsonPost = (body: unknown, method = "POST") => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export async function listSkills(workspace?: string): Promise<SkillRow[]> {
  const qs = workspace ? `?workspace=${encodeURIComponent(workspace)}` : "";
  const res = await fetch(skillUrl(qs));
  if (!res.ok) throw new Error(i18n.t("api.providerNoResponse"));
  const body = await res.json();
  if (!body || body.ok === false || !Array.isArray(body.skills)) {
    throw new Error(i18n.t("api.providerNoResponse"));
  }
  return body.skills;
}

export async function createSkill(body: {
  name: string;
  description: string;
  instructions: string;
  scope?: "global" | "project";
  workspace?: string;
}): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(skillUrl(), jsonPost(body));
  return res.json();
}

export async function updateSkill(
  name: string,
  patch: { description?: string; instructions?: string; enabled?: boolean; workspace?: string },
): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(skillUrl(`/${encodeURIComponent(name)}`), jsonPost(patch, "PATCH"));
  return res.json();
}

export async function revealSkill(name: string): Promise<{ ok: boolean; error?: string }> {
  // §6 "Show folder": the backend opens the skill's folder in the OS file manager.
  const res = await fetch(skillUrl(`/${encodeURIComponent(name)}/reveal`), jsonPost({}));
  return res.json();
}

export async function deleteSkill(
  name: string,
  workspace?: string,
): Promise<{ ok: boolean; error?: string }> {
  const qs = workspace ? `?workspace=${encodeURIComponent(workspace)}` : "";
  const res = await fetch(skillUrl(`/${encodeURIComponent(name)}${qs}`), { method: "DELETE" });
  return res.json();
}

export async function moveSkill(
  name: string,
  scope: "global" | "project",
  workspace?: string,
): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(skillUrl(`/${encodeURIComponent(name)}/move`), jsonPost({ scope, workspace }));
  return res.json();
}

export async function stageSkillUpload(
  dataB64: string,
  filename = "",
): Promise<SkillUploadPreview> {
  const res = await fetch(skillUrl("/upload"), jsonPost({ data_b64: dataB64, filename }));
  return res.json();
}

export async function confirmSkillUpload(
  token: string,
  scope: "global" | "project" = "global",
  workspace?: string,
): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(skillUrl("/upload/confirm"), jsonPost({ token, scope, workspace }));
  return res.json();
}


export async function sessionSkills(
  sessionId: string,
  workspace?: string,
): Promise<SessionSkillRow[]> {
  const qs = workspace ? `?workspace=${encodeURIComponent(workspace)}` : "";
  const res = await fetch(
    `${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/skills${qs}`,
  );
  return (await res.json()).skills ?? [];
}

export async function setSessionSkill(
  sessionId: string,
  skill: string,
  enabled: boolean,
  opts: { clear?: boolean; workspace?: string } = {},
): Promise<{ skills?: SessionSkillRow[]; ok?: boolean; error?: string }> {
  const res = await fetch(
    `${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/skills`,
    jsonPost({
      skill,
      enabled,
      ...(opts.clear ? { clear: true } : {}),
      ...(opts.workspace ? { workspace: opts.workspace } : {}),
    }),
  );
  return res.json();
}

// -- Inbox + Unattended -------------------------------------------------------
export interface AssistantTaskNavigation {
  session_navigation?: "task" | "project" | "unavailable";
  assistant_task?: { task_id: string; assistant_name: string; source: string; recipient_name: string };
  assistant_project?: { project_id: string; task_id: string; project_title: string; task_title: string; member_name: string; source_session: string };
}
export interface InboxItem extends AssistantTaskNavigation {
  // Local read projection. Never a persisted read state or a mobile receipt.
  assistant_task_result?: boolean;
  assistant_result?: { state: string; delivery_pending: boolean; delivery_retired: boolean };
  id: string;
  session_id: string;
  kind: "approval" | "question" | "notification" | "directory" | "plan";
  title: string;
  body: string;
  state: "pending" | "resolved";
  resolution: string | null;
  inbox: string;
  created_at: string;
  resolved_at: string | null;
  resolved_via?: string;
  visibility?: "inline" | "inbox";
  // Already persisted by Inbox; associates a restored prompt with its exact call.
  tool_call_id?: string | null;
  // Question metadata (ask_user): quick-reply choices + a free-text escape. Options may be rich
  // {label, description, recommended, preview} objects; `questions` is the grouped form
  // (stepper), whose resolution is a JSON object string keyed by header-or-question.
  options?: QuestionOption[];
  allow_text?: boolean;
  multi?: boolean;
  header?: string;
  questions?: GroupedQuestion[];
  // Kind-specific payload (directory: {path, writable}; …).
  data?: Record<string, any>;
  // Originating-session context (server-joined) so the Inbox is self-contained.
  session_title?: string;
  session_agent?: string | null;
  session_workspace?: string | null;
  session_exists?: boolean;
}

export async function getInbox(sessionId?: string, state?: string, includeOwnedProjects = false): Promise<InboxItem[]> {
  const context = assistantContext;
  const q = new URLSearchParams();
  if (sessionId) q.set("session_id", sessionId);
  if (state) q.set("state", state);
  // Historical assistant sessions retain their own Inbox, but only the server-opened
  // canonical conversation can request its controlled projects. A history listing is not that binding.
  if (includeOwnedProjects && sessionId === assistantConversation?.session_id) q.set("include_owned_projects", "true");
  const res = await fetch(`${httpBase()}/v1/inbox?${q.toString()}`);
  // 阶段 17m 对抗审计 R5-a（第一形态）：这里原本**没有 res.ok**，于是 500 错误体也能"成功"
  // 返回 `undefined`，事实层 `.filter` 抛异常、`refresh()` 在 setFacts 之前中断 ⇒ 整张卡
  // 静默停在零（正是它自己承诺绝不出现的"自信的零"）。失败必须**以失败的形式**到达调用方。
  if (!res.ok) throw new Error(`inbox: HTTP ${res.status}`);
  const body = await res.json();
  if (context !== assistantContext) throw new Error("account_context_changed");
  return body.items ?? [];
}

export async function resolveInboxItem(
  id: string,
  resolution: string,
): Promise<{ ok: boolean }> {
  const res = await fetch(`${httpBase()}/v1/inbox/${encodeURIComponent(id)}/resolve`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ resolution }),
  });
  const result = await res.json();
  if (!res.ok || result.ok !== true)
    throw new Error(result.error || result.message || result.detail || i18n.t("api.promptRejected"));
  return result;
}

// -- dispatched tasks (阶段 9 手机派活; 阶段 10 桌面是同一个对象的第一等现场) ----------
// One store, two entries: the phone writes a sentence through the encrypted edge, the desktop
// writes one here, and both produce the same record (`coworker/tasks.py`). The GUI reads this and
// decides nothing — every state word on screen is the one the home recorded.
export type TaskState =
  | "queued"
  | "running"
  | "answered"
  | "failed"
  | "taken_over"
  | "cancelled";

export interface TaskPendingPrompt {
  id: string;
  kind: "approval" | "question" | "directory" | "plan";
  path?: string;
  overwrite?: boolean;
}

export interface DispatchedTask extends AssistantTaskNavigation {
  inbox_item_id?: string;
  delivery_pending?: boolean;
  delivery_retired?: boolean;
  task_id: string;
  item_id: string;
  session_id: string;
  text: string;
  state: TaskState | string;
  // "mobile" = a paired device dispatched it; "desktop" = it was dispatched here.
  source: "mobile" | "desktop" | string;
  // The device's own display name; "" for a task dispatched here.
  source_label: string;
  device_id: string;
  device_name: string;
  created_at: string;
  started_at: string;
  finished_at: string;
  result: string;
  error: string;
  failure_kind: string;
  file_operation_denied?: boolean;
  pending_prompt?: TaskPendingPrompt;
  attempts: number;
  handled_by: string;
  handled_at: string;
  answered_by: string;
  answered_via: string;
  // Where the task's own thread lives, so 继续 can open it the way any session row opens
  // (read from the session index server-side; "" when the run never got as far as a thread).
  session_workspace: string;
  session_agent: string;
}

export interface TasksSnapshot {
  tasks: DispatchedTask[];
  counts: Record<string, number>;
  pending: string[];
  running: string[];
  max_judgment_ids?: number;
  desktop_workspace?: string | null;
}

export interface TaskActionResult {
  ok: boolean;
  code?: string;
  error?: string;
  changed?: boolean;
  stopped?: boolean;
  task?: DispatchedTask;
}

/** F3-2: the desktop-only exact selection posted with a new task. */
export interface TaskJudgmentSelection {
  asset_id: string;
  asset_version: string;
  judgment_ids: string[];
}

export interface TaskJudgmentMultiSelection {
  selections: TaskJudgmentSelection[];
}

export type TaskJudgmentPayload =
  | TaskJudgmentSelection
  | TaskJudgmentMultiSelection
  | "auto"
  | "none";

export interface TaskJudgmentReadMeta {
  channel?: string | null;
  kind?: string | null;
  status?: string | null;
  tuple?: Record<string, string> | null;
  snapshot_id?: string | null;
  receipt?: Record<string, unknown> | null;
  budget?: Record<string, unknown> | null;
  diagnostics?: unknown[];
  body_bytes?: number | null;
  body_judgment_ids?: string[];
  asset_sha256?: string | null;
}

export interface TaskJudgmentAttempt {
  n: number;
  at: string;
  session_id?: string;
  mode?: string;
  content_sha256?: string;
  prepared_block_sha256?: string;
  bytes?: number;
  read?: {
    channel?: string | null;
    status?: string | null;
    snapshot_id?: string | null;
    receipt_id?: string | null;
    budget?: Record<string, unknown> | null;
    diagnostics?: unknown[];
  };
}

export interface WorkspaceAdoptedCoordinate {
  section?: string;
  index?: number | string;
  digest?: string;
  judgment_id?: string;
  title?: string;
}

export interface WorkspaceActiveJudgment {
  asset_id?: string | null;
  title?: string | null;
  version?: string | null;
  digest?: string | null;
  path?: string | null;
  adopted?: WorkspaceAdoptedCoordinate[];
  captured_at?: string | number | null;
  session_id?: string | null;
}

export interface TaskJudgmentDetail {
  mode: "auto" | "selected" | "workspace_active" | "none" | "legacy" | string;
  legacy?: boolean;
  explicit?: boolean;
  multi?: boolean;
  selection?: TaskJudgmentSelection | null;
  selections?: TaskJudgmentSelection[];
  asset?: {
    asset_id: string;
    version: string;
    title: string;
    state: string;
    asset_sha256: string;
    digest?: string;
    path?: string;
  } | null;
  assets?: Array<{
    asset_id: string;
    version: string;
    title: string;
    state: string;
    asset_sha256: string;
    digest?: string;
    path?: string;
  }>;
  items?: TaskJudgmentDetail[];
  loaded_assets?: TaskJudgmentDetail[];
  adopted?: WorkspaceAdoptedCoordinate[];
  workspace_active?: WorkspaceActiveJudgment | null;
  read?: TaskJudgmentReadMeta | null;
  hashes?: { content_sha256: string; prepared_block_sha256: string; bytes: number; format?: string } | null;
  attempts?: TaskJudgmentAttempt[];
  note?: string;
}

export interface TaskDetail extends DispatchedTask {
  judgment: TaskJudgmentDetail;
  saved_artifacts?: ArtifactInfo[];
  saved_artifacts_unavailable?: boolean;
}

export interface TaskDetailResult {
  ok: boolean;
  code?: string;
  error?: string;
  task?: TaskDetail;
}

export async function getTasks(): Promise<TasksSnapshot> {
  const context = assistantContext;
  const res = await fetch(`${httpBase()}/v1/tasks`);
  if (!res.ok) throw new Error(`tasks: HTTP ${res.status}`);
  const body = await res.json();
  if (context !== assistantContext) throw new Error("account_context_changed");
  const limit = body.max_judgment_ids;
  const workspace = body.desktop_workspace;
  return {
    tasks: body.tasks ?? [],
    counts: body.counts ?? {},
    pending: body.pending ?? [],
    running: body.running ?? [],
    max_judgment_ids: Number.isSafeInteger(limit) && limit > 0 ? limit : 1,
    ...(workspace === null || typeof workspace === "string" ? { desktop_workspace: workspace || null } : {}),
  };
}

async function readTaskAction(res: Response): Promise<TaskActionResult> {
  const body = await res.json().catch(() => ({ ok: false, error: "invalid_response" }));
  return body as TaskActionResult;
}

export async function createTask(
  text: string,
  selection?: TaskJudgmentSelection | "none",
  workspace?: string,
  protectedAuthorization?: ProtectedTaskAuthorizationRequest | null,
): Promise<TaskActionResult> {
  // F3-2: the field is desktop-private. Omitting it keeps the old API shape, but
  // the creation panel always sends an explicit selection object or "none".
  const body: Record<string, unknown> = { text };
  if (selection !== undefined) body.selection = selection;
  if (workspace !== undefined) body.workspace = workspace;
  if (protectedAuthorization) body.protected_authorization = protectedAuthorization;
  const context = assistantContext;
  const res = await fetch(`${httpBase()}/v1/tasks`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const result = await readTaskAction(res);
  if (context !== assistantContext) throw new Error("account_context_changed");
  return result;
}

export async function getTaskDetail(taskId: string): Promise<TaskDetailResult> {
  const res = await fetch(`${httpBase()}/v1/tasks/${encodeURIComponent(taskId)}`, {
    cache: "no-store",
  });
  const body = await res.json().catch(() => ({ ok: false, error: "invalid_response" }));
  return body as TaskDetailResult;
}

export async function takeoverTask(taskId: string): Promise<TaskActionResult> {
  const res = await fetch(`${httpBase()}/v1/tasks/${encodeURIComponent(taskId)}/takeover`, {
    method: "POST",
  });
  return readTaskAction(res);
}

export async function cancelTask(taskId: string): Promise<TaskActionResult> {
  const res = await fetch(`${httpBase()}/v1/tasks/${encodeURIComponent(taskId)}/cancel`, {
    method: "POST",
  });
  return readTaskAction(res);
}

// -- channel subscriptions (view-only) ----------------------------------------
export interface Subscription {
  session_id: string;
  session_title: string;
  agent: string;
  channel: string;
  channel_name?: string | null; // resolved display name ("ocw-test"); address stays the id
  routing_target: string | null;
  collision: boolean; // inbound subscription == outbound Inbox routing on the same channel
}

export interface RecentChannel {
  channel: string;
  name?: string | null; // resolved display name, e.g. "ocw-test" (falls back to the address)
  last_from: string | null;
  last_text: string | null;
}

export async function getSubscriptions(): Promise<Subscription[]> {
  const res = await fetch(`${httpBase()}/v1/subscriptions`);
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  const subscriptions = (await res.json()).subscriptions;
  if (!Array.isArray(subscriptions)) throw new Error(i18n.t("api.providerNoResponse"));
  return subscriptions;
}

// -- inbox routing (where Unattended approvals/questions get mirrored) ---------
export interface InboxBinding {
  name: string;
  channel: string | null; // platform, e.g. "slack" (null = in-app Inbox only)
  target: string; // chat_id, e.g. "C0BEJNCQQ8Y"
}

export async function getInboxRouting(): Promise<InboxBinding[]> {
  const res = await fetch(`${httpBase()}/v1/inbox/routing`);
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  const bindings = (await res.json())?.bindings;
  if (!Array.isArray(bindings) || bindings.some(item => !item || typeof item.name !== "string" ||
      (item.channel !== null && typeof item.channel !== "string") || typeof item.target !== "string")) {
    throw new Error(i18n.t("api.providerNoResponse"));
  }
  return bindings;
}

export async function setInboxBinding(
  name: string,
  channel: string | null,
  target: string,
): Promise<{ ok: boolean; bindings?: InboxBinding[]; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/inbox/routing/binding`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, channel, target }),
  });
  return res.json();
}

// -- employees (阶段 1 ②: the roster, read-only) -------------------------------
// The GUI adds no roster semantics of its own: `attention` (pending Inbox items on this
// employee's sessions) and `liveness` (working / sleeping / idle) are the server's own session
// signals, and `model.source`/`model.pinned` are what tell a PIN apart from a persona's
// recommendation (`recommended_models`, advice only — appended by the server, never applied).
export interface EmployeeChannel {
  channel: string;
  target: string;
  inbox: string;
}

export interface EmployeeModel {
  model: string;
  /** pinned | pinned_fallback_global_default | pinned_unresolved | global_default |
   *  connected_default | none */
  source: string;
  ok: boolean;
  pinned: string;
  fallback_policy: string;
  problems: string[];
  warnings: string[];
}

export interface Employee {
  id: string;
  name: string;
  persona: string;
  role: string;
  /** **F-14（2026-09-27）**：角色词（岗位库的 `title`；查不到 ⇒ 缺省/空串）。**界面只读它，不回落 `role` slug**。 */
  role_title?: string;
  icon: string;
  source: "explicit" | "derived";
  enabled: boolean;
  archived: boolean;
  workspace: string;
  extra_roots: Record<string, any>[];
  model: EmployeeModel;
  recommended_models: string[];
  mode: { value: string; source: string };
  tools: { value: string[]; source: string };
  channels: EmployeeChannel[];
  memory_namespace: string;
  skills: { value: string[]; source: string };
  routines: string[];
  work_hours: { enabled: boolean; timezone: string; paused: boolean; windows: any[] };
  budget: { max_tokens: number | null; max_calls: number | null; window: string; on_exceed: string };
  owner: string;
  problems: string[];
  attention: number;
  liveness: "working" | "sleeping" | "idle" | string;
  sessions: number;
}

/** One run history row as the routines view flattens it (the subset the roster shows). */
export interface EmployeeRoutineRun {
  run_id: string;
  status: string;
  trigger: string;
  started: string;
  error: string | null;
  failure_kind: string | null;
  failure_label: string;
  failure_advice: string;
  delivered_to: string[];
  undelivered: { target: string | null; status: string; detail?: string | null }[];
}

/** One routine owned by an employee (`routines.view.routine_summary`). */
export interface EmployeeRoutine {
  id: string;
  title: string;
  employee: string;
  agent: string;
  enabled: boolean;
  schedule: string;
  schedule_kind: string;
  triggers: string[];
  next_run_iso: string;
  last_run_iso: string;
  last_status: string | null;
  run_count: number;
  state: string;
  consecutive_failures: number;
  last_failure_kind: string | null;
  last_failure_label: string;
  last_failure_advice: string;
  last_failure: EmployeeRoutineRun | null;
  last_success: EmployeeRoutineRun | null;
  newest_run: EmployeeRoutineRun | null;
  awaiting_confirmation: boolean;
  degraded_reason: string;
  delivery_inbox: string;
  notify_target: string;
}

/** A pending Inbox item this employee is waiting on (a link into the one Inbox queue). */
export interface EmployeeAttentionItem {
  id: string;
  kind: string;
  title: string;
  state: string;
  inbox: string;
  visibility: string;
  created_at: string;
  session_id: string;
  session_title: string;
}

export interface EmployeeDetail {
  ok: boolean;
  readonly?: boolean;
  error?: string;
  employee: Employee | null;
  routines: EmployeeRoutine[];
  attention_items: EmployeeAttentionItem[];
}

export async function getEmployees(includeArchived = false): Promise<Employee[]> {
  const q = includeArchived ? "?include_archived=true" : "";
  const res = await fetch(`${httpBase()}/v1/employees${q}`);
  const body = await res.json();
  if (!res.ok || body.ok === false)
    throw new Error(body.error || "the employee roster endpoint did not answer");
  return body.employees ?? [];
}

/** R4 first slice (2026-09-25): the roster page creates through the CLI's own store function. */
export async function createEmployee(payload: { name: string; persona: string }): Promise<{ ok: boolean; error?: string; id?: string }> {
  const res = await fetch(`${httpBase()}/v1/employees`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    cache: "no-store",
  });
  let body: any = {};
  try { body = await res.json(); } catch { body = {}; }
  if (!res.ok || body?.ok !== true) return { ok: false, error: String(body?.error || `创建失败（${res.status}）`) };
  return { ok: true, id: String(body?.employee?.id || "") };
}

export async function getEmployee(id: string): Promise<EmployeeDetail> {
  const res = await fetch(`${httpBase()}/v1/employees/${encodeURIComponent(id)}`);
  const body = (await res.json()) as EmployeeDetail;
  if (!res.ok)
    throw new Error(body.error || "the employee endpoint did not answer");
  return body; // `ok:false` (unknown employee) is reported to the caller, never faked empty
}

// -- projects (B3: 左栏的「按项目」与「我的团队」读的是**同一个端点**) -----------
// 一个 GET 同时给出项目树（含成员行）与团队聚合行。故意不拆成两个端点：两个端点 = 两份
// 缓存 = "同一批事实两种算法"的漂移起点（B3 §3 的同源判据）。数字全部由服务端算好。
export interface ProjectMemberRow {
  id: string;
  name: string;
  /** `resident` = 常驻员工；`project` = 项目员工。**只表达范围，不表达高低**（R24）。 */
  tenure: "resident" | "project" | string;
  role: string;
  role_title: string;
  domain: string;
  /** 非空 = 这是某个常驻员工在本项目里的分身（归那个常驻员工，不算项目员工）。 */
  resident_ref: string;
  kind: string;
  icon: string;
  archived: boolean;
  status: "active" | "queued" | "ended" | string;
  reports_to: string;
  progress: { done: number; total: number };
  artifacts: number;
  /** **W2（2026-09-27）只读指针**：这个人**自己那条流**的会话 id（他最近一次真跑起来的尝试的会话；
   *  与 `task_items[].session_id` 同一条规则，只是汇总到人这一层）。没有尝试 ⇒ 空串。
   *  只用来"点他＝进他的会话"；不是对象、不写、不参与任何权限判定。 */
  session_id?: string;
  /** Persistent project-member conversation; task attempt history remains in session_id. */
  conversation_session_id?: string;
  conversation_writable?: boolean;
}

export interface MemberConversation {
  ok:true;session_id:string;project_id:string;member_id:string;workspace:string;agent:string;created:boolean;
}
export async function openMemberConversation(projectId:string,memberId:string):Promise<MemberConversation>{
  const context=assistantContext;
  const response=await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/members/${encodeURIComponent(memberId)}/conversation`,{method:"POST"});
  const value=await response.json();
  if(context!==assistantContext)throw new Error(i18n.t("employeeView.conversationChanged"));
  if(!response.ok||!value.ok)throw new Error(value.error||i18n.t("employeeView.conversationFailed"));
  if(value.project_id!==projectId||value.member_id!==memberId||typeof value.session_id!=="string"||!value.session_id
      ||typeof value.workspace!=="string"||typeof value.agent!=="string")throw new Error(i18n.t("employeeView.conversationFailed"));
  const parts=value.session_id.split("#");
  if(parts.length!==3||parts[0]!==projectId||parts[1]!==memberId||parts[2]!=="conversation")throw new Error(i18n.t("employeeView.conversationFailed"));
  return value;
}

export interface ProjectNeedsYou {
  kind: string;
  id: string;
  text: string;
}

export interface ProjectRow {
  assistant_managed?: boolean;
  id: string;
  title: string;
  goal: string;
  /** **W25 前置（2026-09-27 第 68 回合）**：`paused` 也是项目状态的一种（**暂停 ≠ 归档**：
   *  暂停的项目**仍在列表里**，只是不再领新活）。界面读它是为了给那一处徽标；**只读**。 */
  status: "active" | "archived" | string;
  /** 项目级暂停的三件只读审计信息（谁按的／什么时候／为什么）。没暂停时分别是 `""`／`0`／`""`。
   *  它们是**项目自身在第 44 回合就有的字段**的投影——不是界面新造的第二份状态。 */
  paused_by?: string;
  paused_at?: number;
  paused_reason?: string;
  scope: string;
  workspace: string;
  coordinator_agent_id: string;
  coordinator_may_add_members: boolean;
  created_at: number;
  updated_at: number;
  archived_at: number | null;
  pinned?: boolean;
  pinned_at?: number;
  members: ProjectMemberRow[];
  archived_members: ProjectMemberRow[];
  tasks: Record<string, number>;
  task_items?: { id: string; title: string; status: string; session_id?: string }[];
  queued_tasks?: QueuedProjectTask[];
  /** 中断中的任务（带 attempt 审计 `runs`）。产物由投影**回溯最近一次已登记 artifact 的
   *  尝试**取得（中断可能发生在写产物之后、登记之前），不假定在最后一次尝试上。 */
  interrupted_tasks?: ProjectInterruptedTask[];
  artifacts: number;
  needs_you: ProjectNeedsYou[];
}

/** 一个常驻员工（R24：界面叫「常驻员工」）——名册的同一份真相。 */
export interface ResidentRow {
  id: string;
  name: string;
  role: string;
  /** **F-14（2026-09-27）**：角色词（岗位库 `title`；查不到 ⇒ 空串）。界面只读它，**不回落 `role` slug**。 */
  role_title?: string;
  domain: string;
  archived: boolean;
  /** 它在几个项目里开着分身（同一个人的在岗数，不是第二个员工）。 */
  instances: number;
  projects: string[];
}

/** 「我的团队」里的一行：**同类项目员工已聚合成一行**（R23；否则界面会被淹掉）。 */
export interface TeamRow {
  key: string;
  tenure: string;
  label: string;
  count: number;
  archived: number;
  domains: string[];
  projects: string[];
}

export interface QueuedProjectTask {
  id: string;
  title: string;
  assignee: string;
  role_id: string;
}

/** 一次任务尝试的持久审计记录（``TaskRecord.runs`` 逐项；attempt 只由服务端记账）。 */
export interface ProjectTaskRun {
  session_id?: string;
  status?: string;
  started_at?: number;
  ended_at?: number;
  reason?: string;
  artifact?: string;
  employee_id?: string;
  /** Host-recorded binding for this attempt. Older attempts omit the field. */
  judgment?: TaskJudgmentDetail;
  /** WF-41: what failed INSIDE this still-running attempt (bounded; the tools' own words).
   * Written while the attempt runs, so the project page can name it before the attempt ends. */
  live_failures?: { name?: string; label?: string; status?: string; reason?: string }[];
}

/** 中断中的项目任务（``/v1/projects`` 载荷里的 ``interrupted_tasks``，服务端同一份 truth）。
 *
 * 只读投影：重试的确认与 attempt/文件名保护都在后端，GUI 不重写这些规则。 */
export interface ProjectInterruptedTask {
  id: string;
  project_id?: string;
  title: string;
  instructions?: string;
  assignee?: string;
  role_id?: string;
  status: string;
  runs?: ProjectTaskRun[];
  report?: { summary?: string; detail?: string; artifacts?: unknown[]; at?: number };
  updated_at?: number;
}

export interface ProjectOverview {
  ok: boolean;
  readonly?: boolean;
  error?: string;
  include_archived: boolean;
  team_key: string;
  projects: ProjectRow[];
  residents: ResidentRow[];
  team: TeamRow[];
  needs_you_total: number;
}

export interface ProjectFollowupManifestEntry {
  artifact_id?: string; path: string; bytes: number; sha256: string;
}
/** Host-recorded quote association. A current association is not an attempt's input. */
export interface ProjectTaskSupplement {
  id: string; target_task_id: string; quote: string;
  source_session_id: string; source_turn_id: string; source_member_id: string;
  source_text_sha256: string; quote_start: number; quote_end: number; created_at: number;
  source_client_message_id?: string;
}
/** Exact host-claimed task input. It does not version project charter or grant permissions. */
export interface ProjectTaskSpec {
  project_id: string; task_id: string; attempt: string; title: string; instructions: string;
}
/** Host-created linkage to an explicit reported version. Never client-authored authority. */
export interface ProjectTaskFollowup {
  kind: "review"|"revision"; request_id: string;
  target_plan_task_id?: string;
  source_task_id: string; source_attempt: string; source_author: string;
  source_author_resident_ref?: string; source_report_sha256: string;
  source_manifest: ProjectFollowupManifestEntry[]; source_sha256: string;
  supplemental_manifest: ProjectFollowupManifestEntry[]; supplemental_sha256: string;
  request_sha256: string;
  /** Optional on legacy links. Frozen rows of the selected source attempt, not current feedback. */
  source_requirements?: ProjectTaskSupplement[];
  source_requirements_sha256?: string;
  /** Legacy absent/false is incomplete history, never an empty-history assertion. */
  source_task_specs?: ProjectTaskSpec[];
  source_task_specs_sha256?: string;
  source_task_specs_complete?: boolean;
}
/** Empty TaskRecord.followup means no relationship. Validate host linkage before UI use. */
export function projectTaskFollowupOf(task: {id: string; project_id?: string; followup?: unknown}|undefined): ProjectTaskFollowup|undefined {
  const link=task?.followup as Partial<ProjectTaskFollowup>|undefined;
  const text=(value:unknown):value is string=>typeof value==="string"&&!!value.trim();
  const digest=(value:unknown)=>typeof value==="string"&&/^[a-f0-9]{64}$/.test(value);
  const files=(rows:unknown,source:boolean)=>Array.isArray(rows)&&(!source||rows.length>0)&&rows.every(row=>
    row&&typeof row==="object"&&text(row.path)&&Number.isSafeInteger(row.bytes)&&row.bytes>=0&&digest(row.sha256)
    &&(!source||text(row.artifact_id)));
  if(!task||!link||typeof link!=="object"||Array.isArray(link)||!["review","revision"].includes(link.kind||"")
      ||!text(link.request_id)||!text(link.source_task_id)||link.source_task_id===task.id
      ||(link.target_plan_task_id!==undefined&&(link.kind!=="review"||link.target_plan_task_id!==task.id))
      ||!text(link.source_author)||!text(link.source_attempt)||!text(task.project_id)
      ||![link.source_report_sha256,link.source_sha256,link.supplemental_sha256,link.request_sha256].every(digest)
      ||!files(link.source_manifest,true)||!files(link.supplemental_manifest,false))return undefined;
  const sid=link.source_attempt.split("#");
  if(sid.length!==4||sid[0]!==task.project_id||sid[1]!==link.source_author||sid[2]!==link.source_task_id||!sid[3])return undefined;
  const specKeys=["source_task_specs","source_task_specs_sha256","source_task_specs_complete"];
  if(specKeys.some(key=>Object.prototype.hasOwnProperty.call(link,key))){
    if(!Array.isArray(link.source_task_specs)||link.source_task_specs.length>32
       ||!digest(link.source_task_specs_sha256)||typeof link.source_task_specs_complete!=="boolean")return undefined;
    const identities=new Set<string>();let total=0;
    for(const row of link.source_task_specs){
      if(!row||typeof row!=="object"||Array.isArray(row)||row.project_id!==task.project_id
         ||!text(row.task_id)||!text(row.attempt)||typeof row.title!=="string"||typeof row.instructions!=="string")return undefined;
      const parts=row.attempt.split("#"),identity=JSON.stringify([row.task_id,row.attempt]);
      if(parts.length!==4||parts[0]!==task.project_id||parts[2]!==row.task_id||!parts[1]||!parts[3]
         ||identities.has(identity))return undefined;
      identities.add(identity);total+=Array.from(row.title).length+Array.from(row.instructions).length;
    }
    if(total>64000)return undefined;
    if(link.source_task_specs_complete){
      const last=link.source_task_specs[link.source_task_specs.length-1];
      if(!last||last.task_id!==link.source_task_id||last.attempt!==link.source_attempt)return undefined;
    }
  }
  const artifactIds=link.source_manifest!.map(row=>row.artifact_id);
  if(new Set(artifactIds).size!==artifactIds.length)return undefined;
  return link as ProjectTaskFollowup;
}
/** Ordinary followups use the host's frozen workspace. Unknown/ordinary originals keep their existing request. */
export function projectTaskRunWorkspace(task: {id:string;project_id?:string;followup?:unknown}|undefined,
  workspace:string|undefined,assistantManaged:boolean|undefined):string|undefined {
  return assistantManaged===false&&projectTaskFollowupOf(task)?undefined:workspace;
}

export interface ProjectTaskDetail extends ProjectInterruptedTask {
  /** Optional on old detail payloads. Readonly current associations, never inferred from chat. */
  supplements?: ProjectTaskSupplement[];
  /** Readonly current report identity, computed by the host; absent on legacy reports. */
  source_report_sha256?: string; source_attempt?: string; source_author?: string;
  followup?: ProjectTaskFollowup;
  blocked_by?: {id:string;title:string}|null;
  startable?: boolean;
  can_edit_contract?: boolean;
  criteria: string[];
  report?: { summary?: string; detail?: string; artifacts?: string[]; at?: number; evidence?: {session_id?: string} };
  /** Read-only projection of the same review attempt's retained reports. */
  review_correction?: {initial_detail:string;pending_checks:string[];withdrawn_checks:{criterion:string;reason:string}[]};
  review?: {verdict?: "accept"|"reject"|"assessment_recorded"|"needs_work"|"unverified"|string; reason?: string; reviewer_name?: string; independent?: boolean; stale?:boolean;accepted?:boolean;detail?:string;review_task_id?:string;source_task_id?:string;source_sha256?:string;reviewer?:string;reviewer_session?:string;assignee_session?:string;criteria?:unknown[];source_report_sha256?:string;supplemental_sha256?:string;machine_verified?:boolean;evidence_linked?:boolean;link_reason_text?:string;checks?:unknown[];findings?:unknown[];evidence_catalog?:ReviewEvidenceChip[];evidence_short_ids?:string[]};
  /** G5：这件任务**最近一次**交接（服务端从既有 DISPATCH 事件现算，不新存状态）。 */
  handoff?: { from?: string; to?: string; reason?: string; at?: number; by?: string };
  /** 服务端给出的"要不要给转派入口"（与 fail closed 同一条判据：运行中的任务为 false）。 */
  can_handoff?: boolean;
  /** **F-16 ③（2026-09-27）**：**可并行组**——同一组里的活互不挡住（一波并行）；
   *  空/缺 ＝ 今天的行为（同岗位成链）。**只读**：界面今天不渲染它（本件零界面改动）。 */
  parallel_group?: string;
  /** Task-level Git worktree isolation record persisted on TaskRecord.isolation. */
  isolation?: Record<string, unknown> | null;
}
export interface ProjectArtifactRecord {
  id: string; path: string; kind: string; task_id: string; sha256: string; produced_by: string;
  /** Explicit delivery provenance. All absent/empty means a legacy report/run record. */
  source_session_id?: string;
  source_turn_id?: string;
  source_kind?: string;
  /** Original working file; path above remains the registered snapshot to open. */
  source_path?: string;
}
export type ProjectDeliveryVerdict = "accept" | "return";
export interface ProjectOwnerDeliveryReview {
  status: "not_reviewed" | "in_progress" | "unverified" | "assessment_recorded" | "needs_work" | "member_accepted";
  task_id?: string;
  reviewer_name?: string;
  reviewer_session?: string;
}
export interface ProjectOwnerDeliveryDecision {
  id: string; verdict: ProjectDeliveryVerdict; feedback: string; at: number;
  task_id: string; attempt: string; report_sha256: string; artifact_id: string; artifact_sha256: string;
  review_token: string; review: ProjectOwnerDeliveryReview; decided_by: "user";
}
export interface ProjectOwnerDelivery {
  task_id: string; task_title: string; attempt: string; attempt_number: number;
  report_sha256: string; artifact_id: string; artifact_sha256: string; name: string;
  revision_number: number; delivered_at: number; author_id: string; author_name: string;
  status: "pending" | "accepted" | "returned" | "superseded" | "awaiting_review" | "recorded";
  review: ProjectOwnerDeliveryReview; review_token: string; decision: ProjectOwnerDeliveryDecision | null;
  draft?: { path: string; bytes: number };
  allowed_decisions?: ProjectDeliveryVerdict[];
}
export interface ProjectDetail {
  ok: boolean; error?: string; assistant_managed?: boolean;
  coordination?: import("./projectBoard").ProjectDetailLike["coordination"];
  project: {id: string; title: string; goal: string; criteria?: string[]; revision?: number; status: string; workspace: string; coordinator_agent_id?: string; assistant_review_member?: string; messages?: import("./projectBoard").ProjectMessage[]; tasks: ProjectTaskDetail[]; artifacts: ProjectArtifactRecord[]};
  /** **口径与概览一致（2026-09-27 第 18 回合）**：`members` ＝**在册**的人；归档的人进 `archived_members`
   *  （与 `/v1/projects` 的 `members`／`archived_members` 同一个行构造器、同一份读法）。 */
  members: ProjectMemberRow[]; archived_members?: ProjectMemberRow[];
  needs_you: ProjectNeedsYou[]; tasks: Record<string, number>; artifacts: number;
  owner_deliveries?: ProjectOwnerDelivery[];
  deliverable_stacks?: DeliverableStack[];
}
export async function getProjectDetail(id: string): Promise<ProjectDetail> {
  const context = assistantContext;
  const res = await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(id)}`);
  const body = await res.json() as ProjectDetail;
  if (context !== assistantContext) throw new Error("account_context_changed");
  if (!res.ok || !body.ok || !body.project) throw new Error(body.error || "project_unavailable");
  // A normal TaskRecord serializes its absent linkage as {}. Do not manufacture a source.
  for(const task of body.project.tasks||[]){
    if(task.followup&&typeof task.followup==="object"&&!Array.isArray(task.followup)&&Object.keys(task.followup).length===0)delete task.followup;
  }
  return body;
}

export async function sendManagedProjectMemberMessage(projectId: string, memberId: string, text: string, requestKey: string) {
  const context = assistantContext;
  const path = `/v1/projects/${encodeURIComponent(projectId)}/members/${encodeURIComponent(memberId)}/messages`;
  const response = await fetch(`${httpBase()}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, request_key: requestKey }),
  });
  const data = await response.json() as {
    ok?: boolean;
    message?: import("./projectBoard").ProjectMessage;
    reply_status?: "replied" | "pending" | "unavailable";
  };
  const message = data.message;
  if (context !== assistantContext || !response.ok || data.ok !== true || message?.frm !== "user" ||
      message.to !== memberId || message.body !== text || message.refs?.request_key !== requestKey ||
      !message.id || !data.reply_status || !["replied", "pending", "unavailable"].includes(data.reply_status)) {
    throw new Error("project_member_message_unconfirmed");
  }
  return data.reply_status;
}

export async function decideProjectOwnerDelivery(projectId: string, row: ProjectOwnerDelivery,
  verdict: ProjectDeliveryVerdict, feedback: string): Promise<ProjectOwnerDeliveryDecision> {
  const context=assistantContext;
  const url=`/v1/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(row.task_id)}/deliveries/${encodeURIComponent(row.artifact_id)}/decision`;
  const payload={attempt:row.attempt,report_sha256:row.report_sha256,artifact_sha256:row.artifact_sha256,
    review_token:row.review_token,verdict,feedback:feedback.trim()};
  const res=await fetch(`${httpBase()}${url}`,{method:"POST",headers:{"Content-Type":"application/json"},
    cache:"no-store",body:JSON.stringify(payload)});
  const body=await res.json().catch(()=>({})) as { ok?: boolean; code?: string; decision?: ProjectOwnerDeliveryDecision };
  if(context!==assistantContext)throw new Error("account_context_changed");
  if(!res.ok||body.ok!==true)throw new Error(body.code||"project_owner_delivery_unconfirmed");
  const saved=body.decision;
  if(!saved||!saved.id||saved.decided_by!=="user"||saved.task_id!==row.task_id||saved.artifact_id!==row.artifact_id
      ||saved.attempt!==payload.attempt||saved.artifact_sha256!==payload.artifact_sha256||saved.report_sha256!==payload.report_sha256
      ||saved.review_token!==payload.review_token||saved.verdict!==verdict||saved.feedback!==payload.feedback)
    throw new Error("project_owner_delivery_unconfirmed");
  return saved;
}

export interface ProjectContractPatch {
  expected_revision: number;
  goal?: string;
  criteria?: string[];
  tasks?: {task_id: string; instructions?: string; criteria?: string[]}[];
}

export type ProjectContractResult =
  | {ok: true; revision: number; changed: boolean}
  | {ok: false; code?: string};

export async function updateProjectContract(id: string, patch: ProjectContractPatch): Promise<ProjectContractResult> {
  const context = assistantContext;
  const res = await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(id)}/contract`, {
    method: "PATCH", headers: {"Content-Type": "application/json"}, body: JSON.stringify(patch), cache: "no-store",
  });
  const body = await res.json() as ProjectContractResult | null;
  if (context !== assistantContext) throw new Error("account_context_changed");
  if (!res.ok || body?.ok !== true) return {ok: false, code: body?.ok === false ? body.code : undefined};
  if (!Number.isSafeInteger(body.revision) || typeof body.changed !== "boolean") return {ok: false};
  return body;
}

export interface CreateProjectTaskFollowupRequest {
  kind: "review"|"revision"; request_id: string; source_attempt: string;
  target_plan_task_id?: string;
  source_report_sha256: string; artifact_ids: string[]; assignee: string;
  feedback: string; supplemental_paths?: string[];
}
export interface CreateProjectTaskFollowupResult {
  ok: true; task: ProjectTaskDetail; idempotent: boolean; source_report_sha256: string;
}
/** Create one queued task. Execution and acceptance remain separate user actions. */
export async function createProjectTaskFollowup(
  projectId: string, sourceTaskId: string, input: CreateProjectTaskFollowupRequest,
): Promise<CreateProjectTaskFollowupResult> {
  const fail=()=>new Error(i18n.t("api.projectFollowupFailed"));
  const sid=typeof input?.source_attempt==="string"?input.source_attempt.split("#"):undefined;
  const target=input?.target_plan_task_id;
  if (!input || !["review","revision"].includes(input.kind)
      || typeof input.request_id!=="string" || !input.request_id.trim()
      || (target!==undefined&&(input.kind!=="review"||typeof target!=="string"
        || !/^[A-Za-z0-9._-]{1,128}$/.test(target)||target===sourceTaskId))
      || typeof input.assignee!=="string" || !input.assignee.trim()
      || typeof input.feedback!=="string" || (input.kind==="revision"&&!input.feedback.trim())
      || typeof input.source_report_sha256!=="string" || !/^[a-f0-9]{64}$/.test(input.source_report_sha256)
      || sid?.length!==4 || sid[0]!==projectId || sid[2]!==sourceTaskId || !sid[1] || !sid[3]
      || !Array.isArray(input.artifact_ids) || !input.artifact_ids.length
      || input.artifact_ids.some(id=>typeof id!=="string"||!id.trim())
      || new Set(input.artifact_ids).size!==input.artifact_ids.length
      || (input.supplemental_paths!==undefined && (!Array.isArray(input.supplemental_paths)
        || input.supplemental_paths.some(path=>typeof path!=="string"||!path.trim()
          || path.startsWith("/")||path.includes("\\")||path.split("/").some(part=>part===".."||part==="."))))) throw fail();
  const context=assistantContext;
  const res=await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(sourceTaskId)}/followups`,{
    method:"POST",headers:{"Content-Type":"application/json"},cache:"no-store",
    // Deliberately enumerate the contract. Author, manifests and path authority stay on the host.
    body:JSON.stringify({kind:input.kind,request_id:input.request_id,source_attempt:input.source_attempt,
      source_report_sha256:input.source_report_sha256,artifact_ids:input.artifact_ids,
      assignee:input.assignee,feedback:input.feedback,
      ...(target!==undefined?{target_plan_task_id:target}:{}),
      ...(input.supplemental_paths!==undefined?{supplemental_paths:input.supplemental_paths}:{})}),
  });
  const body=await res.json().catch(()=>({})) as CreateProjectTaskFollowupResult & {error?:string;code?:string};
  if(context!==assistantContext)throw new Error("account_context_changed");
  if(!res.ok||body.ok!==true){
    if(body.code==="project_followup_target_changed")throw new Error(i18n.t("projectDetail.followupPlanChanged"));
    throw new Error(body.error||i18n.t("api.projectFollowupFailed"));
  }
  const task=body.task, link=task?.followup;
  const selected=Array.isArray(link?.source_manifest)?link.source_manifest.map(row=>row?.artifact_id):undefined;
  if(typeof body.idempotent!=="boolean" || body.source_report_sha256!==input.source_report_sha256
      || !task || typeof task.id!=="string" || !task.id || task.id===sourceTaskId
      || (target!==undefined&&task.id!==target)
      || task.project_id!==projectId || typeof task.assignee!=="string" || !task.assignee
      || (!body.idempotent&&task.assignee!==input.assignee)
      || !link || link.kind!==input.kind || link.request_id!==input.request_id
      || link.target_plan_task_id!==target
      || link.source_task_id!==sourceTaskId || link.source_attempt!==input.source_attempt || link.source_author!==sid![1]
      || link.source_report_sha256!==input.source_report_sha256
      || !Array.isArray(link.source_manifest) || link.source_manifest.some(row=>!row||typeof row.path!=="string"||!row.path||!Number.isSafeInteger(row.bytes)||row.bytes<0||!/^[a-f0-9]{64}$/.test(row.sha256))
      || !Array.isArray(link.supplemental_manifest) || link.supplemental_manifest.length!==(input.supplemental_paths?.length||0)
      || link.supplemental_manifest.some(row=>!row||typeof row.path!=="string"||!row.path||!Number.isSafeInteger(row.bytes)||row.bytes<0||!/^[a-f0-9]{64}$/.test(row.sha256))
      || ![link.source_sha256,link.supplemental_sha256,link.request_sha256].every(sha=>typeof sha==="string"&&/^[a-f0-9]{64}$/.test(sha))
      || !Array.isArray(selected) || selected.length!==input.artifact_ids.length
      || new Set(selected).size!==selected.length || input.artifact_ids.some(id=>!selected.includes(id))
      || (!body.idempotent&&(task.status!=="queued"||!Array.isArray(task.runs)||task.runs.length!==0))) throw fail();
  return body;
}

// ── 立项：一句需求 → 计划草稿 → 一次确认 → 落成项目（定稿 §四 / §9.2） ──────────────
// `plan` 保存向导字段并只出草稿（**不建项目**），`confirm` 只有用户能批，
// `apply` 才把它落成对象模型里的项目／任职／任务。**默认两段式**（`只创建`）由前台决定：
// 前台先用 `plan`，弹窗上让用户选「只创建（默认）／创建并运行」，再 `confirm` + `apply`。
export interface ProjectPlanDraft {
  id: string;
  requirement: string;
  workspace?: string;
  owner?: string;
  template_id?: string;
  title?: string;
  goal?: string;
  employees?: { name: string; tenure: "project" | "resident"; duty: string; role_id?: string }[];
  custom_role?: string;
  stages?: { title?: string; role?: string; deliverable?: string; criteria?: string[] }[];
  roles?: { id?: string; title?: string }[];
  acceptance?: string[];
  status?: string;
  project_id?: string;
}

/** `title`：用户给的名字（三步向导第 1 步）。**非空 ⇒ 计划/项目就用它**；空 ⇒ 后端照旧用模板标题。 */
export async function planProject(
  requirement: string, workspace = "", title = "",
  manual: Pick<ProjectPlanDraft, "employees" | "custom_role"> = {},
): Promise<{ ok: boolean; plan?: ProjectPlanDraft; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/projects/plan`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      requirement, workspace: workspace || "", title: title || "",
      ...(manual.employees?.length ? { employees: manual.employees } : {}),
      ...(manual.custom_role?.trim() ? { custom_role: manual.custom_role.trim() } : {}),
    }),
    cache: "no-store",
  });
  const body: any = await res.json().catch(() => ({}));
  // 服务端没给原因时**不留自造串**（界面只显示服务端原文；无原文就不编一句）。
  if (!res.ok || body?.ok !== true || !body.plan) return { ok: false, error: String(body?.error || "") };
  return { ok: true, plan: body.plan as ProjectPlanDraft };
}

export async function confirmProjectPlan(planId: string): Promise<{ ok: boolean; plan?: ProjectPlanDraft; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/projects/plans/${encodeURIComponent(planId)}/confirm`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ approved_by: "user" }),
    cache: "no-store",
  });
  const body: any = await res.json().catch(() => ({}));
  if (!res.ok || body?.ok !== true) return { ok: false, error: String(body?.error || "") };
  return { ok: true, plan: body.plan as ProjectPlanDraft | undefined };
}

export async function applyProjectPlan(planId: string): Promise<{ ok: boolean; project_id?: string; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/projects/plans/${encodeURIComponent(planId)}/apply`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
    cache: "no-store",
  });
  const body: any = await res.json().catch(() => ({}));
  if (!res.ok || body?.ok !== true) return { ok: false, error: String(body?.error || "") };
  return { ok: true, project_id: String(body.project_id || body?.project?.id || "") };
}

export interface RunProjectTaskResult {
  ok: boolean;
  run_once?: boolean;
  status?: string;
  task_id?: string;
  artifact?: string;
  session_id?: string;
  code?: string;
  error?: string;
}

export interface ProjectTaskJudgmentRun {
  selection: TaskJudgmentSelection | "none";
  expected_assignee: string;
  expected_attempt: string;
}

export class ProjectTaskRunError extends Error {
  constructor(message: string, readonly code?: string) {
    super(message);
  }
}

export async function runProjectTask(
  projectId: string,
  taskId: string,
  workspace?: string,
  /** **第 33 回合**：`chain=true` ＝"这条链已经开工"（并运行／让他开始做）⇒ 收口后**服务端**接着派下一件；
   *  省略（旧详情页「执行」）⇒ 只跑点名那一件（原语义，一字不变）。 */
  chain = false,
  judgment?: ProjectTaskJudgmentRun,
): Promise<RunProjectTaskResult> {
  const res = await fetch(
    `${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(taskId)}/run`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...(workspace ? { workspace } : {}), ...(chain ? { chain: true } : {}),
        ...(judgment ? {selection:judgment.selection, expected_assignee:judgment.expected_assignee, expected_attempt:judgment.expected_attempt} : {}) }),
    },
  );
  const body = (await res.json()) as RunProjectTaskResult;
  if (!res.ok || body.ok === false) throw new ProjectTaskRunError(body.error || i18n.t("api.projectRunFailed"), body.code);
  return body;
}

export interface ProjectTaskRetryObservation {
  /** The last observed run's SID; "" only when the task has no runs. */
  attemptSessionId: string;
  assignee: string;
}

export interface RetryProjectTaskResult {
  ok: boolean;
  run_once?: boolean;
  task?: unknown;
  error?: string;
}

/** G5 交接（"再派单"）：把一件**没在跑**的任务交给另一个成员。
 *
 * 只由用户发起（与 `retryProjectTask` 同一条既有约定：`decided_by: "user"`），后端 fail closed
 * 拒绝运行中的任务；接收方不需要先接受，留痕复用后端既有的 DISPATCH 事件。 */
export async function handoffProjectTask(
  projectId: string,
  taskId: string,
  to: string,
  reason = "",
): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(
    `${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(taskId)}/handoff`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ to, reason, decided_by: "user" }),
    },
  );
  const body = (await res.json()) as { ok: boolean; error?: string };
  if (!res.ok || body.ok === false) throw new Error(body.error || i18n.t("api.projectHandoffFailed"));
  return body;
}

/** 显式恢复：只在用户检查过后端已保留的产物/可能的外部副作用并确认时调用。
 *
 * 确认绑定已看到的最后执行记录与接手人；后端在同一个锁内核对后只放回排队队列，
 * **不直接执行**（``run_once:false``）。拒绝后刷新并重新检查，不自动补发确认。 */
export async function retryProjectTask(
  projectId: string,
  taskId: string,
  acknowledged: boolean,
  observed: ProjectTaskRetryObservation,
): Promise<RetryProjectTaskResult> {
  if (!observed || typeof observed.attemptSessionId !== "string"
      || typeof observed.assignee !== "string" || !observed.assignee.trim()) {
    throw new Error(i18n.t("api.projectRetryFailed"));
  }
  const res = await fetch(
    `${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(taskId)}/retry`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        decided_by: "user", acknowledge_possible_side_effects: acknowledged,
        expected_attempt: observed.attemptSessionId, expected_assignee: observed.assignee,
      }),
    },
  );
  const body = (await res.json()) as RetryProjectTaskResult;
  if (!res.ok || body.ok === false) throw new Error(body.error || i18n.t("api.projectRetryFailed"));
  return body;
}

export async function getProjects(
  includeArchived = true,
  key: "domain" | "role" = "domain",
): Promise<ProjectOverview> {
  const context = assistantContext;
  const q = `?include_archived=${includeArchived ? "true" : "false"}&key=${key}`;
  const res = await fetch(`${httpBase()}/v1/projects${q}`);
  const body = (await res.json()) as ProjectOverview;
  if (context !== assistantContext) throw new Error("account_context_changed");
  if (!res.ok || body.ok === false)
    throw new Error(body.error || "the projects endpoint did not answer");
  return body; // 空列表是"真的没有项目"，不是"取不到"—— 取不到走 throw
}

export interface ProjectFeedbackEntry {
  request_id: string;
  feedback_id: string;
  project_id: string;
  work_id: string;
  unit_id: string;
  base_version_id: string;
  artifact_id: string;
  text: string;
  status: string;
  target: { kind: string };
  received_receipt_sha256: string;
}

export interface ProjectFeedbackResult {
  ok: boolean;
  project_id: string;
  status?: "accepted" | "accepted:idempotent" | "rejected";
  pending?: ProjectFeedbackEntry[];
  new_records?: number;
  rejections?: { code: string; detail: string; record_index?: number | null }[];
}

export async function getProjectFeedback(projectId: string): Promise<ProjectFeedbackResult> {
  const res = await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/feedback`);
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  return res.json();
}

export async function importProjectFeedback(projectId: string, input: {
  work_root: string;
  feedback_data_b64: string;
  preview_manifest?: string;
  render_manifest?: string;
}): Promise<ProjectFeedbackResult> {
  const res = await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/feedback`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(input),
  });
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  return res.json();
}

export interface PreparedProjectFeedback extends ProjectFeedbackResult {
  request_id: string;
  feedback_id: string;
  prompt: string;
  attachment: Attachment & { kind: "text"; text: string };
}

export async function prepareProjectFeedback(projectId: string, input: {
  request_id: string; feedback_id: string; work_root: string;
  preview_manifest?: string; render_manifest?: string;
}): Promise<PreparedProjectFeedback> {
  const res = await fetch(`${httpBase()}/v1/projects/${encodeURIComponent(projectId)}/feedback/prepare`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(input),
  });
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  return res.json();
}

export interface UnroutedItem {
  source: string;
  sender: string;
  text: string;
  reason: string;
  ts: number;
}

export async function getUnrouted(): Promise<UnroutedItem[]> {
  const res = await fetch(`${httpBase()}/v1/unrouted`);
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  const items = (await res.json())?.items;
  if (!Array.isArray(items) || items.some(item => !item || typeof item.source !== "string" ||
      typeof item.sender !== "string" || typeof item.text !== "string" ||
      typeof item.reason !== "string" || typeof item.ts !== "number")) {
    throw new Error(i18n.t("api.providerNoResponse"));
  }
  return items;
}

export async function getRecentChannels(): Promise<RecentChannel[]> {
  const res = await fetch(`${httpBase()}/v1/channels/recent`);
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  const channels = (await res.json())?.channels;
  if (!Array.isArray(channels) || channels.some(item => !item || typeof item.channel !== "string" ||
      (item.name != null && typeof item.name !== "string"))) {
    throw new Error(i18n.t("api.providerNoResponse"));
  }
  return channels;
}

export async function subscribeChannel(
  sessionId: string,
  channel: string,
): Promise<{ ok: boolean; channel?: string; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/subscriptions`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId, channel }),
  });
  return res.json();
}

export async function unsubscribeChannel(
  sessionId: string,
  channel: string,
): Promise<{ ok: boolean; removed?: boolean }> {
  const res = await fetch(`${httpBase()}/v1/subscriptions/remove`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId, channel }),
  });
  return res.json();
}

export async function getUnattended(sessionId: string): Promise<boolean> {
  const res = await fetch(
    `${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/unattended`,
  );
  return (await res.json()).unattended;
}

export async function setUnattended(
  sessionId: string,
  unattended: boolean,
): Promise<{ ok: boolean; unattended: boolean }> {
  const res = await fetch(
    `${httpBase()}/v1/sessions/${encodeURIComponent(sessionId)}/unattended`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ unattended }),
    },
  );
  return res.json();
}

export async function getSettings(): Promise<ModelSettings> {
  const res = await fetch(`${httpBase()}/v1/settings`);
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  return res.json();
}

export async function setModelKey(
  apiKey: string,
): Promise<{ ok: boolean; error?: string; has_key?: boolean; source?: string }> {
  const res = await fetch(`${httpBase()}/v1/settings/model-key`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ api_key: apiKey }),
  });
  return res.json();
}

export async function setDefaultModel(
  model: string,
): Promise<{ ok: boolean; error?: string; model?: string }> {
  const res = await fetch(`${httpBase()}/v1/settings/default-model`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model }),
  });
  return res.json();
}

export async function addModel(model: string): Promise<ModelSettings & { ok: boolean; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/settings/models/add`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model }),
  });
  return res.json();
}

export async function removeModel(model: string): Promise<ModelSettings & { ok: boolean }> {
  const res = await fetch(`${httpBase()}/v1/settings/models/remove`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model }),
  });
  return res.json();
}

export async function setOnboarded(value: boolean): Promise<{ ok: boolean; onboarded: boolean }> {
  const res = await fetch(`${httpBase()}/v1/settings/onboarded`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ value }),
  });
  return res.json();
}

// -- model providers (OpenAI, Ollama, …) --------------------------------------
export interface ProviderField {
  key: string;
  label: string;
  secret: boolean;
  required: boolean;
  help: string;
  placeholder: string;
  default?: string; // pre-filled editable value (e.g. an OpenAI-compatible vendor's endpoint)
  // Non-empty → segmented choice, not a text input. tag = tiny badge ("Easiest");
  // desc = one-liner atop the method panel; command = copyable terminal command.
  choices?: { value: string; label: string; tag?: string; desc?: string; command?: string }[];
  show_when?: Record<string, string> | null; // render only while these fields hold these values
}

export interface ProviderInfo {
  name: string;
  title: string;
  needs_key: boolean;
  fields: ProviderField[];
  configured: boolean;
  values: Record<string, string>; // non-secret stored values (e.g. base_url), for prefilling
  suggested_models: string[]; // bare model-name suggestions for the "add model" datalist
  recommended_model: string | null; // pre-filled default for this provider (e.g. qwen3-coder:30b)
  blurb?: string; // one-line note under the title ("Uses X's OpenAI-compatible API…")
  key_set_at?: string | null; // ISO date the key was last (re)saved — absent for env-only config
  last_used_at?: number | null; // epoch secs the provider last served a completion
}

export async function getProviders(): Promise<ProviderInfo[]> {
  const res = await fetch(`${httpBase()}/v1/providers`);
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  const providers = await res.json();
  if (!Array.isArray(providers) || providers.some(p => !p || typeof p.name !== "string" || typeof p.title !== "string" || !Array.isArray(p.fields) || p.fields.some((field: any) => !field || typeof field.key !== "string" || typeof field.label !== "string"))) {
    throw new Error(i18n.t("api.providerNoResponse"));
  }
  return providers;
}

export async function setProvider(
  name: string,
  fields: Record<string, string>,
): Promise<{ ok: boolean; error?: string; provider?: string; recommended_model?: string | null }> {
  const res = await fetch(`${httpBase()}/v1/providers`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, fields }),
  });
  return await readProviderResult(res);
}

/** Forget a provider's stored config (Settings ▸ Models "Remove key…"). */
export async function removeProvider(name: string): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/providers/${encodeURIComponent(name)}`, {
    method: "DELETE",
  });
  return readProviderResult(res) as Promise<{ ok: boolean; error?: string }>;
}

/** Live read-only credential check (does NOT save the key and NEVER issues a model
 *  generation). Triggered by the user's "Test" click. Success requires an actual 2xx HTTP
 *  response whose JSON body has a boolean `ok: true` — an HTTP error (even one whose body
 *  carries `ok: true`) or a malformed body is a failed check. */
export async function verifyProvider(
  name: string,
  fields: Record<string, string>,
): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/providers/verify`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, fields }),
  });
  return readProviderResult(res) as Promise<{ ok: boolean; error?: string }>;
}

export interface DiscoveredProviderModel {
  id: string;
  label?: string;
  context_window?: number;
  reasoning?: boolean;
}

export type ProviderModelSource = "live" | "cache" | "fallback";

export interface ProviderModelsResult {
  ok: boolean;
  provider: string;
  models: DiscoveredProviderModel[];
  source: ProviderModelSource;
  error?: string;
}

/** Query live/cached/fallback models for one provider (`GET /v1/providers/{provider}/models`).
 *  Degrades gracefully to `{ ok: false, models: [], source: "fallback" }` when offline or unsupported. */
export async function fetchProviderModels(
  provider: string,
  refresh = false,
): Promise<ProviderModelsResult> {
  const qs = refresh ? "?refresh=1" : "";
  try {
    const res = await fetch(
      `${httpBase()}/v1/providers/${encodeURIComponent(provider)}/models${qs}`,
    );
    if (!res.ok) {
      return {
        ok: false,
        provider,
        models: [],
        source: "fallback",
        error: i18n.t("api.providerHttp", { status: res.status }),
      };
    }
    const body = (await res.json()) as Record<string, unknown>;
    const rawModels = Array.isArray(body?.models) ? body.models : [];
    const models: DiscoveredProviderModel[] = rawModels
      .map((item): DiscoveredProviderModel | null => {
        if (typeof item === "string" && item.trim()) return { id: item.trim() };
        if (item && typeof item === "object" && typeof (item as Record<string, unknown>).id === "string") {
          const row = item as Record<string, unknown>;
          const id = String(row.id).trim();
          if (!id) return null;
          return {
            id,
            label: typeof row.label === "string" && row.label.trim() ? row.label.trim() : undefined,
            context_window: typeof row.context_window === "number" ? row.context_window : undefined,
            reasoning: typeof row.reasoning === "boolean" ? row.reasoning : undefined,
          };
        }
        return null;
      })
      .filter((m): m is DiscoveredProviderModel => m !== null);
    const rawSource = body?.source;
    const source: ProviderModelSource =
      rawSource === "live" || rawSource === "cache" || rawSource === "fallback"
        ? rawSource
        : "fallback";
    const rawErr = typeof body?.error === "string" ? body.error : "";
    return {
      ok: body?.ok !== false,
      provider: typeof body?.provider === "string" ? body.provider : provider,
      models,
      source,
      error: rawErr.trim() ? sanitizeProviderError(rawErr) : undefined,
    };
  } catch {
    return {
      ok: false,
      provider,
      models: [],
      source: "fallback",
      error: i18n.t("api.providerNoResponse"),
    };
  }
}

/** Shared strict parse, with the providers' original defaults and an optional operation fallback.
 *  Deletion supplies its own wording; provider callers do not change. Only a 2xx HTTP status PLUS a JSON body
 *  whose `ok` is exactly boolean true is a success. Non-2xx, non-JSON, missing/wrong-type
 *  or falsy `ok`, and bodies with an error message all fail closed. Error strings are kept
 *  short and non-sensitive (they come from our own server contract, not raw provider bodies). */
async function readProviderResult(res: Response, fallbackError?: string): Promise<{ ok: boolean; error?: string } & Record<string, unknown>> {
  let body: unknown = null;
  try {
    body = await res.json();
  } catch {
    if (res.status >= 200 && res.status < 300) {
      return { ok: false, error: fallbackError || i18n.t("api.providerNoResponse") };
    }
    return { ok: false, error: fallbackError || i18n.t("api.providerHttp", { status: res.status }) };
  }
  const bodyOk =
    typeof body === "object" && body !== null && (body as Record<string, unknown>).ok === true;
  // An explicit error field contradicts a success: ok:true plus a non-empty error string (or
  // any other present error value) is a failure, not a success (W1-second-review F3).
  // error null / missing is not a contradiction.
  const bodyError = typeof body === "object" && body !== null ? (body as Record<string, unknown>).error : null;
  const contradictoryError =
    bodyError !== null &&
    bodyError !== undefined &&
    !(typeof bodyError === "string" && !bodyError.trim());
  if (res.status < 200 || res.status >= 300 || !bodyOk || contradictoryError) {
    const rawError =
      typeof body === "object" && body !== null && typeof (body as Record<string, unknown>).error === "string"
        ? ((body as Record<string, unknown>).error as string)
        : "";
    const maybeError = sanitizeProviderError(rawError);
    const statusError = res.status < 200 || res.status >= 300
      ? i18n.t("api.providerHttp", { status: res.status })
      : i18n.t("api.providerFailed");
    return { ok: false, error: (fallbackError ? maybeError.trim() : maybeError) || fallbackError || statusError };
  }
  return { ok: true, ...(body as Record<string, unknown>) };
}

/** Client-side provider guess from an API key's shape (mirrors the server's detect_provider). */
export function detectProvider(apiKey: string): string | null {
  const key = (apiKey || "").trim();
  if (!key) return null;
  if (key.startsWith("sk-ant-")) return "anthropic";
  if (key.startsWith("sk-or-")) return "openrouter";
  if (key.startsWith("AIza")) return "gemini";
  if (key.startsWith("sk-") || key.startsWith("sk_")) return "openai";
  return null;
}

// -- super-agent --------------------------------------------------------------
export interface RecentSender {
  user_id: string;
  user_name: string | null;
  chat_id: string;
  chat_type: string;
  target: string;
  authorized: boolean;
  team_id?: string | null; // workspace (managed relay); null on manual Socket Mode
}

// -- direct-message routing ---------------------------------------------------
export async function getDmRoute(): Promise<string | null> {
  const res = await fetch(`${httpBase()}/v1/messaging/dm-route`);
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  const session = (await res.json())?.dm_session;
  if (session !== null && typeof session !== "string") throw new Error(i18n.t("api.providerNoResponse"));
  return session;
}

export async function setDmRoute(sessionId: string): Promise<{ ok: boolean; dm_session: string | null }> {
  const res = await fetch(`${httpBase()}/v1/messaging/dm-route`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId }),
  });
  return res.json();
}

// -- automations (scheduled tasks) --------------------------------------------
export interface Automation {
  id: string;
  title: string;
  instructions: string;
  schedule: string;
  schedule_raw?: { kind: string; cron?: string | null; fire_at?: string | null; timezone?: string };
  workspace: string;
  agent: string;
  enabled: boolean;
  next_run: number | null;
  last_run: number | null;
  last_status: string | null;
  run_count: number;
  notify_on_completion: boolean;
  // UX-023 sidebar badges: runs started since the user last opened this automation's
  // detail; `unseen_failed` = the newest unseen run errored (danger tint).
  unseen_runs?: number;
  unseen_failed?: boolean;
  seen_runs_at?: number;
  // Standing scoped approvals (§25): target-bound rules this automation may exercise
  // without asking. `entry` is the raw record entry — the revoke handle; `target` is
  // null for legacy name-only entries.
  always_allowed: { entry: string; tool: string; target: string | null }[];
}

export interface AutomationRun {
  run_id: string;
  task_id: string;
  session_id: string;
  started_at: number;
  finished_at: number | null;
  status: string;
  result_text: string | null;
  artifacts: string[];
  error: string | null;
  trigger: string;
}

export async function getAutomations(): Promise<Automation[]> {
  const res = await fetch(`${httpBase()}/v1/automations`);
  // 失败 ≠ "没有启用自动化"（阶段 17m 审计 R5-a）。
  if (!res.ok) throw new Error(`automations: HTTP ${res.status}`);
  return (await res.json()).tasks ?? [];
}

// Fired after any automation mutation the sidebar should reflect immediately
// (mark-seen, create, delete) — its poll covers the rest.
export const AUTOMATIONS_CHANGED = "coworker:automations-changed";
export function announceAutomationsChanged() {
  window.dispatchEvent(new CustomEvent(AUTOMATIONS_CHANGED));
}

/** App-wide event stream (/ws/events): session-independent server pushes — today
 * automation_run_started (the UX-026 toast). Quietly reconnects while the app is
 * open; the returned cleanup stops it for good. */
export function connectEvents(
  onEvent: (msg: { type: string; data?: Record<string, unknown> }) => void,
  onConnected?: (connection: {epoch:number;reconnected:boolean}) => void,
): () => void {
  let ws: WebSocket | null = null;
  let timer: number | null = null;
  let closed = false, generation=0, connectedEpoch=0;
  const account=assistantContext;
  const open = () => {
    if (closed || account!==assistantContext) return;
    const socket=openWebSocket(`${wsBase()}/ws/events`),epoch=++generation;
    ws=socket;
    const current=()=>!closed&&ws===socket&&generation===epoch&&account===assistantContext;
    socket.onopen = () => {
      if(!current())return;
      if(timer!==null){window.clearTimeout(timer);timer=null;}
      if (account) socket.send(JSON.stringify({ type: "assistant_context", context: account }));
      const connection={epoch:++connectedEpoch,reconnected:connectedEpoch>1};
      // Transport recovery requests fresh REST facts; it is not an authentication receipt.
      // A queued callback from a superseded socket/account cannot refresh another owner.
      queueMicrotask(()=>{if(current())onConnected?.(connection);});
    };
    socket.onmessage = (event) => {
      if(!current())return;
      try { onEvent(JSON.parse(event.data)); } catch { /* malformed frame — ignore */ }
    };
    socket.onclose = () => {
      if(!current())return;
      ws=null;
      timer=window.setTimeout(()=>{timer=null;open();},5000);
    };
  };
  open();
  return () => {
    closed = true;++generation;
    if (timer !== null) window.clearTimeout(timer);
    ws?.close();ws=null;
  };
}

/** Advance the automation's seen mark — clears its unseen-runs badge (UX-023). */
export async function markAutomationSeen(id: string): Promise<{ ok: boolean }> {
  const res = await fetch(`${httpBase()}/v1/automations/${id}/seen`, { method: "POST" });
  return res.json();
}

export async function createAutomation(payload: {
  title: string;
  instructions: string;
  cron?: string;
  fire_at?: string;
  timezone?: string;
  // §25 standing grants (the creating surface rendered them; submit IS the consent).
  // Only target-bound write entries survive server-side validation.
  permissions?: { tool: string; target: string; access: "read" | "write" }[];
}): Promise<{ ok: boolean; error?: string; task?: Automation }> {
  const res = await fetch(`${httpBase()}/v1/automations`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return res.json();
}

export async function getAutomation(id: string): Promise<{ task: Automation; runs: AutomationRun[] }> {
  const res = await fetch(`${httpBase()}/v1/automations/${encodeURIComponent(id)}`);
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  return res.json();
}

export async function updateAutomation(id: string, changes: Record<string, any>) {
  const res = await fetch(`${httpBase()}/v1/automations/${encodeURIComponent(id)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(changes),
  });
  return res.json();
}

export async function deleteAutomation(id: string) {
  const res = await fetch(`${httpBase()}/v1/automations/${encodeURIComponent(id)}`, { method: "DELETE" });
  return res.json();
}

export interface PreparedRun {
  ok: boolean;
  error?: string;
  run_id: string;
  session_id: string;
  workspace: string;
  agent: string;
  prompt: string;
}

/** Prepare a live manual run: returns the session to open + the opening prompt to send. */
export async function runAutomation(id: string): Promise<PreparedRun> {
  const res = await fetch(`${httpBase()}/v1/automations/${encodeURIComponent(id)}/run`, { method: "POST" });
  return res.json();
}

/** Mark a manual run complete after its first turn finished. */
export async function finalizeAutomationRun(id: string, runId: string) {
  const res = await fetch(
    `${httpBase()}/v1/automations/${encodeURIComponent(id)}/runs/${encodeURIComponent(runId)}/finalize`,
    { method: "POST" },
  );
  return res.json();
}

export async function allowUser(
  name: string,
  userId: string,
  teamId?: string | null,
  displayName?: string,
) {
  const res = await fetch(`${httpBase()}/v1/connectors/${encodeURIComponent(name)}/allow`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      user_id: userId,
      ...(teamId ? { team_id: teamId } : {}),
      // Directory picks carry the display name so the chip is readable at once.
      ...(displayName ? { name: displayName } : {}),
    }),
  });
  return res.json();
}

// One workspace member from the roster (people picker; users:read, cached locally).
export interface SlackMember {
  id: string;
  name: string;
  handle: string;
  guest: boolean;
}

// One channel from the workspace roster. Private channels appear only where the
// bot is a member (Slack API constraint); is_member=false → "invite @KDNA Work" hint.
export interface SlackChannelEntry {
  id: string;
  name: string;
  is_private: boolean;
  is_member: boolean;
}

/** Workspace member roster for the people picker (teamId "default" = manual Socket Mode). */
export async function getSlackDirectory(
  teamId: string,
  q = "",
): Promise<{ ok: boolean; error?: string; members?: SlackMember[] }> {
  const res = await fetch(
    `${httpBase()}/v1/connectors/slack/workspaces/${encodeURIComponent(teamId)}/directory?q=${encodeURIComponent(q)}`,
  );
  return res.json();
}

/** Channel roster for the channel typeahead (name → id resolution). */
export async function getSlackChannels(
  teamId: string,
  q = "",
): Promise<{ ok: boolean; error?: string; channels?: SlackChannelEntry[] }> {
  const res = await fetch(
    `${httpBase()}/v1/connectors/slack/workspaces/${encodeURIComponent(teamId)}/channels?q=${encodeURIComponent(q)}`,
  );
  return res.json();
}

/** Resolve a parked unauthorized message (§19): dismiss / allow / allow_deliver. */
export async function resolveUnauthorized(
  name: string,
  itemId: string,
  action: "dismiss" | "allow" | "allow_deliver",
): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(
    `${httpBase()}/v1/connectors/${encodeURIComponent(name)}/unauthorized/${encodeURIComponent(itemId)}`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action }),
    },
  );
  return res.json();
}

export async function disallowUser(name: string, userId: string, teamId?: string | null) {
  const res = await fetch(`${httpBase()}/v1/connectors/${encodeURIComponent(name)}/disallow`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(teamId ? { user_id: userId, team_id: teamId } : { user_id: userId }),
  });
  return res.json();
}

export async function addSlackApprovalOwner(
  userId: string,
  displayName?: string,
): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/connectors/slack/approval-owners/add`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      user_id: userId,
      ...(displayName ? { name: displayName } : {}),
    }),
  });
  return res.json();
}

export async function removeSlackApprovalOwner(
  userId: string,
): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/connectors/slack/approval-owners/remove`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_id: userId }),
  });
  return res.json();
}

/** Stop relaying one managed Slack workspace (the app stays installed in Slack). */
export async function disconnectSlackWorkspace(teamId: string): Promise<{ ok: boolean; error?: string; remaining_workspaces?: number }> {
  const res = await fetch(
    `${httpBase()}/v1/connectors/slack/workspaces/${encodeURIComponent(teamId)}/disconnect`,
    { method: "POST" },
  );
  return res.json();
}

/** Drop ONE Gmail mailbox; the default pointer moves to the next account. */
export async function disconnectGmailAccount(email: string): Promise<{ ok: boolean; error?: string; remaining_accounts?: number }> {
  const res = await fetch(
    `${httpBase()}/v1/connectors/gmail/accounts/${encodeURIComponent(email)}/disconnect`,
    { method: "POST" },
  );
  return res.json();
}

export async function setGmailDefaultAccount(email: string): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(
    `${httpBase()}/v1/connectors/gmail/accounts/${encodeURIComponent(email)}/default`,
    { method: "POST" },
  );
  return res.json();
}

/** Drop ONE Google Calendar account; the default pointer moves to the next one. */
export async function disconnectGcalAccount(email: string): Promise<{ ok: boolean; error?: string; remaining_accounts?: number }> {
  const res = await fetch(
    `${httpBase()}/v1/connectors/google_calendar/accounts/${encodeURIComponent(email)}/disconnect`,
    { method: "POST" },
  );
  return res.json();
}

export async function setGcalDefaultAccount(email: string): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(
    `${httpBase()}/v1/connectors/google_calendar/accounts/${encodeURIComponent(email)}/default`,
    { method: "POST" },
  );
  return res.json();
}

/** Drop ONE account of a generic multi-account connector (notion, attio,
 * posthog, …); the default pointer moves to the next account. */
export async function disconnectAccount(connector: string, accountId: string): Promise<{ ok: boolean; error?: string; remaining_accounts?: number }> {
  const res = await fetch(
    `${httpBase()}/v1/connectors/${encodeURIComponent(connector)}/accounts/${encodeURIComponent(accountId)}/disconnect`,
    { method: "POST" },
  );
  return res.json();
}

export async function setDefaultAccount(connector: string, accountId: string): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(
    `${httpBase()}/v1/connectors/${encodeURIComponent(connector)}/accounts/${encodeURIComponent(accountId)}/default`,
    { method: "POST" },
  );
  return res.json();
}

/** Replace the "Never show agents" lists (senders and/or labels; omit to keep). */
export async function setGmailFilters(filters: { senders?: string[]; labels?: string[] }): Promise<{ ok: boolean; filters?: GmailFilters; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/connectors/gmail/filters`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(filters),
  });
  return res.json();
}

// GitHub relay health, the Slack three-layer shape: shared relay socket /
// cloud sign-in / per-installation token health (+ missed-event counts).
export interface GithubStatus {
  ok: boolean;
  mode: string;
  relay: { state: string; reconnects: number; last_event_at: number | null; last_error: string };
  signed_in: boolean;
  installs: Record<string, { token_ok: boolean }>;
  missed: Record<string, number>;
}

export async function getGithubStatus(): Promise<GithubStatus> {
  const res = await fetch(`${httpBase()}/v1/connectors/github/status`);
  return res.json();
}

/** Stop relaying ONE GitHub App installation to this computer. */
export async function disconnectGithubInstallation(installationId: string): Promise<{ ok: boolean; error?: string; remaining_installs?: number }> {
  const res = await fetch(
    `${httpBase()}/v1/connectors/github/installations/${encodeURIComponent(installationId)}/disconnect`,
    { method: "POST" },
  );
  return res.json();
}

/** Drop ONE HubSpot portal; the default pointer moves to the next portal. */
export async function disconnectHubSpotPortal(hubId: string): Promise<{ ok: boolean; error?: string; remaining_portals?: number }> {
  const res = await fetch(
    `${httpBase()}/v1/connectors/hubspot/portals/${encodeURIComponent(hubId)}/disconnect`,
    { method: "POST" },
  );
  return res.json();
}

export async function setHubSpotDefaultPortal(hubId: string): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(
    `${httpBase()}/v1/connectors/hubspot/portals/${encodeURIComponent(hubId)}/default`,
    { method: "POST" },
  );
  return res.json();
}

/** Replace the hidden-fields denylist (properties stripped from agent reads). */
export async function setHubSpotHiddenFields(fields: string[]): Promise<{ ok: boolean; hidden_fields?: string[]; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/connectors/hubspot/hidden-fields`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ hidden_fields: fields }),
  });
  return res.json();
}

/** Slack health, three honest layers: relay socket / cloud sign-in / per-team tokens. */
export interface SlackStatus {
  mode: string; // "relay" | "" (manual/off)
  relay: {
    state: "live" | "reconnecting" | "offline";
    reconnects: number;
    last_event_at: number | null;
    last_error: string;
  };
  signed_in: boolean;
  teams: Record<string, { token_ok: boolean }>;
}

export async function getSlackStatus(): Promise<SlackStatus> {
  const res = await fetch(`${httpBase()}/v1/connectors/slack/status`);
  return res.json();
}

export type Handlers = {
  onEvent: (event: WsEvent) => void;
  onOpen?: () => void;
  onClose?: (event?:CloseEvent) => void;
};

export type PermissionMode = "discuss" | "interactive" | "auto" | "plan" | "custom";
export function isPermissionMode(value: unknown): value is PermissionMode {
  return typeof value === "string" && ["discuss", "interactive", "auto", "plan", "custom"].includes(value);
}

export class Session {
  private ws: WebSocket;
  // Payloads sent before the socket finished opening, replayed on `onopen`. Belt-and-suspenders
  // against the first message being dropped if the user sends in the connect window.
  private outbox: object[] = [];
  private accountContext = "";
  private lastSequence = -1;

  constructor(readonly sessionId: string, workspace: string, agent: string, handlers: Handlers) {
    const q = `?workspace=${encodeURIComponent(workspace)}&agent=${encodeURIComponent(agent)}`;
    // **2026-09-27 修（窗 81 的白屏）**：这一行**只有它没编码 sessionId**，而项目员工的会话 id
    // 形状是 `项目#员工#任务#run`（天然带 `#`）⇒ `new WebSocket` 直接抛
    // `Failed to construct 'WebSocket': The URL contains a fragment identifier` ⇒ React 渲染期抛错 ⇒ **整页白屏**。
    // 与 REST 侧（本文件 30 处）**同一写法**：`encodeURIComponent(sessionId)`（`#` → `%23`）。
    // 再兜一层：**任何**连连接都造不出来的情况（URL 不成立／构造抛错）⇒ 按"连不上"处理，
    // 走既有那条断开/重连的呈现，**不许把整页打崩**（窗 81 就是在这里白屏的）。
    let socket: WebSocket;
    try {
      socket = openWebSocket(`${wsBase()}/ws/session/${encodeURIComponent(sessionId)}${q}`);
    } catch {
      socket = unreachableSocket();
      queueMicrotask(() => handlers.onClose?.());
    }
    this.ws = socket;
    const context = isAssistantSession(sessionId) ? assistantContext : "";
    this.accountContext = context;
    this.ws.onmessage = (e) => {
      if(context&&context!==assistantContext)return;
      const event=JSON.parse(e.data) as WsEvent;
      if(Number.isSafeInteger(event.event_seq)) {
        if(event.event_seq! <=this.lastSequence)return;
        this.lastSequence=event.event_seq!;
      }
      handlers.onEvent(event);
    };
    this.ws.onopen = () => {
      if (context && context !== assistantContext) { this.outbox = []; this.ws.close(); return; }
      if (context) this.ws.send(JSON.stringify({ type: "assistant_context", context }));
      this.flush();
      handlers.onOpen?.();
    };
    this.ws.onclose = (event) => {
      if (context && context === assistantContext && event.code === 1008) announceWallRecheck();
      handlers.onClose?.(event);
    };
  }

  private flush() {
    if (this.ws.readyState !== WebSocket.OPEN) return;
    const pending = this.outbox;
    this.outbox = [];
    for (const p of pending) this.ws.send(JSON.stringify(p));
  }

  private send(payload: object) {
    if (this.accountContext && this.accountContext !== assistantContext) { this.outbox = []; this.ws.close(); return; }
    if (this.ws.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(payload));
    // Still connecting: queue and flush on open rather than silently dropping.
    else if (this.ws.readyState === WebSocket.CONNECTING) this.outbox.push(payload);
  }

  /** `model` = the composer's CURRENT selection, carried on every message so the turn uses
   * exactly what the user sees — immune to set_model races across reconnects (a new cowork
   * session always reconnects once to adopt its scratch dir, which could drop a queued
   * set_model and leave the engine on a stale/resumed model; found 2026-07-04). */
  userMessage(
    text: string,
    attachments?: unknown[],
    model?: string,
    skill?: string,
    clientMessageId: string = crypto.randomUUID(),
    judgmentSelection?: TaskJudgmentPayload,
    protectedAuthorization?: ProtectedTaskAuthorizationRequest | ProtectedTaskAuthorizationRequest[] | null,
    options?: { ephemeral?: boolean; soulMuted?: boolean },
  ) {
    // User input is never queued for a future connection. A synchronous failure
    // must reach the composer while it still owns the complete draft.
    if(this.ws.readyState!==WebSocket.OPEN||(this.accountContext&&this.accountContext!==assistantContext))throw new Error("message_not_sent");
    const hasProtAuth = Array.isArray(protectedAuthorization)
      ? protectedAuthorization.length > 0
      : Boolean(protectedAuthorization);
    this.ws.send(JSON.stringify({
      type: "user_message",
      client_message_id:clientMessageId,
      text,
      ...(model ? { model } : {}),
      ...(attachments?.length ? { attachments } : {}),
      ...(judgmentSelection === undefined ? {} : { judgment_selection: judgmentSelection }),
      ...(hasProtAuth ? { protected_authorization: protectedAuthorization } : {}),
      ...(options?.ephemeral ? { ephemeral: true } : {}),
      ...(options?.soulMuted ? { soul_muted: true } : {}),
      // Force-run (SKILLS-SPEC §4.1): the composer's /skill pick rides as its own field;
      // the server validates it against the session's effective menu and frames the turn.
      ...(skill ? { skill } : {}),
    }));
    return clientMessageId;
  }

  private sendPrompt(kind: import("./types").PromptKind, prompt: import("./types").PromptIdentity, payload: object) {
    if (!prompt || typeof prompt.prompt_id !== "string" || !prompt.prompt_id.trim() ||
        prompt.prompt_kind !== kind || prompt.session_id !== this.sessionId)
      throw new Error(i18n.t("api.promptCannotBeAnswered"));
    // Never queue an authorization for a future connection or silently lose it on a closed one.
    if (this.ws.readyState !== WebSocket.OPEN)
      // WF-16/WF-24 (Owner 2026-09-26 口径): the sentence the person reads is the product's own —
      // no transport English inside it. The machine-readable half rides on the error's `code`,
      // which a surface can branch on without showing anyone the transport's wording.
      throw Object.assign(new Error(i18n.t("chat.disconnected")), { code: "chat_disconnected" });
    this.send({ ...payload, prompt_id: prompt.prompt_id });
  }

  approve(decision: string, prompt: import("./types").PromptIdentity) {
    this.sendPrompt("approval", prompt, { type: "approval", decision });
  }

  // Reply to a `request_directory` prompt: grant a folder (with access level) or decline.
  respondDirectory(granted: boolean, path: string | undefined, writable: boolean | undefined, prompt: import("./types").PromptIdentity) {
    this.sendPrompt("directory", prompt, { type: "directory_response", granted, ...(path ? { path } : {}), writable: !!writable });
  }

  // Reply to a `propose_plan` prompt: approve (choosing the execution mode) or reject with feedback.
  respondPlan(approved: boolean, mode: string | undefined, feedback: string | undefined, prompt: import("./types").PromptIdentity) {
    this.sendPrompt("plan", prompt, {
      type: "plan_response",
      approved,
      ...(mode ? { mode } : {}),
      ...(feedback ? { feedback } : {}),
    });
  }

  // Answer a live `ask_user` prompt (attended sessions; unattended ones answer via the Inbox).
  respondQuestion(answer: string, prompt: import("./types").PromptIdentity) {
    this.sendPrompt("question", prompt, { type: "question_response", answer });
  }

  interrupt() {
    this.send({ type: "interrupt" });
  }

  // Re-run a turn that ended in a provider error — no new user message; the server
  // guards on the history tail so a stray frame is a no-op.
  retry() {
    this.send({ type: "retry" });
  }

  setMode(mode: string) {
    if (!isPermissionMode(mode)) throw new Error(i18n.t("api.permissionModeInvalid"));
    if (this.ws.readyState !== WebSocket.OPEN)
      throw new Error(i18n.t("api.permissionModeOffline"));
    const request_id = crypto.randomUUID();
    // An authorization change is never queued for another connection.
    this.ws.send(JSON.stringify({ type: "set_mode", mode, request_id }));
    return request_id;
  }

  setModel(model: string) {
    this.send({ type: "set_model", model });
  }

  close() {
    // Detach before closing: this socket's async `close` event may land AFTER the
    // successor session's `open` (observed when switching into an automation-run
    // session), and a torn-down socket must not clobber the new one's connected state.
    this.ws.onopen = null;
    this.ws.onmessage = null;
    this.ws.onclose = null;
    this.ws.close();
  }
}

// --------------------------------------------------------------------------- //
// KDNA asset panel API (Phase 3)
// --------------------------------------------------------------------------- //

export interface KdnaCliInfo {
  available: boolean;
  command: string[];
}

export interface KdnaStatus {
  workspace: string | null;
  cli: {
    kdna: KdnaCliInfo;
  };
}

export interface KdnaAsset {
  path: string;
  name: string;
  relative: string;
  size_bytes: number;
}

export interface KdnaCommandResult {
  ok: boolean;
  exit_code?: number;
  stdout?: string;
  stderr?: string;
  json?: unknown;
  error?: string;
}

export async function getKdnaStatus(): Promise<KdnaStatus> {
  const res = await fetch(`${httpBase()}/v1/kdna/status`);
  if (!res.ok) throw new Error(i18n.t("api.judgmentAssetsUnreadable"));
  return res.json();
}

export async function getKdnaAssets(): Promise<KdnaAsset[]> {
  const res = await fetch(`${httpBase()}/v1/kdna/assets`);
  if (!res.ok) throw new Error(i18n.t("api.judgmentAssetsUnreadable"));
  const d = await res.json();
  if (!Array.isArray(d.assets)) throw new Error("Invalid asset list");
  return d.assets;
}

export async function kdnaInspect(asset: string): Promise<KdnaCommandResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/inspect`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ asset }),
  });
  return res.json();
}

// KDNA lineage / provenance API (Phase 9)
export interface KdnaLineageChangelog {
  version: string;
  date?: string;
  changes?: string;
}

export interface KdnaLineageStage {
  id?: string;
  name: string;
  level?: string;
  description?: string;
}

export interface KdnaLineage {
  ok: boolean;
  engine?: string;
  asset_id?: string;
  asset_uid?: string;
  title?: string;
  summary?: string;
  version?: string;
  asset_type?: string;
  license?: string;
  language?: string;
  created_at?: string;
  updated_at?: string;
  creator?: { name?: string; id?: string };
  lineage?: { type?: string; fork_of?: string | null; derived_from?: string | null };
  changelog?: KdnaLineageChangelog[];
  stages?: KdnaLineageStage[];
  version_notes?: unknown[];
  error?: string;
  core_fallback_reason?: string;
}

export async function kdnaLineage(asset: string): Promise<KdnaLineage> {
  const res = await fetch(`${httpBase()}/v1/kdna/lineage`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ asset }),
  });
  if (!res.ok) throw new Error(i18n.t("api.judgmentAssetsUnreadable"));
  return res.json();
}

// KDNA first-run sample API (Phase 10)
export interface KdnaSampleInfo {
  ok: boolean;
  available: boolean;
  name?: string;
  size_bytes?: number;
  info?: KdnaLineage | null;
  error?: string;
}

export async function kdnaSample(): Promise<KdnaSampleInfo> {
  const res = await fetch(`${httpBase()}/v1/kdna/sample`);
  if (!res.ok) throw new Error(i18n.t("api.judgmentAssetsUnreadable"));
  return res.json();
}

export interface KdnaSampleInstallResult {
  ok: boolean;
  path?: string;
  already_present?: boolean;
  error?: string;
}

export async function kdnaSampleInstall(): Promise<KdnaSampleInstallResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/sample/install`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
  });
  return res.json();
}

export async function kdnaValidate(
  asset: string,
  runtime = false,
): Promise<KdnaCommandResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/validate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ asset, runtime }),
  });
  return res.json();
}

export async function kdnaPlanLoad(asset: string): Promise<KdnaCommandResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/plan-load`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ asset }),
  });
  return res.json();
}

export async function kdnaLoad(
  asset: string,
  profile = "compact",
  asFormat: "json" | "prompt" = "json",
): Promise<KdnaCommandResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/load`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ asset, profile, as_format: asFormat }),
  });
  return res.json();
}

// --------------------------------------------------------------------------- //
// KDNA activation lifecycle API (Phase 6)
// --------------------------------------------------------------------------- //

export interface KdnaActivationRecord {
  path: string;
  name: string;
  asset_id: string | null;
  version: string | null;
  digest: string | null;
  profile: string;
  state: "active" | "disabled";
  activated_at: string;
  plan_summary: Record<string, unknown>;
  capsule_summary: Record<string, unknown>;
}

export interface KdnaActivationStatus {
  workspace: string;
  store_file: string;
  active: string | null;
  active_record: KdnaActivationRecord | null;
  assets: KdnaActivationRecord[];
  backend: { available: boolean; version: string | null };
}

export interface KdnaActivationResult {
  ok: boolean;
  error?: string;
  activation?: KdnaActivationRecord;
  engine?: string;
  plan?: unknown;
  detail?: unknown;
}

export async function getKdnaActivation(): Promise<KdnaActivationStatus> {
  const res = await fetch(`${httpBase()}/v1/kdna/activation`);
  if (!res.ok) throw new Error(i18n.t("api.judgmentAssetsUnreadable"));
  return res.json();
}

export async function kdnaActivate(
  asset: string,
  profile?: string,
  confirmed = true,
  password?: string,
): Promise<KdnaActivationResult> {
  // password authorizes a licensed-password asset (B0). Never sent when absent.
  // profile omitted → the backend consumption-profile switch decides (联动待命),
  // with the old-asset fallback; an explicit profile is honored verbatim.
  const body: Record<string, unknown> = { asset, confirmed };
  if (profile) body.profile = profile;
  if (password) body.password = password;
  const res = await fetch(`${httpBase()}/v1/kdna/activate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return res.json();
}

export async function kdnaDeactivate(
  asset?: string,
): Promise<KdnaActivationResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/deactivate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(asset ? { asset } : {}),
  });
  return res.json();
}

export async function kdnaSetActivationState(
  asset: string,
  state: "active" | "disabled",
): Promise<KdnaActivationResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/activation/state`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ asset, state }),
  });
  return res.json();
}

// --------------------------------------------------------------------------- //
// KDNA asset creation API (Phase 6+)
// --------------------------------------------------------------------------- //

export interface KdnaCreateParams {
  asset_id: string;
  title: string;
  axioms: (string | Record<string, unknown>)[];
  version?: string;
  highest_question?: string;
  boundaries?: string[];
  worldview?: string[];
  value_order?: string[];
  judgment_role?: { acts_as?: string; does_not_act_as?: string; responsibility?: string };
  summary?: string;
  description?: string;
  language?: string;
  keywords?: string[];
  out?: string;
}

export interface KdnaCreateResult {
  ok: boolean;
  error?: string;
  path?: string;
  asset_id?: string;
  version?: string;
  digest?: string;
  engine?: string;
  message?: string;
  validation?: { ok: boolean; validation?: unknown };
}

export async function kdnaCreate(
  params: KdnaCreateParams,
): Promise<KdnaCreateResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/create`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
  return res.json();
}

// --------------------------------------------------------------------------- //
// KDNA create-draft API (Wave 2 — create-side cold start)
// --------------------------------------------------------------------------- //

export interface KdnaDraftAxiom {
  one_sentence: string;
  full_statement?: string;
  applies_when?: string[];
}

export interface KdnaDraft {
  asset_id: string;
  title: string;
  summary?: string;
  highest_question?: string;
  axioms: KdnaDraftAxiom[];
  boundaries?: string[];
  worldview?: string[];
  value_order?: string[];
  judgment_role?: { acts_as?: string; does_not_act_as?: string; responsibility?: string };
  keywords?: string[];
}

export interface KdnaDraftResult {
  ok: boolean;
  error?: string;
  ai_generated?: boolean;
  source?: "llm" | "template";
  note?: string;
  draft?: KdnaDraft;
}

export async function kdnaCreateDraft(intent: string): Promise<KdnaDraftResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/create/draft`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ intent }),
  });
  return res.json();
}

// --------------------------------------------------------------------------- //
// KDNA note sources (Wave 7 materials layer) — read-only
// --------------------------------------------------------------------------- //

export interface KdnaObsidianVault {
  path: string;
  name: string;
  exists: boolean;
}

export interface KdnaObsidianNote {
  path: string;
  size: number;
  modified: number;
}

export interface KdnaObsidianSearchHit {
  path: string;
  matches: { line: number; text: string }[];
}

export interface KdnaNoteContent {
  ok: boolean;
  path?: string;
  content?: string;
  truncated?: boolean;
  error?: string;
}

export interface KdnaNotesResult {
  ok: boolean;
  error?: string;
  vaults?: KdnaObsidianVault[];
  notes?: KdnaObsidianNote[];
  hits?: KdnaObsidianSearchHit[];
  count?: number;
}

export async function kdnaNotesObsidianVaults(): Promise<KdnaNotesResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/notes/obsidian/vaults`);
  return res.json();
}

export async function kdnaNotesObsidianList(
  vault: string,
  folder?: string,
): Promise<KdnaNotesResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/notes/obsidian/list`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ vault, folder }),
  });
  return res.json();
}

export async function kdnaNotesObsidianSearch(
  vault: string,
  query: string,
): Promise<KdnaNotesResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/notes/obsidian/search`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ vault, query }),
  });
  return res.json();
}

export async function kdnaNotesObsidianRead(
  vault: string,
  path: string,
): Promise<KdnaNoteContent> {
  const res = await fetch(`${httpBase()}/v1/kdna/notes/obsidian/read`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ vault, path }),
  });
  return res.json();
}

export interface KdnaFeishuStatus {
  ok: boolean;
  installed?: boolean;
  auth?: { ok: boolean };
  error?: string;
}

export interface KdnaFeishuFetchResult {
  ok: boolean;
  stdout?: string;
  json?: unknown;
  error?: string;
}

export async function kdnaNotesFeishuStatus(): Promise<KdnaFeishuStatus> {
  const res = await fetch(`${httpBase()}/v1/kdna/notes/feishu/status`);
  return res.json();
}

export async function kdnaNotesFeishuFetch(doc: string): Promise<KdnaFeishuFetchResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/notes/feishu/fetch`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ doc, doc_format: "markdown" }),
  });
  return res.json();
}

export async function kdnaNotesFeishuSearch(query: string): Promise<KdnaFeishuFetchResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/notes/feishu/search`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query }),
  });
  return res.json();
}

// --------------------------------------------------------------------------- //
// KDNA material extraction (Wave 7.4) — material -> candidate judgment cards
// --------------------------------------------------------------------------- //

export interface KdnaCandidate {
  kind: "axiom" | "boundary" | "value" | "role";
  statement: string;
  applies_when: string;
  not_when: string;
  risk: string;
  source_refs: string[];
  ai_generated: boolean;
  interviewed?: boolean;
}

export interface KdnaExtractResult {
  ok: boolean;
  error?: string;
  note?: string;
  source?: "llm";
  candidates?: KdnaCandidate[];
  material_count?: number;
  source_digest?: string;
}

export async function kdnaCreateExtract(
  intent: string,
  materials: { source: string; title: string; content: string }[],
): Promise<KdnaExtractResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/create/extract`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ intent, materials }),
  });
  return res.json();
}

// --------------------------------------------------------------------------- //
// KDNA interview mode (Wave 6.2) — elicit the human's judgment to fill gaps
// --------------------------------------------------------------------------- //

export interface KdnaInterviewTarget {
  card_index: number;
  kind: string;
  field: string;
  statement: string;
}

export interface KdnaInterviewProgress {
  answered: number;
  skipped: number;
  done: number;
  total: number;
}

export interface KdnaInterviewState {
  ok: boolean;
  error?: string;
  note?: string;
  session_id?: string;
  status?: "in_progress" | "converged";
  gaps_total?: number;
  question?: string;
  question_source?: "llm" | "template";
  target?: KdnaInterviewTarget;
  progress?: KdnaInterviewProgress;
  candidates?: KdnaCandidate[];
}

export async function kdnaInterviewStart(
  intent: string,
  materials: { source: string; title: string; content: string }[],
  candidates: KdnaCandidate[],
): Promise<KdnaInterviewState> {
  const res = await fetch(`${httpBase()}/v1/kdna/interview/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ intent, materials, candidates }),
  });
  return res.json();
}

export async function kdnaInterviewAnswer(
  sessionId: string,
  answer: string,
  skip = false,
): Promise<KdnaInterviewState> {
  const res = await fetch(`${httpBase()}/v1/kdna/interview/answer`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId, answer, skip }),
  });
  return res.json();
}

// --------------------------------------------------------------------------- //
// KDNA judgment-in-work signals (Wave 8 evidence loop) — opt-in, local-only
// --------------------------------------------------------------------------- //

export interface KdnaSignalsStatus {
  ok: boolean;
  enabled: boolean;
  total_signals: number;
}

export interface KdnaSignalAssetSummary {
  asset_id: string;
  total: number;
  helped: number;
  neutral: number;
  hindered: number;
  user_reported: number;
  observed: number;
  first_ts: number | null;
  last_ts: number | null;
}

export interface KdnaSignalsSummary {
  ok: boolean;
  enabled: boolean;
  total_signals: number;
  assets: KdnaSignalAssetSummary[];
  framing: string;
}

export async function kdnaSignalsStatus(): Promise<KdnaSignalsStatus> {
  const res = await fetch(`${httpBase()}/v1/kdna/signals/status`);
  return res.json();
}

export async function kdnaSignalsEnable(enabled: boolean): Promise<{ ok: boolean; enabled: boolean }> {
  const res = await fetch(`${httpBase()}/v1/kdna/signals/enable`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled }),
  });
  return res.json();
}

export async function kdnaSignalsRecord(
  assetId: string,
  outcome: "helped" | "neutral" | "hindered",
  assetVersion = "",
): Promise<{ ok: boolean; error?: string; note?: string }> {
  const res = await fetch(`${httpBase()}/v1/kdna/signals/record`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ asset_id: assetId, outcome, asset_version: assetVersion }),
  });
  return res.json();
}

export async function kdnaSignalsSummary(assetId?: string): Promise<KdnaSignalsSummary> {
  const res = await fetch(
    `${httpBase()}/v1/kdna/signals/summary${assetId ? `?asset_id=${encodeURIComponent(assetId)}` : ""}`,
  );
  return res.json();
}

// --------------------------------------------------------------------------- //
// KDNA MCP bridge API (Phase 8)
// --------------------------------------------------------------------------- //

export interface KdnaMcpReadinessCheck {
  ok: boolean;
  detail: string;
}

export interface KdnaMcpReadiness {
  installable: boolean;
  checks: Record<string, KdnaMcpReadinessCheck>;
  server_bin?: string | null;
  registry_version?: string | null;
  cli_version?: string | null;
  use_npx?: boolean;
}

export async function kdnaMcpReadiness(): Promise<KdnaMcpReadiness> {
  const res = await fetch(`${httpBase()}/v1/kdna/mcp/readiness`, {
    method: "GET",
  });
  return res.json();
}

export interface KdnaMcpHostDirResult {
  host_dir: string;
  consent_file: string;
  consent_exists: boolean;
  note: string;
}

export async function kdnaMcpHostDir(
  base?: string,
): Promise<KdnaMcpHostDirResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/mcp/host-dir`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ base }),
  });
  return res.json();
}

export interface KdnaMcpInstallParams {
  workspace_root?: string;
  host_dir?: string;
  consent_file?: string;
  server_bin?: string;
  use_npx?: boolean;
  host_id?: string;
  server_name?: string;
  requires_approval?: boolean;
}

export interface KdnaMcpInstallResult {
  ok: boolean;
  error?: string;
  config?: unknown;
  server_name?: string;
  readiness?: KdnaMcpReadiness;
  expected_consent_file?: string;
}

export async function kdnaMcpInstall(
  params: KdnaMcpInstallParams,
): Promise<KdnaMcpInstallResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/mcp/install`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
  return res.json();
}

export interface KdnaMcpStatus {
  configured: boolean;
  server_name: string;
  connection?: {
    name: string;
    enabled: boolean;
    transport: string;
    requires_approval: boolean;
    auth?: string | null;
    status: string;
    last_error?: string | null;
    tool_count?: number | null;
    config?: unknown;
  } | null;
}

export async function kdnaMcpStatus(): Promise<KdnaMcpStatus> {
  const res = await fetch(`${httpBase()}/v1/kdna/mcp/status`, {
    method: "GET",
  });
  return res.json();
}

export interface KdnaMcpVerifyResult {
  ok: boolean;
  connected: boolean;
  error?: string;
  boundary?: {
    ok: boolean;
    detail: string;
    expected: string[];
    actual: string[];
  };
  tools?: Array<{ name: string; description: string }>;
}

export async function kdnaMcpVerify(
  serverName?: string,
): Promise<KdnaMcpVerifyResult> {
  const res = await fetch(`${httpBase()}/v1/kdna/mcp/verify`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ server_name: serverName }),
  });
  return res.json();
}

// ── B1c: first-run "run locally" (Ollama detection → pull → activate → demo) ──
// The recommendation list, pinned digests and the param profile all come from
// the backend (B1 J-Bench measurement) — the GUI renders them, never hardcodes.

export interface LocalModelRec {
  name: string;
  role: "default" | "low-bandwidth";
  label_zh: string;
  label_en: string;
  size_gb: number;
  manifest_digest: string;
  verdict: string;
  installed: boolean;
  digest?: string | null;
  digest_match?: boolean;
}

export interface LocalSetupStatus {
  ok: boolean;
  binary: boolean;
  binary_version?: string | null;
  server_alive: boolean;
  server_version?: string | null;
  base_url: string;
  models: Array<{ name: string; recommended: boolean; digest?: string | null; digest_match?: boolean }>;
  install: { url: string; note: string; check_cmd: string };
  recommended: LocalModelRec[];
  param_profile: { think: boolean; temperature: number; num_predict: number };
  param_profile_source: string;
  activation: { active?: string | null; active_record?: { asset_id?: string } | null };
  default_model?: string;
  // 17q — the machine itself and the verdict drawn from it. Every number here carries the
  // command it was read with (`hardware.readings`), so the screen can be checked against
  // `sysctl -n hw.memsize` / `df -k` instead of being believed.
  hardware?: LocalHardware;
  tiers?: LocalTier[];
  recommendation?: LocalRecommendation;
  floors?: { min_memory_gb: number; comfort_memory_gb: number; disk_headroom_gb: number };
}

export interface LocalReading {
  value: unknown;
  command: string;
  note?: string;
}

export interface LocalHardware {
  os?: string;
  arch?: string;
  mem_total_gb?: number | null;
  mem_available_gb?: number | null;
  gpu?: { kind?: string; name?: string | null; vram_total_bytes?: number | null };
  disk_free_gb?: number | null;
  disk_path?: string;
  readings?: Record<string, LocalReading>;
}

export interface LocalTier {
  model: string;
  quant: string;
  size_gb: number;
  min_memory_gb: number;
  measured: boolean;
  recommendable: boolean;
  role: string;
  evidence: string[];
}

export interface LocalRecommendation {
  fits: boolean;
  code: string;
  model?: string | null;
  quant?: string | null;
  expected_gb?: number | null;
  disk_needed_gb?: number | null;
  ram_gb?: number | null;
  free_gb?: number | null;
  reason?: string | null;
  detail?: string | null;
  need_gb?: number | null;
  need_ram_gb?: number | null;
  next_step?: string | null;
  honest_path?: string | null;
  considered?: Array<{ model: string; fits: boolean; code: string; detail: string }>;
}

export interface LocalProvenance {
  ok: boolean;
  model?: string;
  source_url?: string;
  registry_url?: string;
  license?: string | null;
  quant?: string | null;
  verified?: boolean;
  digest_match?: boolean | null;
  total_download_bytes?: number;
  license_layers?: Array<{ digest: string; size: number; url: string; name: string | null }>;
  note?: string | null;
  error?: string;
}

export interface LocalDeleteResult {
  ok: boolean;
  code?: string;
  model?: string;
  reclaimed_bytes?: number;
  store_bytes_before?: number | null;
  store_bytes_after?: number | null;
  free_disk_delta_bytes?: number;
  note?: string;
  error?: string;
}

export interface LocalSmokeResult {
  ok: boolean;
  model?: string;
  prompt?: string;
  reply?: string;
  latency_ms?: number;
  completion_tokens?: number | null;
  tokens_per_s?: number | null;
  usage_reported?: boolean;
  error?: string;
}

export async function localSetupStatus(): Promise<LocalSetupStatus> {
  const res = await fetch(`${httpBase()}/v1/local-setup/status`);
  return res.json();
}

export async function localSetupProvenance(model: string): Promise<LocalProvenance> {
  const res = await fetch(
    `${httpBase()}/v1/local-setup/provenance?model=${encodeURIComponent(model)}`,
  );
  return res.json();
}

export async function localSetupDelete(model: string): Promise<LocalDeleteResult> {
  const res = await fetch(`${httpBase()}/v1/local-setup/delete`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model }),
  });
  return res.json();
}

export async function localSetupSmoke(model?: string): Promise<LocalSmokeResult> {
  const res = await fetch(`${httpBase()}/v1/local-setup/smoke`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(model ? { model } : {}),
  });
  return res.json();
}

export interface LocalPullResult {
  ok: boolean;
  started?: boolean;
  error?: string;
  status?: LocalPullStatus;
}

export interface LocalPullStatus {
  state: "idle" | "pulling" | "verifying" | "done" | "error";
  model?: string;
  status?: string;
  completed?: number;
  total?: number;
  digest?: string | null;
  digest_match?: boolean;
  error?: string;
}

export async function localSetupPull(model: string): Promise<LocalPullResult> {
  const res = await fetch(`${httpBase()}/v1/local-setup/pull`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model }),
  });
  return res.json();
}

export async function localSetupPullProgress(model: string): Promise<LocalPullStatus & { ok: boolean }> {
  const res = await fetch(
    `${httpBase()}/v1/local-setup/pull/progress?model=${encodeURIComponent(model)}`,
  );
  return res.json();
}

export interface LocalFinishResult {
  ok: boolean;
  model?: string;
  asset?: string;
  activation?: { asset_id?: string; version?: string; state?: string };
  error?: string;
}

export async function localSetupFinish(model: string): Promise<LocalFinishResult> {
  const res = await fetch(`${httpBase()}/v1/local-setup/finish`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model, confirmed: true }),
  });
  return res.json();
}

export interface LocalDemoResult {
  ok: boolean;
  model?: string;
  prompt?: string;
  reply?: string;
  injection?: { rendering: string; chars: number };
  error?: string;
}

export async function localSetupDemo(model?: string): Promise<LocalDemoResult> {
  const res = await fetch(`${httpBase()}/v1/local-setup/demo`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(model ? { model } : {}),
  });
  return res.json();
}

// ── B3 packs + B2 library browsing (read-only) ──────────────────────────────
// The packs browser shows the OFFICIAL judgment packs and the installed library
// assets. Read-only: install/activate live in the KDNA panel, never here.

export interface PackSummary {
  name: string;
  vertical: string;
  version: string;
  asset_id: string;
  description: string;
}

export interface PackAxiom {
  one_sentence: string;
  full_statement?: string;
}

export interface PackPattern {
  name?: string;
  text?: string;
  note?: string;
}

export interface PackMeasurementModel {
  name: string;
  digest: string;
  with_kdna: string;
  without_kdna: string;
}

export interface PackMeasurement {
  baseline: string;
  method: string;
  temperature: number;
  measured_at: string;
  suite_sha256: string;
  evidence: string;
  note: string;
  models: PackMeasurementModel[];
}

export interface PackDetail {
  ok: boolean;
  name: string;
  vertical: string;
  version: string;
  asset_id: string;
  description: string;
  scenario_sha256: string;
  asset: {
    title: string;
    highest_question?: string;
    axioms: PackAxiom[];
    boundaries?: string[];
    value_order?: string[];
    patterns?: PackPattern[];
    summary?: string;
    language?: string;
    keywords?: string[];
  };
  measurement?: PackMeasurement;
  error?: string;
}

export async function packsList(): Promise<{ ok: boolean; packs: PackSummary[] }> {
  const res = await fetch(`${httpBase()}/v1/packs`);
  if (!res.ok) throw new Error(i18n.t("api.judgmentAssetsUnreadable"));
  return res.json();
}

export async function packGet(name: string): Promise<PackDetail> {
  const res = await fetch(`${httpBase()}/v1/packs/${encodeURIComponent(name)}`);
  if (!res.ok) throw new Error(i18n.t("api.judgmentAssetsUnreadable"));
  return res.json();
}

export interface LibraryAssetEntry {
  asset_id: string;
  version: string;
  title: string;
  summary: string;
  domain: string;
  language: string;
  keywords: string[];
  state: string;
  source: string;
  lifecycle?: string;
  soul?: boolean;
  official?: boolean;
  builtin?: boolean;
  asset_uid?: string;
  digest_c?: string;
  added_at?: string;
  usage?: { last_used: string | null; use_count: number };
  // F1 native identity (additive; legacy entries may omit these).
  file?: string;
  sha256?: string;
  asset_sha256?: string;
  tuple?: Record<string, string> | null;
  snapshot_id?: string | null;
  read_status?: string;
  read_channel?: string | null;
  read_budget?: Record<string, unknown> | null;
  read_diagnostics?: unknown[];
  // F4 protected judgment projection (additive; public entries omit it).
  protected?: boolean;
  requires_decryption?: boolean;
  visibility?: "visible" | "hidden";
  /** Optional plaintext index label for protected personal assets. */
  label?: string;
  protection?: {
    kind?: string;
    slots?: { index: number; slot: string; kdf_profile: string }[];
    has_recovery?: boolean;
    recovery_slot_index?: number;
    /** The backend returns a key reference; the UI never renders its fields. */
    key_ref?: Record<string, unknown> | null;
    inspect?: {
      A?: string;
      C?: string;
      E?: string;
      at?: string;
      source?: string;
      slots?: { index: number; slot: string; kdf_profile: string }[];
    };
    last_read?: {
      A?: string;
      C?: string;
      E?: string;
      at?: string;
      source?: string;
      slot_index?: number;
      snapshot_id?: string | null;
      receipt_id?: string | null;
      plaintext_digest?: string;
    };
  } | null;
}

export interface LibraryStatus {
  ok: boolean;
  root: string;
  index_health: "ok" | "missing" | "corrupt";
  schema_version: number;
  asset_count: number | null;
  assets_dir: string;
}

export async function libraryStatus(): Promise<LibraryStatus> {
  const res = await fetch(`${httpBase()}/v1/library/status`);
  if (!res.ok) throw new Error(i18n.t("api.judgmentAssetsUnreadable"));
  return res.json();
}

export async function libraryAssets(options?: {
  includeDisabled?: boolean;
  includeBuiltin?: boolean;
  lang?: string;
}): Promise<{ ok: boolean; assets: LibraryAssetEntry[] }> {
  const params = new URLSearchParams();
  params.set("include_disabled", options?.includeDisabled === false ? "false" : "true");
  if (options?.includeBuiltin) params.set("include_builtin", "true");
  if (options?.lang) params.set("lang", options.lang);
  const res = await fetch(`${httpBase()}/v1/library/assets?${params.toString()}`);
  if (!res.ok) throw new Error(i18n.t("api.judgmentAssetsUnreadable"));
  return res.json();
}

export type LibraryInstallFailure = "conflict" | "protected" | "missing" | "runtime" | "invalid" | "unavailable";
export type LibraryInstallResult = { ok: true; entry: LibraryAssetEntry } | { ok: false; reason: LibraryInstallFailure };

/** Import a public local file through the same native validator the reader uses. */
export async function libraryInstall(asset: string): Promise<LibraryInstallResult> {
  try {
    const res = await fetch(`${httpBase()}/v1/library/install`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ asset, validator: "native" }),
    });
    const result = await res.json() as {
      ok?: boolean; entry?: LibraryAssetEntry; error?: string; code?: string;
      probe?: { native?: { inspection?: { error?: string }; catalog?: { error?: string } } };
    } | null;
    if (res.ok && result?.ok === true) {
      const entry = result.entry;
      if (typeof entry?.asset_id !== "string" || !entry.asset_id.trim()
        || typeof entry.version !== "string" || !entry.version.trim()
        || !/^sha256:[a-f0-9]{64}$/i.test(entry.asset_sha256 || entry.sha256 || "")) {
        return { ok: false, reason: "unavailable" };
      }
      return entry.protected || entry.requires_decryption
        ? { ok: false, reason: "protected" } : { ok: true, entry };
    }
    if (result?.code === "KDNA_PROTECTION_IMPORT_UNSUPPORTED") return { ok: false, reason: "protected" };
    const error = typeof result?.error === "string" ? result.error : "";
    // The current install endpoint supplies a stable message prefix for these refusals.
    if (error.startsWith("version collision:")) return { ok: false, reason: "conflict" };
    if (error.startsWith("asset not found:")) return { ok: false, reason: "missing" };
    const native = result?.probe?.native;
    if ([native?.inspection?.error, native?.catalog?.error].some(code =>
      code === "KDNA_CLI_UNAVAILABLE" || code === "KDNA_CLI_VERSION_MISMATCH" || code === "KDNA_CLI_TIMEOUT")) {
      return { ok: false, reason: "runtime" };
    }
    if (result?.probe || result?.code === "KDNA_LIBRARY_VERSION_INVALID") return { ok: false, reason: "invalid" };
    return { ok: false, reason: "unavailable" };
  } catch {
    return { ok: false, reason: "unavailable" };
  }
}

/** Owner-only personal section: hidden protected assets are intentionally included. */
export async function libraryPersonalAssets(): Promise<{ ok: boolean; assets: LibraryAssetEntry[] }> {
  const res = await fetch(
    `${httpBase()}/v1/library/assets?include_disabled=true&include_hidden=true`,
  );
  if (!res.ok) throw new Error(i18n.t("api.judgmentAssetsUnreadable"));
  return res.json();
}

export interface LibraryEncyclopediaVariant {
  slug?: string;
  lang: "zh-CN" | "en" | string;
  title?: string;
  version?: string;
  judgmentCount?: number;
  filename?: string;
  sha256?: string;
  size_bytes?: number;
  available?: boolean;
}

export interface LibraryEncyclopediaResponse {
  ok: boolean;
  version?: string;
  judgmentCount?: number;
  selected?: LibraryEncyclopediaVariant;
  editions?: Record<string, LibraryEncyclopediaVariant>;
  variants?: LibraryEncyclopediaVariant[];
  samples?: LibraryEncyclopediaVariant[];
  error?: string;
}

export async function libraryEncyclopedia(): Promise<LibraryEncyclopediaResponse> {
  const res = await fetch(`${httpBase()}/v1/library/encyclopedia`);
  if (!res.ok) return { ok: false, error: `HTTP ${res.status}` };
  return res.json();
}

export async function libraryEncyclopediaRawBytes(
  lang: "zh-CN" | "en",
): Promise<{ ok: true; bytes: Uint8Array; fileName: string; sha256?: string } | { ok: false; error: string }> {
  try {
    const res = await fetch(`${httpBase()}/v1/library/encyclopedia/raw-bytes?lang=${encodeURIComponent(lang)}`);
    if (!res.ok) return { ok: false, error: `HTTP ${res.status}` };
    const buf = await res.arrayBuffer();
    const sha256 = res.headers.get("X-KDNA-SHA256") || undefined;
    const fileName = lang === "en" ? "kdna-whitepaper-2.1.0.en.kdna" : "kdna-whitepaper-2.1.0.zh-CN.kdna";
    return { ok: true, bytes: new Uint8Array(buf), fileName, sha256 };
  } catch (exc) {
    return { ok: false, error: exc instanceof Error ? exc.message : String(exc) };
  }
}

export interface LibraryCatalogItem {
  slug?: string;
  asset_id: string;
  version: string;
  title: string;
  title_zh?: string;
  title_en?: string;
  summary?: string;
  summary_zh?: string;
  summary_en?: string;
  domain?: string;
  language?: string;
  license?: string;
  sha256?: string;
  size_bytes?: number;
  builtin?: boolean;
  built_in?: boolean;
  installed?: boolean;
  downloaded?: boolean;
  official?: boolean;
}

export interface LibraryCatalogResponse {
  ok: boolean;
  schema?: string;
  source?: string;
  refreshed?: boolean;
  updated_at?: string | null;
  items?: LibraryCatalogItem[];
  assets?: LibraryCatalogItem[];
  error?: string;
}

export async function libraryCatalog(options?: { refresh?: boolean }): Promise<LibraryCatalogResponse> {
  const qs = options?.refresh ? "?refresh=1" : "";
  const res = await fetch(`${httpBase()}/v1/library/catalog${qs}`);
  if (!res.ok) return { ok: false, error: `HTTP ${res.status}` };
  return res.json();
}

export interface LibraryCatalogDownloadResult {
  ok: boolean;
  entry?: LibraryAssetEntry;
  already_installed?: boolean;
  code?: string;
  error?: string;
}

export async function libraryCatalogDownload(params: {
  asset_id: string;
  version?: string;
  slug?: string;
  lang?: string;
}): Promise<LibraryCatalogDownloadResult> {
  const res = await fetch(`${httpBase()}/v1/library/catalog/download`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    return {
      ok: false,
      code: body?.code,
      error: body?.error || `HTTP ${res.status}`,
    };
  }
  return body || { ok: true };
}

export interface LibraryUninstallResult {
  ok: boolean;
  removed?: boolean;
  code?: string;
  error?: string;
}

export async function libraryUninstall(
  assetId: string,
  version: string,
  options?: { confirmProtected?: boolean },
): Promise<LibraryUninstallResult> {
  const qs = options?.confirmProtected ? "?confirm_protected=true" : "";
  const res = await fetch(
    `${httpBase()}/v1/library/assets/${encodeURIComponent(assetId)}/${encodeURIComponent(version)}${qs}`,
    { method: "DELETE" },
  );
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    return {
      ok: false,
      code: body?.code,
      error: body?.error || `HTTP ${res.status}`,
    };
  }
  return body || { ok: true, removed: true };
}

export async function libraryAssetRawBytes(
  assetId: string,
  version: string,
): Promise<{ ok: true; bytes: Uint8Array; sha256?: string } | { ok: false; error: string }> {
  try {
    const res = await fetch(
      `${httpBase()}/v1/library/assets/${encodeURIComponent(assetId)}/${encodeURIComponent(version)}/raw-bytes`,
    );
    if (!res.ok) return { ok: false, error: `HTTP ${res.status}` };
    const buf = await res.arrayBuffer();
    const sha256 = res.headers.get("X-KDNA-SHA256") || undefined;
    return { ok: true, bytes: new Uint8Array(buf), sha256 };
  } catch (exc) {
    return { ok: false, error: exc instanceof Error ? exc.message : String(exc) };
  }
}

export interface LibraryAuthorCreateResult {
  ok: boolean;
  code?: string;
  error?: string;
  stage?: string;
  field?: string | null;
  detail?: Record<string, unknown>;
  asset_id?: string;
  version?: string;
  entry?: LibraryAssetEntry;
  library_root?: string;
  file?: string;
  already_present?: boolean;
  created?: {
    status?: string;
    bytes?: number;
    sha256?: string;
    evidence?: Record<string, unknown>;
    retained?: boolean;
  };
  mapping?: {
    draft_id?: string;
    asset_id?: string;
    asset_uid?: string;
    version?: string;
    asset_type?: string;
    asset_capability?: string;
    judgment_ids?: string[];
    notes?: string[];
  };
  installed_partial?: boolean;
  rollback?: Record<string, unknown>;
}

/** The UI-level result of one real save (mapped from the author-create body). */
export interface RealSaveResult {
  ok: boolean;
  code?: string;
  error?: string;
  entry?: LibraryAssetEntry;
  asset_id?: string;
  base_version?: string;
  version?: string;
  file?: string;
  sha256?: string;
  library_root?: string;
  mappingNotes?: string[];
  installed_partial?: boolean;
  rollback?: Record<string, unknown>;
  detail?: Record<string, unknown>;
}

export interface LibraryAuthorReviseResult {
  ok: boolean;
  code?: string;
  error?: string;
  stage?: string;
  field?: string | null;
  detail?: Record<string, unknown>;
  asset_id?: string;
  base_version?: string;
  version?: string;
  entry?: LibraryAssetEntry;
  library_root?: string;
  file?: string;
  original?: { file?: string; sha256?: string; bytes?: number };
  created?: {
    status?: string;
    bytes?: number;
    sha256?: string;
    retained?: boolean;
    work_file?: string;
  };
  source_open?: Record<string, unknown>;
  source_pack?: Record<string, unknown>;
  mapping?: {
    draft_id?: string;
    asset_id?: string;
    base_version?: string;
    version?: string;
    changed_judgment_ids?: string[];
    added_judgment_ids?: string[];
    preserved_judgment_ids?: string[];
    asset_capability?: string;
    notes?: string[];
  };
  installed_partial?: boolean;
  rollback?: Record<string, unknown>;
}

export async function libraryAuthorRevise(params: {
  draft: StudioDocument;
  asset_id: string;
  base_version: string;
  language: string;
  choice?: string;
  note?: string;
}): Promise<LibraryAuthorReviseResult> {
  const res = await fetch(`${httpBase()}/v1/library/author-revise`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
  if (!res.ok) throw new Error(i18n.t("api.judgmentAssetsUnreadable"));
  return res.json();
}

export async function libraryAuthorCreate(params: {
  draft: StudioDocument & { material_source?: { title: string; content: string } };
  language: string;
  asset_id?: string;
  author_name?: string;
  choice?: string;
}): Promise<LibraryAuthorCreateResult> {
  const res = await fetch(`${httpBase()}/v1/library/author-create`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
  if (!res.ok) throw new Error(i18n.t("api.judgmentAssetsUnreadable"));
  return res.json();
}

export interface LibraryReadSelection {
  asset_id: string;
  asset_version: string;
  judgment_ids: string[];
}

export interface LibraryNativeRead {
  ok: boolean;
  error?: string;
  message?: string;
  channel?: string | null;
  kind?: string;
  status?: string | null;
  tuple?: Record<string, string> | null;
  asset?: Record<string, string> | null;
  snapshot_id?: string | null;
  budget?: Record<string, unknown> | null;
  diagnostics?: unknown[];
  selection?: Record<string, unknown> | null;
  catalog?: Array<{ judgment_id: string; focus?: string; node_ref?: string }> | null;
  expansion_handles?: unknown[] | null;
  envelope?: Record<string, unknown> | null;
  control?: Record<string, unknown> | null;
  admission_rejection?: Record<string, unknown> | null;
  transport_failure?: Record<string, unknown> | null;
  diagnostic?: Record<string, unknown> | null;
  body_bytes?: number | null;
  control_code?: string;
  semantic_cause?: string;
  asset_sha256?: string;
  entry?: Record<string, unknown>;
}

export async function libraryNativeRead(params: {
  asset_id: string;
  version?: string;
  mode?: "catalog" | "exact_selection";
  selection?: LibraryReadSelection;
  budget?: number;
  catalog_asset_sha256?: string;
}): Promise<LibraryNativeRead> {
  const res = await fetch(`${httpBase()}/v1/library/native-read`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
  if (!res.ok) throw new Error(i18n.t("api.judgmentAssetsUnreadable"));
  return res.json();
}

// ---- F4 protected personal judgments -------------------------------------
// These routes return structured validation errors with HTTP 400. They must
// retain the body (unlike the public library wrappers above) so the UI can map
// stable codes without showing the raw English error.

export interface ProtectedSlot {
  index: number;
  slot: string;
  kdf_profile: string;
}

export interface ProtectedInspectResult {
  ok: boolean;
  protected?: boolean;
  manifest?: { asset_id?: string; version?: string; asset_uid?: string };
  digests?: Record<string, unknown>;
  slots?: ProtectedSlot[];
  has_recovery?: boolean;
  code?: string;
  error?: string;
  stage?: string;
  field?: string | null;
  input_error?: boolean;
}

export interface ProtectedCreateResult {
  ok: boolean;
  code?: string;
  error?: string;
  stage?: string;
  field?: string | null;
  input_error?: boolean;
  protected?: boolean;
  target?: string;
  asset_id?: string;
  version?: string;
  entry?: LibraryAssetEntry;
  slots?: ProtectedSlot[];
  recovery_code?: string;
  last_read?: Record<string, unknown>;
  rollback_incomplete?: boolean;
  [key: string]: unknown;
}

export interface ProtectedReadResult extends LibraryNativeRead {
  protected?: boolean;
  code?: string;
  stage?: string;
  input_error?: boolean;
  field?: string | null;
  digests?: Record<string, unknown>;
  slot_index?: number;
  last_read?: {
    A?: string;
    C?: string;
    E?: string;
    at?: string;
    source?: string;
    slot_index?: number;
    snapshot_id?: string | null;
    receipt_id?: string | null;
    plaintext_digest?: string;
  };
  read_recorded?: boolean;
}

export interface ProtectedReviseResult {
  ok: boolean;
  code?: string;
  error?: string;
  stage?: string;
  field?: string | null;
  input_error?: boolean;
  protected?: boolean;
  target?: string;
  asset_id?: string;
  base_version?: string;
  version?: string;
  entry?: LibraryAssetEntry;
  slots?: ProtectedSlot[];
  recovery_slot?: boolean;
  original?: Record<string, unknown>;
  created?: Record<string, unknown>;
  rollback_incomplete?: boolean;
  [key: string]: unknown;
}

export interface ProtectedRekeyResult {
  ok: boolean;
  code?: string;
  error?: string;
  stage?: string;
  field?: string | null;
  input_error?: boolean;
  protected?: boolean;
  target?: string;
  asset_id?: string;
  base_version?: string;
  version?: string;
  entry?: LibraryAssetEntry;
  slots?: ProtectedSlot[];
  recovery_code?: string;
  bound?: boolean;
  original?: Record<string, unknown>;
  last_read?: Record<string, unknown>;
  rollback_incomplete?: boolean;
  [key: string]: unknown;
}

async function libraryProtectedPost<T>(
  path: string,
  body: Record<string, unknown>,
): Promise<T> {
  const res = await fetch(`${httpBase()}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  let data: unknown;
  try {
    data = await res.json();
  } catch {
    throw new Error(i18n.t("api.judgmentAssetsUnreadable"));
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    throw new Error(i18n.t("api.judgmentAssetsUnreadable"));
  }
  return data as T;
}

export async function libraryProtectedCreate(params: {
  draft: StudioDocument;
  language: string;
  asset_id?: string;
  choice?: string;
  recovery?: boolean;
  visibility?: "hidden" | "visible";
  label?: string;
}): Promise<ProtectedCreateResult> {
  return libraryProtectedPost<ProtectedCreateResult>("/v1/library/protected-create", params);
}

export async function libraryProtectedRead(params: {
  asset_id: string;
  version?: string;
  mode?: "catalog" | "whole_asset" | "exact_selection" | "expand";
  selection?: LibraryReadSelection;
  handle?: Record<string, unknown>;
  budget?: number;
  recovery_code?: string;
  password?: string;
  slot_index?: number;
}): Promise<ProtectedReadResult> {
  return libraryProtectedPost<ProtectedReadResult>("/v1/library/protected-read", params);
}

export async function libraryProtectedInspect(path: string): Promise<ProtectedInspectResult> {
  return libraryProtectedPost<ProtectedInspectResult>("/v1/library/protected-inspect", { path });
}

/** Ask the LOCAL sidecar for the OS file picker (browser GUIs get no absolute
 *  path from a web dialog). Null on cancel or unavailable. */
export async function pickKdnaFileViaServer(): Promise<string | null> {
  try {
    const res = await fetch(`${httpBase()}/v1/library/pick-file`, { method: "POST" });
    const d = await res.json();
    return d?.ok && typeof d.path === "string" && d.path ? d.path : null;
  } catch {
    return null;
  }
}

export async function libraryProtectedImport(params: {
  path: string;
  recovery_code?: string;
  password?: string;
  slot_index?: number;
  visibility?: "hidden" | "visible";
  label?: string;
  kdf_profile?: string;
  rewrap_to_vault?: boolean;
}): Promise<ProtectedCreateResult> {
  return libraryProtectedPost<ProtectedCreateResult>("/v1/library/protected-import", params);
}

export async function libraryProtectedAddRecovery(params: {
  asset_id: string;
  base_version: string;
}): Promise<ProtectedRekeyResult> {
  return libraryProtectedPost<ProtectedRekeyResult>(
    "/v1/library/protected-add-recovery", params);
}

export async function libraryProtectedBindDevice(params: {
  asset_id: string;
  base_version: string;
  recovery_code: string;
  slot_index?: number;
}): Promise<ProtectedRekeyResult> {
  return libraryProtectedPost<ProtectedRekeyResult>(
    "/v1/library/protected-bind-device", params);
}

export async function libraryProtectedReplaceRecovery(params: {
  asset_id: string;
  base_version: string;
}): Promise<ProtectedRekeyResult> {
  return libraryProtectedPost<ProtectedRekeyResult>(
    "/v1/library/protected-replace-recovery",
    params,
  );
}

export async function libraryProtectedRevise(params: {
  draft: StudioDocument;
  asset_id: string;
  base_version: string;
  language: string;
  choice?: string;
  note?: string;
  recovery_code?: string;
  slot_index?: number;
  use_device_key?: boolean;
}): Promise<ProtectedReviseResult> {
  return libraryProtectedPost<ProtectedReviseResult>("/v1/library/protected-revise", params);
}

export interface LibraryVisibilityResult {
  ok: boolean;
  code?: string;
  error?: string;
  entry?: LibraryAssetEntry;
  [key: string]: unknown;
}

export async function libraryVisibility(params: {
  asset_id: string;
  visibility: "visible" | "hidden";
  version?: string;
}): Promise<LibraryVisibilityResult> {
  const res = await fetch(`${httpBase()}/v1/library/visibility`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
  let data: unknown;
  try {
    data = await res.json();
  } catch {
    throw new Error(i18n.t("api.judgmentAssetsUnreadable"));
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    throw new Error(i18n.t("api.judgmentAssetsUnreadable"));
  }
  return data as LibraryVisibilityResult;
}


export interface FacetData {
  ok: boolean;
  facet?: string;
  facet_data?: Record<string, LibraryAssetEntry[]> | LibraryAssetEntry[];
  facets?: {
    domain: Record<string, LibraryAssetEntry[]>;
    time: Record<string, LibraryAssetEntry[]>;
    frequency: LibraryAssetEntry[];
    source: Record<string, LibraryAssetEntry[]>;
    soul: LibraryAssetEntry[];
  };
}

export async function libraryFacets(facet?: string): Promise<FacetData> {
  const q = facet ? `?facet=${encodeURIComponent(facet)}` : "";
  const res = await fetch(`${httpBase()}/v1/library/facets${q}`);
  return res.json();
}

export async function libraryToClean(): Promise<{ ok: boolean; idle_days: number; to_clean: LibraryAssetEntry[] }> {
  const res = await fetch(`${httpBase()}/v1/library/to-clean`);
  return res.json();
}

// ---------------------------------------------------------------------------
// Account (D1 two-region) — the GUI's ONLY auth/entitlement door.
// Client for the REST envelope over auth_facade.AuthFacade (the GUI never
// branches on provider identity; region is an account attribute). Entitlements
// resolve OFFLINE from the local grant cache on the server side.
// Red line (masterplan v2 §A2.5): core features are never gated — the gate
// endpoint exists for EXTENSION features only.
//
// Backend liveness: the account routes may not be mounted yet (D1 is
// owner-gated). Every function returns `null` when the endpoint is absent or
// unreachable (404/network) — "service not live" is a first-class state the
// UI renders honestly, never a crash and never a fake signed-out.
// ---------------------------------------------------------------------------

export type AccountRegion = "domestic" | "overseas";

/** Offline entitlement snapshot (auth_facade.EntitlementSnapshot). */
export interface AccountEntitlement {
  tier: string; // "free" | "pro" | "team" (product-owned strings)
  features: Record<string, boolean>;
  sources: string[];
  expires_at: number | null; // null = lifetime (early-bird Founding grants)
  grace: boolean;
  updated_at: number;
}

/** Presence, not secrets — tokens never leave the SecretStore (facade rule). */
export interface AccountSessionView {
  region: AccountRegion;
  provider: string;
  user_id: string;
  email: string;
  access_expires_at: number;
}

export interface AccountStatus {
  ok: boolean;
  signed_in: boolean;
  region: AccountRegion | null;
  provider?: string;
  email: string;
  user_id: string;
  access_expires_at?: number;
  entitlement: AccountEntitlement;
  regions: Record<AccountRegion, boolean>;
}

/** Machine-readable failure codes from auth_facade.AuthError (the GUI maps
 *  codes to UX copy; it never parses prose). */
export type AccountErrorCode =
  | "not_configured"
  | "invalid_credentials"
  | "user_exists"
  | "invalid_token"
  | "token_expired"
  | "offline"
  | "rate_limited"
  | "region_mismatch"
  | "no_session"
  | "server"
  | (string & {});

export interface AccountFailure {
  ok: false;
  error: AccountErrorCode;
  message: string;
}

async function accountFetch(path: string, init?: RequestInit): Promise<Record<string, unknown> | null> {
  try {
    const res = await fetch(`${httpBase()}${path}`, init);
    if (!res.ok) return null; // route not mounted / transport failure → "not live"
    return (await res.json()) as Record<string, unknown>;
  } catch {
    return null;
  }
}

const ACCOUNT_POST = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export interface CompanionEdgeCapability {
  state: "disabled" | "developer_only" | "sign_in_required" | "ready" | "unavailable";
  show_sidebar_entry: boolean;
  show_assistant_phone_tab: boolean;
  edge_mode: "sealed" | "plain";
  protocol_doc?: string;
  notice?: string | null;
}

export interface ProductCapabilities {
  distribution: string;
  cloud_identity: { enabled: boolean };
  companion_edge: CompanionEdgeCapability;
}

export const DEFAULT_PRODUCT_CAPABILITIES: ProductCapabilities = {
  distribution: "oss",
  cloud_identity: { enabled: false },
  companion_edge: {
    state: "disabled",
    show_sidebar_entry: false,
    show_assistant_phone_tab: false,
    edge_mode: "sealed",
    notice: null,
  },
};

const VALID_COMPANION_STATES: ReadonlySet<CompanionEdgeCapability["state"]> = new Set([
  "disabled",
  "developer_only",
  "sign_in_required",
  "ready",
  "unavailable",
]);

export function normalizeProductCapabilities(raw: unknown): ProductCapabilities {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return DEFAULT_PRODUCT_CAPABILITIES;
  }
  const envelope = raw as Record<string, unknown>;
  const root =
    envelope.capabilities &&
    typeof envelope.capabilities === "object" &&
    !Array.isArray(envelope.capabilities)
      ? (envelope.capabilities as Record<string, unknown>)
      : envelope;
  const distribution =
    typeof root.distribution === "string" && root.distribution.trim()
      ? root.distribution.trim()
      : DEFAULT_PRODUCT_CAPABILITIES.distribution;
  const cloudRaw =
    root.cloud_identity && typeof root.cloud_identity === "object" && !Array.isArray(root.cloud_identity)
      ? (root.cloud_identity as Record<string, unknown>)
      : null;
  const cloudEnabled =
    typeof cloudRaw?.enabled === "boolean"
      ? cloudRaw.enabled
      : DEFAULT_PRODUCT_CAPABILITIES.cloud_identity.enabled;
  const edgeRaw =
    root.companion_edge && typeof root.companion_edge === "object" && !Array.isArray(root.companion_edge)
      ? (root.companion_edge as Record<string, unknown>)
      : null;
  const rawState = typeof edgeRaw?.state === "string" ? edgeRaw.state.trim() : "";
  const state: CompanionEdgeCapability["state"] = VALID_COMPANION_STATES.has(
    rawState as CompanionEdgeCapability["state"],
  )
    ? (rawState as CompanionEdgeCapability["state"])
    : DEFAULT_PRODUCT_CAPABILITIES.companion_edge.state;
  const edgeMode: "sealed" | "plain" = edgeRaw?.edge_mode === "plain" ? "plain" : "sealed";
  const showSidebarEntry = state !== "disabled" && (
    typeof edgeRaw?.show_sidebar_entry === "boolean"
      ? edgeRaw.show_sidebar_entry
      : state === "ready");
  const showAssistantPhoneTab = state !== "disabled" && (
    typeof edgeRaw?.show_assistant_phone_tab === "boolean"
      ? edgeRaw.show_assistant_phone_tab
      : state === "ready");
  const protocolDoc =
    typeof edgeRaw?.protocol_doc === "string" && edgeRaw.protocol_doc.trim()
      ? edgeRaw.protocol_doc.trim()
      : undefined;
  const notice =
    typeof edgeRaw?.notice === "string"
      ? edgeRaw.notice
      : edgeRaw?.notice === null
        ? null
        : null;

  return {
    distribution,
    cloud_identity: { enabled: cloudEnabled },
    companion_edge: {
      state,
      show_sidebar_entry: showSidebarEntry,
      show_assistant_phone_tab: showAssistantPhoneTab,
      edge_mode: edgeMode,
      ...(protocolDoc ? { protocol_doc: protocolDoc } : {}),
      notice,
    },
  };
}

/** Distribution & feature capability probe (GET /v1/capabilities) — zero polling, safe OSS fallback on 404/error. */
export async function getCapabilities(): Promise<ProductCapabilities> {
  try {
    const res = await fetch(`${httpBase()}/v1/capabilities`, { cache: "no-store" });
    if (!res.ok) return DEFAULT_PRODUCT_CAPABILITIES;
    const body = await res.json();
    if (!body || typeof body !== "object") return DEFAULT_PRODUCT_CAPABILITIES;
    const rec = body as Record<string, unknown>;
    if (!rec.companion_edge && !rec.cloud_identity && !rec.distribution && !rec.capabilities) {
      return DEFAULT_PRODUCT_CAPABILITIES;
    }
    return normalizeProductCapabilities(rec);
  } catch {
    return DEFAULT_PRODUCT_CAPABILITIES;
  }
}

// -- login wall / optional AIKDNA ID --------------------------------------------

export interface WallAttempt { attempt_id: string; region: AccountRegion; lang: "zh" | "en"; authorize_url: string; expires_at: number }
export interface WallStatus {
  identity_state?: "UNVERIFIED" | "VERIFIED_ONLINE" | "GRACE" | "EXPIRED" | "RESCUE" | "ACTIVATED_LOCAL";
  region?: AccountRegion;
  attempt?: WallAttempt | null;
  enabled: boolean; // backward-compat alias for wall_required
  auth_mode?: "optional" | "required" | "disabled";
  wall_required?: boolean;
  auth_available?: boolean;
  cloud_signin_enabled?: boolean;
  local_mode?: boolean;
  signed_in: boolean;
  user_id: string;
  email: string;
  email_masked?: string;
  tier?: string;
  access_expires_at: number;
  access_expired: boolean;
  offline: boolean;
  offline_permanent?: boolean;
  account_base?: string;
  account_urls?: { domestic?: string; overseas?: string };
  capabilities?: ProductCapabilities;
  // The OS token vault (Keychain / Credential Manager) could not be read within
  // its deadline (stuck or missing backend, headless context). `signed_in` is
  // false because the read did not happen — never because the user signed out.
  vault_unavailable?: boolean;
  vault_error?: string;
}

function hydrateWallStatus(raw: Record<string, unknown> | null): WallStatus | null {
  if (!raw) return null;
  const status = raw as unknown as WallStatus;
  if (raw.capabilities && typeof raw.capabilities === "object") {
    return {
      ...status,
      capabilities: normalizeProductCapabilities(raw.capabilities),
    };
  }
  return status;
}

/** Offline-safe session status (GET /v1/wall/status) — never the network. */
export async function wallStatus(): Promise<WallStatus | null> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8000);
  try {
    const raw = await accountFetch("/v1/wall/status", { signal: controller.signal, cache: "no-store" });
    return hydrateWallStatus(raw);
  } finally {
    clearTimeout(timeout);
  }
}

/** Auth & capability status (GET /v1/auth/status, falling back to /v1/wall/status on older servers). */
export async function getAuthStatus(): Promise<WallStatus | null> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8000);
  try {
    const raw = await accountFetch("/v1/auth/status", { signal: controller.signal, cache: "no-store" });
    if (raw) return hydrateWallStatus(raw);
  } finally {
    clearTimeout(timeout);
  }
  return wallStatus();
}

/** Start sign-in: returns the gateway authorize URL the sidecar opens (POST
 *  /v1/wall/login). */
export async function wallLogin(
  region: AccountRegion = "overseas", lang: "zh" | "en" = "zh", screen?: "login" | "signup",
): Promise<{ ok: boolean; authorize_url?: string; attempt_id?: string; browser_opened?: boolean; error?: string } | null> {
  return accountFetch("/v1/wall/login", ACCOUNT_POST({ region, lang, screen })) as any;
}

export async function wallOpenBrowser(destination: "authorize" | "profile" | "terms" | "privacy" | "reset", region: AccountRegion, lang: "zh" | "en", attempt_id = ""): Promise<{ok: boolean; browser_opened?: boolean} | null> {
  return accountFetch("/v1/wall/open", ACCOUNT_POST({destination, region, lang, attempt_id})) as any;
}
export async function wallCancel(attempt_id = ""): Promise<{ok: boolean} | null> {
  return accountFetch("/v1/wall/cancel", ACCOUNT_POST({attempt_id})) as any;
}
export async function wallRescue(): Promise<WallStatus | null> {
  return accountFetch("/v1/wall/rescue", ACCOUNT_POST({})) as any;
}
export interface RescueAsset { asset_id: string; title?: string; version?: string; size_bytes?: number }
export async function wallRescueAssets(): Promise<{ok: boolean; assets: RescueAsset[]} | null> {
  return accountFetch("/v1/wall/rescue/assets") as any;
}
export async function wallRescueDelete(asset_id: string, version?: string): Promise<{ok: boolean; code?: string} | null> {
  return accountFetch("/v1/wall/rescue/delete", ACCOUNT_POST({asset_id, version})) as any;
}
export async function wallRescueExport(asset: RescueAsset): Promise<string> {
  const query = new URLSearchParams({ asset_id: asset.asset_id });
  if (typeof asset.version === "string") query.set("version", asset.version);
  const response = await fetch(`${httpBase()}/v1/wall/rescue/export?${query}`);
  if (!response.ok) throw new Error("asset_unavailable");
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  const title = asset.title || asset.asset_id;
  link.download = asset.version ? `${title}-${asset.version}.kdna` : `${title}.kdna`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return link.download;
}

/** Ask the sidecar to revalidate on reconnection or explicitly recover a session. */
export async function wallRefresh(reason?: "reconnect"): Promise<{ ok: boolean; signed_in?: boolean; refreshed?: boolean; offline?: boolean } | null> {
  return accountFetch("/v1/wall/refresh", ACCOUNT_POST({ reason })) as any;
}

/** Sign out: revoke at the gateway + clear local (POST /v1/wall/logout). */
export async function wallLogout(): Promise<{ ok: boolean; was_signed_in?: boolean; vault_unavailable?: boolean } | null> {
  return accountFetch("/v1/wall/logout", ACCOUNT_POST({})) as any;
}

// -- Browser Run (BYO Kitesurf fallback for web_fetch, §7c-15) ----------------

export interface BrowserRunStatus {
  enabled: boolean;
  has_key: boolean;
  has_account: boolean;
}

/** Settings status for the BYO Cloudflare Browser Run fallback. Never returns the token. */
export async function getBrowserRun(): Promise<BrowserRunStatus> {
  const res = await fetch(`${httpBase()}/v1/browser-run`);
  if (!res.ok) throw new Error(i18n.t("api.httpStatus", { status: res.status }));
  return res.json();
}

/** Save the user's own Cloudflare Browser Run token + account (BYO). Passing an
 *  empty api_key disables the fallback (rollback to B7-only). */
export async function setBrowserRun(
  body: {
    api_key?: string;
    account_id?: string;
    enabled?: boolean;
  },
): Promise<{ ok: boolean; enabled?: boolean; has_key?: boolean; error?: string }> {
  const res = await fetch(`${httpBase()}/v1/browser-run`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return res.json();
}

/** Rollback to B7-only: remove the BYO profile entirely. */
export async function clearBrowserRun(): Promise<{ ok: boolean; enabled?: boolean; has_key?: boolean }> {
  const res = await fetch(`${httpBase()}/v1/browser-run`, { method: "DELETE" });
  return res.json();
}

// Track G · G3 (2026-09-26): Settings asks the same question the CLI does — "what isolation
// would a session get right now?" — from the live probe route (no new endpoint, no caching).
export interface IsolationStatus {
  platform: string;
  preferred: string;
  interactive_local_fallback_allowed: boolean;
  unattended_local_fallback_allowed: boolean;
  runtime: { available: boolean; name: string; version?: string; detail?: string };
  decision: { backend?: string; fell_back?: boolean; reason?: string } | null;
  refused: { reason: string; config_key: string; unattended?: boolean } | null;
  sandbox_tools?: {
    platform?: string;
    covered_scope?: string;
    limits?: Record<string, string>;
  };
}

export async function getIsolationStatus(): Promise<IsolationStatus> {
  const res = await fetch(`${httpBase()}/v1/executor/isolation`);
  return res.json();
}

// The write half (G3, 2026-09-26): the same switch `executor fallback allow|refuse` writes, so a
// person who does not live in a terminal can still refuse the unisolated fallback. The server
// performs the CLI's own write (`update_global_table("executor", …)`) and refuses a body that is
// not a boolean rather than guessing.
export async function setExecutorFallback(
  allow: boolean,
): Promise<{ ok: boolean; interactive_fallback: string; config?: string }> {
  const res = await fetch(`${httpBase()}/v1/executor/fallback`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ allow }),
  });
  return res.json();
}

// Track G · G2 (2026-09-26): the recoverability surface. The product half already exists (HTTP
// routes + the bounded, redacted payload); what was missing was a human door. These three calls
// are the existing routes verbatim — GET the lists, POST one row back. The store-destroying
// `empty` route is deliberately NOT exposed here.
export interface RecoveryEntry {
  id: string;
  kind?: string;
  path?: string;
  bytes?: number;
  at?: number;
  reason?: string;
  is_dir?: boolean;
}

export interface RecoveryStatus {
  entries: {
    trash: RecoveryEntry[];
    snapshots: RecoveryEntry[];
    truncated: { trash: number; snapshots: number };
  };
  trash_never_auto_pruned?: boolean;
  [key: string]: unknown;
}

export async function getRecoveryStatus(): Promise<RecoveryStatus> {
  const res = await fetch(`${httpBase()}/v1/recovery`);
  return res.json();
}

export async function restoreRecoveryTrash(
  entryId: string,
  overwrite = false,
): Promise<{ ok: boolean; reason?: string; reason_text?: string }> {
  const res = await fetch(`${httpBase()}/v1/recovery/trash/${encodeURIComponent(entryId)}/restore`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ overwrite }),
  });
  return res.json();
}

export async function restoreRecoverySnapshot(
  snapshotId: string,
): Promise<{ ok: boolean; reason?: string; reason_text?: string }> {
  const res = await fetch(
    `${httpBase()}/v1/recovery/snapshots/${encodeURIComponent(snapshotId)}/restore`,
    { method: "POST" },
  );
  return res.json();
}

export interface LegacyArchiveStatus {
  state: "available" | "missing" | "already_current" | "unavailable" | "unsupported";
  active_path: string;
  legacy_path: string;
  legacy_files: { path: string; available: boolean };
  local_assets: { path: string; available: boolean };
}

export interface LegacyArchiveView {
  handle: string;
  sessions: Array<{ id: string; title: string }>;
}

export interface LegacyArchiveConversation {
  title: string;
  messages: Array<{ role: "user" | "assistant"; text: string }>;
}

async function legacyArchiveRequest<T>(suffix = "", method = "GET"): Promise<T> {
  const res = await fetch(`${httpBase()}/v1/recovery/legacy-archive${suffix}`, { method });
  if (!res.ok) throw new Error("legacy_archive_unavailable");
  return res.json();
}

export async function getLegacyArchiveStatus(): Promise<LegacyArchiveStatus> {
  const status = await legacyArchiveRequest<LegacyArchiveStatus | null>();
  const states = ["available", "missing", "already_current", "unavailable", "unsupported"];
  if (!status || !states.includes(status.state)
    || typeof status.active_path !== "string" || typeof status.legacy_path !== "string"
    || typeof status.legacy_files?.path !== "string" || typeof status.legacy_files.available !== "boolean"
    || typeof status.local_assets?.path !== "string" || typeof status.local_assets.available !== "boolean") {
    throw new Error("legacy_archive_unavailable");
  }
  return status;
}
export const openLegacyArchive = () => legacyArchiveRequest<LegacyArchiveView>("/open", "POST");
export const getLegacyArchiveConversation = (handle: string, sessionId: string) =>
  legacyArchiveRequest<LegacyArchiveConversation>(`/${encodeURIComponent(handle)}/sessions/${encodeURIComponent(sessionId)}`);
export const closeLegacyArchive = (handle: string) =>
  legacyArchiveRequest<{ ok: boolean }>(`/${encodeURIComponent(handle)}`, "DELETE");

// Track G · G4 (2026-09-26): the growth loop's own state. The endpoint has been there since
// 阶段 12 (`GET /v1/growth`) and the CLI reads it (`growth status`), but no GUI surface consumed
// it — so whether background reflection is on, what stops it, and what it proposed were invisible
// in the app. This is the read half only (the switch still needs a config-write route).
export interface GrowthStatus {
  bounded_memory?: {
    files?: Array<{
      kind?: string;
      title?: string;
      entries?: number;
      chars?: number;
      char_limit?: number;
      full?: boolean;
    }>;
  };
  reflection?: {
    enabled?: boolean;
    configured?: boolean;
    available?: boolean;
    every_n_turns?: number;
    model?: string;
    // 真实读到的形状（2026-09-26，跑 `manager.growth_status()` 观测）：节拍与模型在 `config` 下，
    // 顶层只有 `model`；`every_n_turns` 顶层**不存在**。两处都留着，读的时候以 `config` 为准。
    config?: { enabled?: boolean; model?: string; every_n_turns?: number };
  };
  skill_curator?: Record<string, unknown>;
  proposals?: Array<{ name?: string; description?: string; source?: string }>;
  reflection_gates?: {
    skip_running_sessions?: boolean;
    skip_parked_sessions?: boolean;
    budget_blocked?: boolean;
    last_skips?: Record<string, string>;
  };
}

export async function getGrowthStatus(): Promise<GrowthStatus> {
  const res = await fetch(`${httpBase()}/v1/growth`);
  return res.json();
}

// The write half (G4, 2026-09-26, 指挥裁决 A 限幅版): the on/off switch only. The route refuses
// anything but a boolean `enabled` — cadence and model stay CLI-only until O-4 is ruled.
export async function setGrowthEnabled(
  enabled: boolean,
): Promise<{ ok: boolean; enabled?: boolean; config?: string }> {
  const res = await fetch(`${httpBase()}/v1/growth`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled }),
  });
  return res.json();
}
