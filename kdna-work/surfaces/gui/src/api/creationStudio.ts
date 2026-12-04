import { connectEvents, getSidecarReadConnection, type LibraryAssetEntry } from "../api";
import {
  normalizeDiagnostics,
  normalizeDiffSummary,
  normalizeJudgment,
  normalizeMaterial,
  normalizeMessage,
  normalizeQuestionCard,
  normalizeStudioSession,
  normalizeStudioSummary,
  normalizeToolEvent,
} from "../components/KdnaStudioModel";
import type {
  CreationStartingPath,
  CreationStudioSeedNoteItem,
  EpistemicMode,
  JudgmentAdoption,
  MaterialOwnership,
  StudioDraftSession,
  StudioDraftSummary,
  StudioJudgment,
  StudioMaterialItem,
  StudioPreviewResult,
  StudioPublishResult,
  StudioQuestionCard,
  StudioToolEvent,
  StudioTurnResult,
} from "../components/KdnaStudioTypes";

function studioUrl(path: string): string {
  const { httpBase } = getSidecarReadConnection();
  return `${httpBase.replace(/\/$/, "")}${path}`;
}

async function studioFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const { authToken } = getSidecarReadConnection();
  const headers = new Headers(init.headers);
  const token = authToken();
  if (token) headers.set("X-Kdna-Work-Token", token);
  return globalThis.fetch(studioUrl(path), { ...init, headers });
}

async function parseJsonSafe(response: Response): Promise<Record<string, unknown>> {
  try {
    const parsed = await response.json();
    return parsed && typeof parsed === "object" ? (parsed as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

function networkFailure(exc: unknown): { ok: false; code: string; error: string } {
  return {
    ok: false,
    code: "KDNA_WORK_BACKEND_UNAVAILABLE",
    error: exc instanceof Error ? exc.message : String(exc),
  };
}

export interface CreateStudioSessionRequest {
  starting_path: CreationStartingPath;
  epistemic_mode?: EpistemicMode;
  title?: string;
  domain?: string;
  language?: string;
  opening_text?: string;
  source_asset_id?: string;
  source_asset_version?: string;
  source_asset_title?: string;
  revision_mode?: "revise" | "derive";
  source_passphrase?: string;
  session_ids?: string[];
  note_items?: CreationStudioSeedNoteItem[];
}

export interface AddStudioMaterialRequest {
  origin: "paste" | "web" | "obsidian" | "feishu" | "notes" | "local_paths" | "record";
  ownership?: MaterialOwnership;
  title?: string;
  text?: string;
  content?: string;
  url?: string;
  urls?: string[];
  local_paths?: string[];
  obsidian?: { vault: string; path?: string; paths?: string[]; folder?: string; limit?: number };
  feishu?: { doc?: string; docs?: string[]; title?: string };
  note_items?: CreationStudioSeedNoteItem[];
}

export interface AuthorizeResearchRequest {
  approved: true;
  scope_summary: string;
  urls?: string[];
  queries?: string[];
}

export interface StudioTurnRequest {
  message?: string;
  answer_card?: {
    question_id: string;
    choice: "A" | "B" | "neither";
    rationale?: string;
  };
  focused_judgment_id?: string;
}

export interface AddStudioJudgmentRequest {
  id?: string;
  focus: string;
  statement: string;
  form?: "rule" | "conclusion";
  answer_kind?: string;
  method?: string;
  reasons?: string[];
  applies_when?: string;
  boundaries?: string;
  exceptions?: string[];
  misuse?: string[];
  adoption?: JudgmentAdoption;
}

export interface PatchStudioJudgmentRequest {
  adoption?: JudgmentAdoption;
  focus?: string;
  statement?: string;
  form?: "rule" | "conclusion";
  answer_kind?: string;
  method?: string;
  reasons?: string[];
  applies_when?: string;
  boundaries?: string;
  exceptions?: string[];
  misuse?: string[];
}

export interface PublishStudioRequest {
  protect_password?: string;
  confirm_diff?: boolean;
  source_passphrase?: string;
  revision_note?: string;
  title?: string;
  domain?: string;
  version?: string;
  note?: string;
}

export interface StudioEventHandlers {
  onTokenDelta?: (payload: { draft_id: string; message_id: string; delta: string }) => void;
  onToolStatus?: (payload: { draft_id: string; event: StudioToolEvent }) => void;
  onQuestionCard?: (payload: { draft_id: string; card: StudioQuestionCard }) => void;
  onCandidateProposed?: (payload: { draft_id: string; judgment: StudioJudgment; action?: string }) => void;
  onDraftUpdated?: (payload: {
    draft_id: string;
    updated_at?: string;
    judgment_count?: number;
    adopted_count?: number;
    title?: string;
  }) => void;
}

export async function listStudioSessions(): Promise<{
  ok: boolean;
  sessions: StudioDraftSummary[];
  code?: string;
  error?: string;
}> {
  try {
    const res = await studioFetch("/v1/kdna/studio/sessions", { cache: "no-store" });
    const data = await parseJsonSafe(res);
    if (!res.ok || data.ok === false) {
      return {
        ok: false,
        sessions: [],
        code: typeof data.code === "string" ? data.code : undefined,
        error: typeof data.error === "string" ? data.error : `HTTP ${res.status}`,
      };
    }
    const rawList = Array.isArray(data.sessions) ? data.sessions : [];
    return {
      ok: true,
      sessions: rawList.map(normalizeStudioSummary).filter((s) => Boolean(s.draft_id)),
    };
  } catch (exc) {
    return { ...networkFailure(exc), sessions: [] };
  }
}

export async function createStudioSession(
  request: CreateStudioSessionRequest,
): Promise<{ ok: boolean; session?: StudioDraftSession; code?: string; error?: string }> {
  try {
    const res = await studioFetch("/v1/kdna/studio/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    });
    const data = await parseJsonSafe(res);
    if (!res.ok || data.ok === false || !data.session) {
      return {
        ok: false,
        code: typeof data.code === "string" ? data.code : undefined,
        error: typeof data.error === "string" ? data.error : `HTTP ${res.status}`,
      };
    }
    return { ok: true, session: normalizeStudioSession(data.session) };
  } catch (exc) {
    return networkFailure(exc);
  }
}

export async function getStudioSession(
  draftId: string,
): Promise<{ ok: boolean; session?: StudioDraftSession; code?: string; error?: string }> {
  try {
    const res = await studioFetch(`/v1/kdna/studio/sessions/${encodeURIComponent(draftId)}`, {
      cache: "no-store",
    });
    const data = await parseJsonSafe(res);
    if (!res.ok || data.ok === false || !data.session) {
      return {
        ok: false,
        code: typeof data.code === "string" ? data.code : undefined,
        error: typeof data.error === "string" ? data.error : `HTTP ${res.status}`,
      };
    }
    return { ok: true, session: normalizeStudioSession(data.session) };
  } catch (exc) {
    return networkFailure(exc);
  }
}

export async function patchStudioSession(
  draftId: string,
  patch: Partial<{
    title: string;
    summary: string;
    domain: string;
    epistemic_mode: EpistemicMode;
    keywords: string[];
    worldview: string[];
    value_order: string[];
    judgments: StudioJudgment[];
  }>,
): Promise<{ ok: boolean; session?: StudioDraftSession; code?: string; error?: string }> {
  try {
    const res = await studioFetch(`/v1/kdna/studio/sessions/${encodeURIComponent(draftId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
    const data = await parseJsonSafe(res);
    if (!res.ok || data.ok === false || !data.session) {
      return {
        ok: false,
        code: typeof data.code === "string" ? data.code : undefined,
        error: typeof data.error === "string" ? data.error : `HTTP ${res.status}`,
      };
    }
    return { ok: true, session: normalizeStudioSession(data.session) };
  } catch (exc) {
    return networkFailure(exc);
  }
}

export async function deleteStudioSession(
  draftId: string,
): Promise<{ ok: boolean; deleted?: boolean; draft_id?: string; code?: string; error?: string }> {
  try {
    const res = await studioFetch(`/v1/kdna/studio/sessions/${encodeURIComponent(draftId)}`, {
      method: "DELETE",
    });
    const data = await parseJsonSafe(res);
    if (!res.ok || data.ok === false) {
      return {
        ok: false,
        code: typeof data.code === "string" ? data.code : undefined,
        error: typeof data.error === "string" ? data.error : `HTTP ${res.status}`,
      };
    }
    return { ok: true, deleted: true, draft_id: draftId };
  } catch (exc) {
    return networkFailure(exc);
  }
}

export async function addStudioMaterial(
  draftId: string,
  payload: AddStudioMaterialRequest,
): Promise<{
  ok: boolean;
  material?: StudioMaterialItem;
  materials?: StudioMaterialItem[];
  session?: StudioDraftSession;
  code?: string;
  error?: string;
}> {
  try {
    const res = await studioFetch(`/v1/kdna/studio/sessions/${encodeURIComponent(draftId)}/materials`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await parseJsonSafe(res);
    if (!res.ok || data.ok === false) {
      return {
        ok: false,
        code: typeof data.code === "string" ? data.code : undefined,
        error: typeof data.error === "string" ? data.error : `HTTP ${res.status}`,
      };
    }
    return {
      ok: true,
      material: data.material ? normalizeMaterial(data.material) : undefined,
      materials: Array.isArray(data.materials)
        ? data.materials.map((m, idx) => normalizeMaterial(m, idx))
        : undefined,
      session: data.session ? normalizeStudioSession(data.session) : undefined,
    };
  } catch (exc) {
    return networkFailure(exc);
  }
}

export async function uploadStudioMaterialFiles(
  draftId: string,
  files: File[],
  ownership: MaterialOwnership = "works",
): Promise<{
  ok: boolean;
  material?: StudioMaterialItem;
  materials?: StudioMaterialItem[];
  session?: StudioDraftSession;
  code?: string;
  error?: string;
}> {
  try {
    const formData = new FormData();
    formData.append("ownership", ownership);
    if (files.length === 1) {
      formData.append("file", files[0], files[0].name);
    } else {
      for (const file of files) {
        formData.append("files", file, file.name);
      }
    }
    const res = await studioFetch(`/v1/kdna/studio/sessions/${encodeURIComponent(draftId)}/materials`, {
      method: "POST",
      body: formData,
    });
    const data = await parseJsonSafe(res);
    if (!res.ok || data.ok === false) {
      return {
        ok: false,
        code: typeof data.code === "string" ? data.code : undefined,
        error: typeof data.error === "string" ? data.error : `HTTP ${res.status}`,
      };
    }
    return {
      ok: true,
      material: data.material ? normalizeMaterial(data.material) : undefined,
      materials: Array.isArray(data.materials)
        ? data.materials.map((m, idx) => normalizeMaterial(m, idx))
        : undefined,
      session: data.session ? normalizeStudioSession(data.session) : undefined,
    };
  } catch (exc) {
    return networkFailure(exc);
  }
}

export async function deleteStudioMaterial(
  draftId: string,
  materialId: string,
): Promise<{ ok: boolean; session?: StudioDraftSession; code?: string; error?: string }> {
  try {
    const res = await studioFetch(
      `/v1/kdna/studio/sessions/${encodeURIComponent(draftId)}/materials/${encodeURIComponent(materialId)}`,
      { method: "DELETE" },
    );
    const data = await parseJsonSafe(res);
    if (!res.ok || data.ok === false) {
      return {
        ok: false,
        code: typeof data.code === "string" ? data.code : undefined,
        error: typeof data.error === "string" ? data.error : `HTTP ${res.status}`,
      };
    }
    return {
      ok: true,
      session: data.session ? normalizeStudioSession(data.session) : undefined,
    };
  } catch (exc) {
    return networkFailure(exc);
  }
}

export async function authorizeStudioResearch(
  draftId: string,
  payload: AuthorizeResearchRequest,
): Promise<{
  ok: boolean;
  session?: StudioDraftSession;
  fetched_materials?: StudioMaterialItem[];
  research_errors?: string[];
  code?: string;
  error?: string;
}> {
  try {
    const res = await studioFetch(
      `/v1/kdna/studio/sessions/${encodeURIComponent(draftId)}/authorize-research`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
    );
    const data = await parseJsonSafe(res);
    if (!res.ok || data.ok === false) {
      return {
        ok: false,
        session: data.session ? normalizeStudioSession(data.session) : undefined,
        code: typeof data.code === "string" ? data.code : undefined,
        error: typeof data.error === "string" ? data.error : `HTTP ${res.status}`,
      };
    }
    return {
      ok: true,
      session: data.session ? normalizeStudioSession(data.session) : undefined,
      fetched_materials: Array.isArray(data.fetched_materials)
        ? data.fetched_materials.map((m, idx) => normalizeMaterial(m, idx))
        : undefined,
      research_errors: Array.isArray(data.research_errors)
        ? data.research_errors.filter((e): e is string => typeof e === "string")
        : undefined,
    };
  } catch (exc) {
    return networkFailure(exc);
  }
}

export async function sendStudioTurn(
  draftId: string,
  payload: StudioTurnRequest,
): Promise<StudioTurnResult> {
  try {
    const res = await studioFetch(`/v1/kdna/studio/sessions/${encodeURIComponent(draftId)}/turn`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await parseJsonSafe(res);
    const session = data.session ? normalizeStudioSession(data.session) : undefined;
    if (!res.ok || data.ok === false) {
      return {
        ok: false,
        session,
        code: typeof data.code === "string" ? data.code : undefined,
        error: typeof data.error === "string" ? data.error : `HTTP ${res.status}`,
        note: typeof data.note === "string" ? data.note : undefined,
      };
    }
    return {
      ok: true,
      session,
      assistant_message: data.assistant_message ? normalizeMessage(data.assistant_message) : null,
      pending_question_card: normalizeQuestionCard(data.pending_question_card),
      tool_events: Array.isArray(data.tool_events)
        ? data.tool_events.map(normalizeToolEvent).filter((e): e is StudioToolEvent => Boolean(e))
        : undefined,
      proposed_judgments: Array.isArray(data.proposed_judgments)
        ? data.proposed_judgments.map((j, idx) => normalizeJudgment(j, idx))
        : undefined,
      source: typeof data.source === "string" ? data.source : undefined,
      note: typeof data.note === "string" ? data.note : undefined,
    };
  } catch (exc) {
    return networkFailure(exc);
  }
}

export async function addStudioJudgment(
  draftId: string,
  payload: AddStudioJudgmentRequest,
): Promise<{
  ok: boolean;
  judgment?: StudioJudgment;
  session?: StudioDraftSession;
  code?: string;
  error?: string;
}> {
  try {
    const res = await studioFetch(
      `/v1/kdna/studio/sessions/${encodeURIComponent(draftId)}/judgments`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
    );
    const data = await parseJsonSafe(res);
    if (!res.ok || data.ok === false) {
      return {
        ok: false,
        code: typeof data.code === "string" ? data.code : undefined,
        error: typeof data.error === "string" ? data.error : `HTTP ${res.status}`,
      };
    }
    return {
      ok: true,
      judgment: data.judgment ? normalizeJudgment(data.judgment) : undefined,
      session: data.session ? normalizeStudioSession(data.session) : undefined,
    };
  } catch (exc) {
    return networkFailure(exc);
  }
}

export async function patchStudioJudgment(
  draftId: string,
  judgmentId: string,
  patch: PatchStudioJudgmentRequest,
): Promise<{
  ok: boolean;
  judgment?: StudioJudgment;
  session?: StudioDraftSession;
  code?: string;
  error?: string;
}> {
  try {
    const res = await studioFetch(
      `/v1/kdna/studio/sessions/${encodeURIComponent(draftId)}/judgments/${encodeURIComponent(judgmentId)}`,
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      },
    );
    const data = await parseJsonSafe(res);
    if (!res.ok || data.ok === false) {
      return {
        ok: false,
        code: typeof data.code === "string" ? data.code : undefined,
        error: typeof data.error === "string" ? data.error : `HTTP ${res.status}`,
      };
    }
    return {
      ok: true,
      judgment: data.judgment ? normalizeJudgment(data.judgment) : undefined,
      session: data.session ? normalizeStudioSession(data.session) : undefined,
    };
  } catch (exc) {
    return networkFailure(exc);
  }
}

export async function previewStudioKdna(draftId: string): Promise<StudioPreviewResult> {
  try {
    const res = await studioFetch(
      `/v1/kdna/studio/sessions/${encodeURIComponent(draftId)}/preview-kdna`,
      { method: "POST" },
    );
    const data = await parseJsonSafe(res);
    if (!res.ok || data.ok === false) {
      return {
        ok: false,
        diagnostics: normalizeDiagnostics(data.diagnostics),
        diff_summary: normalizeDiffSummary(data.diff_summary),
        code: typeof data.code === "string" ? data.code : undefined,
        error: typeof data.error === "string" ? data.error : `HTTP ${res.status}`,
      };
    }
    return {
      ok: true,
      bytes_b64: typeof data.bytes_b64 === "string" ? data.bytes_b64 : undefined,
      filename: typeof data.filename === "string" ? data.filename : undefined,
      sha256: typeof data.sha256 === "string" ? data.sha256 : undefined,
      byte_size: typeof data.byte_size === "number" ? data.byte_size : undefined,
      asset_id: typeof data.asset_id === "string" ? data.asset_id : undefined,
      version: typeof data.version === "string" ? data.version : undefined,
      diagnostics: normalizeDiagnostics(data.diagnostics),
      diff_summary: normalizeDiffSummary(data.diff_summary),
    };
  } catch (exc) {
    return networkFailure(exc);
  }
}

export async function publishStudioSession(
  draftId: string,
  payload: PublishStudioRequest = {},
): Promise<StudioPublishResult> {
  try {
    const body: Record<string, unknown> = {
      ...(payload.protect_password ? { protect_password: payload.protect_password } : {}),
      ...(payload.confirm_diff !== undefined ? { confirm_diff: payload.confirm_diff } : {}),
      ...(payload.source_passphrase ? { source_passphrase: payload.source_passphrase } : {}),
      ...(payload.revision_note || payload.note
        ? { revision_note: payload.revision_note || payload.note }
        : {}),
      ...(payload.title ? { title: payload.title } : {}),
      ...(payload.domain ? { domain: payload.domain } : {}),
      ...(payload.version ? { version: payload.version } : {}),
    };
    const res = await studioFetch(
      `/v1/kdna/studio/sessions/${encodeURIComponent(draftId)}/publish`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      },
    );
    const data = await parseJsonSafe(res);
    if (!res.ok || data.ok === false) {
      return {
        ok: false,
        diff: data.diff,
        diff_summary: normalizeDiffSummary(data.diff_summary ?? data.diff),
        session: data.session ? normalizeStudioSession(data.session) : undefined,
        code: typeof data.code === "string" ? data.code : undefined,
        error: typeof data.error === "string" ? data.error : `HTTP ${res.status}`,
      };
    }
    const entry = (data.entry ?? data.library_entry) as LibraryAssetEntry | undefined;
    return {
      ok: true,
      asset_id: typeof data.asset_id === "string" ? data.asset_id : entry?.asset_id,
      version: typeof data.version === "string" ? data.version : entry?.version,
      sha256: typeof data.sha256 === "string" ? data.sha256 : undefined,
      file: typeof data.file === "string" ? data.file : entry?.file,
      library_root: typeof data.library_root === "string" ? data.library_root : undefined,
      entry,
      library_entry: entry,
      diff: data.diff,
      diff_summary: normalizeDiffSummary(data.diff_summary ?? data.diff),
      protected: Boolean(data.protected),
      recovery_code: typeof data.recovery_code === "string" ? data.recovery_code : undefined,
      session: data.session ? normalizeStudioSession(data.session) : undefined,
    };
  } catch (exc) {
    return networkFailure(exc);
  }
}

export async function createStudioFromSessions(payload: {
  session_ids: string[];
  title?: string;
  domain?: string;
}): Promise<{
  ok: boolean;
  session?: StudioDraftSession;
  imported_sessions?: number;
  code?: string;
  error?: string;
}> {
  try {
    const res = await studioFetch("/v1/kdna/create/from-sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await parseJsonSafe(res);
    if (!res.ok || data.ok === false || !data.session) {
      return {
        ok: false,
        code: typeof data.code === "string" ? data.code : undefined,
        error: typeof data.error === "string" ? data.error : `HTTP ${res.status}`,
      };
    }
    return {
      ok: true,
      session: normalizeStudioSession(data.session),
      imported_sessions: typeof data.imported_sessions === "number" ? data.imported_sessions : undefined,
    };
  } catch (exc) {
    return networkFailure(exc);
  }
}

/**
 * Subscribe to real-time Creation Studio streaming events over `/ws/events`
 * filtered to a specific `draft_id`. Gracefully returns a no-op cleanup if
 * WebSocket is unavailable (e.g. headless unit test without WS mock).
 */
export function subscribeStudioEvents(
  draftId: string,
  handlers: StudioEventHandlers,
): () => void {
  if (!draftId || typeof WebSocket === "undefined") return () => {};
  try {
    return connectEvents((msg) => {
      const data = msg?.data;
      if (!data || typeof data !== "object" || data.draft_id !== draftId) return;
      switch (msg.type) {
        case "studio_token_delta":
          handlers.onTokenDelta?.({
            draft_id: draftId,
            message_id: typeof data.message_id === "string" ? data.message_id : "",
            delta: typeof data.delta === "string" ? data.delta : "",
          });
          break;
        case "studio_tool_status": {
          const event = normalizeToolEvent(data);
          if (event) handlers.onToolStatus?.({ draft_id: draftId, event });
          break;
        }
        case "studio_question_card": {
          const card = normalizeQuestionCard(data.card ?? data);
          if (card) handlers.onQuestionCard?.({ draft_id: draftId, card });
          break;
        }
        case "studio_candidate_proposed": {
          const rawJudgment = data.judgment ?? data;
          if (rawJudgment && typeof rawJudgment === "object") {
            handlers.onCandidateProposed?.({
              draft_id: draftId,
              judgment: normalizeJudgment(rawJudgment),
              action: typeof data.action === "string" ? data.action : undefined,
            });
          }
          break;
        }
        case "studio_draft_updated":
          handlers.onDraftUpdated?.({
            draft_id: draftId,
            updated_at: typeof data.updated_at === "string" ? data.updated_at : undefined,
            judgment_count: typeof data.judgment_count === "number" ? data.judgment_count : undefined,
            adopted_count: typeof data.adopted_count === "number" ? data.adopted_count : undefined,
            title: typeof data.title === "string" ? data.title : undefined,
          });
          break;
        default:
          break;
      }
    });
  } catch {
    return () => {};
  }
}
