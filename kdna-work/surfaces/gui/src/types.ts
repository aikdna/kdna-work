export type EventType =
  | "ready"
  | "inbound"
  | "user_message_accepted"
  | "user_message_pending"
  | "turn_start"
  | "assistant_delta"
  | "reasoning_delta"
  | "assistant_message"
  | "tool_proposed"
  | "permission_required"
  | "directory_requested"
  | "question_requested"
  | "plan_proposed"
  | "tool_started"
  | "tool_finished"
  | "iteration_end"
  | "turn_end"
  | "project_delivery_notice"
  | "error"
  | "input_rejected"
  | "prompt_response_accepted"
  | "interrupted"
  | "model_changed"
  | "mode_changed"
  | "compacting"
  | "compacted"
  | "turn_done";

export interface WsEvent {
  type: EventType;
  data: any;
  event_seq?:number;
}

// Re-exported for transcript items below. Lives in api.ts (the REST/WS contract source of truth);
// type-only import, so there's no runtime cycle with api.ts's `import type { ... } from "./types"`.
import type { MessageSource } from "./api";

// "always_task" persists to the owning automation's task record (standing scoped
// approval, UX-DECISIONS §25) — offered only on automation-run approval cards, in-app.
export type ApprovalDecision = "once" | "deny" | "always_tool" | "always_command" | "always_task" | "project_scope" | "allow_public_web_turn";

export type PromptKind = "approval" | "question" | "directory" | "plan";
export interface PromptIdentity {
  prompt_id: string;
  prompt_kind: PromptKind;
  session_id: string;
}

export type TaskJudgmentReference = { title: string } & (
  { version_mode: "choose" | "latest" } | { version_mode: "exact"; version: string }
);

export interface TodoItem {
  content: string;
  status: "pending" | "in_progress" | "done";
}

export interface TurnRoutingStats {
  lead_calls: number;
  worker_calls: number;
  actual_cost_usd?: number | null;
  lead_baseline_cost_usd?: number | null;
  estimated_savings_usd?: number | null;
  lead_model?: string;
  worker_model?: string;
}

// Per-round-trip token counts, as attached by the server to assistant messages and
// the assistant_message event (`{model, input, output, cache_read, cache_write}`).
// Absent on older servers and on backends that don't report usage.
export interface TurnUsage {
  model?: string | null;
  input: number;
  output: number;
  cache_read: number;
  cache_write: number;
  call_cost_usd?: number | null;
  turn_cost_usd?: number | null;
  session_cost_usd?: number | null;
  cost_known?: boolean;
  turn_cost_limit_usd?: number | null;
  session_cost_limit_usd?: number | null;
  routing_role?: string;
}

// Per-session accumulation, keyed by model id (multiple models when the user
// switched mid-session). `context` = the latest round-trip's prompt-side total —
// what currently occupies the active model's context window.
export interface SessionUsage {
  byModel: Record<string, TurnUsage>;
  context: number;
  call_cost_usd?: number | null;
  turn_cost_usd?: number | null;
  session_cost_usd?: number | null;
  cost_known?: boolean;
  turn_cost_limit_usd?: number | null;
  session_cost_limit_usd?: number | null;
  routing_role?: string;
  routing?: TurnRoutingStats | null;
}

export interface SessionInfo {
  assistant_id?: string | null;
  session_id: string;
  title?: string;
  workspace: string;
  agent: string;
  model: string;
  mode: string;
  updated_at: string | null;
  messages: number;
  // Canonical visible assistant reply revision; null when there is no reply.
  response_revision?: string | null;
  pinned?: boolean;
  archived?: boolean;
  // Inbox items awaiting this session (the amber attention count that bubbles up the sidebar).
  attention?: number;
  // working = in-flight turn; sleeping = a self-wake is pending; idle = neither. A count-less dot.
  liveness?: "working" | "sleeping" | "idle";
  // Channels this session listens to (inbound subscriptions).
  subscriptions?: string[];
  // §31: set when the session was spawned by a platform mention rather than the user —
  // machine key ("slack") + display label ("#general · T0ABCD"). Drives the sidebar's
  // "From Slack" group and the row's platform icon.
  origin?: string;
  origin_label?: string;
}

// Attachments (images, PDFs, text files) sent with a user message.
export interface Attachment {
  kind: "image" | "text" | "pdf";
  name: string;
  mime?: string;
  data_url?: string; // images + PDFs
  text?: string; // text files
}
export interface UserSubmission {id:string;text:string;attachments?:Attachment[];skill?:string;model?:string;
  judgmentSelection?: import("./api").TaskJudgmentPayload}

// Transcript items
// `ts` = unix seconds (the server's canonical-message stamp; live items stamp locally).
// Optional: sessions saved before the server stamped timestamps have none.

// Per-turn judgment attribution (D7 ①): the identity of the judgment asset whose capsule
// the engine ACTUALLY had injected when it built the turn that produced this message —
// exactly the `kdna` field of that turn's `turn_start` event (coworker/engine.py:322).
//
// It is a LIVE fact, not a stored one: the server persists no such field on the message,
// so replayed history carries none and the row stays silent rather than guessing from the
// activation ledger (a mid-session activation never reaches an engine that was already
// built, and the ledger would claim it did).
export interface TurnKdna {
  asset_id: string | null;
  title: string;
  version: string | null;
  judgment_ids?: string[];
  selection_mode?: string;
  adopted_count?: number;
  applied?: boolean;
}

export interface SoulAttributionTopic {
  topic_id: string;
  title: string;
  judgment_count?: number;
  summary?: string;
}

export interface PersonalContextTrace {
  memory_count: number;
  memory_ids: string[];
  soul_active: boolean;
  soul_topic_count: number;
  soul_topics?: SoulAttributionTopic[];
  ephemeral: boolean;
}

export interface ReadTraceAsset {
  asset_id: string;
  asset_version: string;
  file_sha256?: string;
  title: string;
  read_judgment_ids: string[];
  cited_judgment_ids: string[];
  unverified_citation_count: number;
  truncated_total: number;
}

export interface ReadTrace {
  mode: "auto" | "custom" | "none" | "legacy" | string;
  assets: ReadTraceAsset[];
}

// 阶段 15B 交付 2c — the independent reviewer's own verdict, as the engine recorded it
// (`coworker/review.py::ReviewOutcome.to_dict`). The card shows `reason` verbatim: it is the
// reviewer's own words for why it hesitated, not a second copy invented by the UI.
export interface ReviewNote {
  verdict?: "allow" | "ask" | "deny" | string;
  reason?: string;
  reviewer?: string;
  model?: string;
  independent?: boolean;
  degraded?: boolean;
  coverage_not_covered?: string[];
}

// 阶段 15B 交付 2b — provenance of one file the action names, produced by our own records
// (`coworker/provenance.py`): who wrote it (agent / unknown), how many session steps ago, its
// path, size and sha256. NEVER file content — the body never leaves the backend.
export interface ProvenanceEntry {
  path?: string;
  target?: string;
  origin?: "agent" | "unknown" | string;
  written_by?: string;
  session_id?: string;
  step?: number | null;
  steps_ago?: number | null;
  length?: number | null;
  sha256?: string;
  existed_before?: boolean | null;
  changed_since_write?: boolean | null;
  note?: string;
}

export type ArtifactReplyReference = { sessionId: string; replyId: string | null };
export type LinkedArtifactWrite = { path: string; tool_path: string; tool_reply_id: string };

export function artifactReplyIdOf(value: unknown): string | undefined {
  return typeof value === "string" && value.length > 0 && value.trim() === value ? value : undefined;
}

export function artifactPathsOf(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return [...new Set(value.filter((path): path is string => typeof path === "string" && !!path.trim()))];
}

export function linkedArtifactWritesOf(value: unknown): LinkedArtifactWrite[] {
  if (!Array.isArray(value)) return [];
  return value.filter((link): link is LinkedArtifactWrite => link && typeof link === "object"
    && typeof link.path === "string" && !!link.path && typeof link.tool_path === "string" && !!link.tool_path
    && !!artifactReplyIdOf(link.tool_reply_id));
}

export type Item =
  | { kind: "user"; text: string; attachments?: Attachment[]; ts?: number; clientMessageId?:string; delivery?:"sending"|"unconfirmed" }
  // A connector-delivered inbound message (Slack/Salesforce/…), rendered as a structured card
  // (ConnectorMessageCard) instead of a plain user bubble. Generalizes to any connector via the
  // registry — no per-connector special-casing.
  | { kind: "connector"; source: MessageSource }
  // A satellite delivery result (W-7 T2), rendered as a ResultCard (pure presentation).
  | { kind: "result"; result: ResultData }
  | { kind: "assistant"; text: string; ts?: number; reasoning?: string; kdna?: TurnKdna; readTrace?: ReadTrace; personalContextTrace?: PersonalContextTrace; artifactReplyId?: string; artifactLinkedWrites?: LinkedArtifactWrite[]; hasToolCalls?: boolean }
  // `hidden` = results the user's privacy filters removed before the agent saw them
  // (from the tool message's `_display` sidecar; the agent-visible content has no trace).
  // `standingRule` = the task-scoped rule that auto-allowed this call ("tool → target").
  | { kind: "tool"; id: string; name: string; args: any; status: string; phase?: "proposed" | "started"; preview?: string; hidden?: number; standingRule?: string; artifactReplyId?: string; artifactPaths?: string[] }
  | {
      kind: "approval";
      prompt?: PromptIdentity;
      // Exact display association only; prompt identity still owns the decision.
      toolCallId?: string;
      name: string;
      args: any;
      reason: string;
      category?: string;
      plannedJudgment?: TaskJudgmentReference;
      // The exact target a standing rule could pin (server-computed) — with a run
      // context, the card offers "Allow every time" (§25).
      standingTarget?: string;
      reconfirmation?: boolean;
      externalSources?: { tool?: string; target?: string }[];
      // 阶段 15B 交付 2c: the independent reviewer's own verdict + reason — why it hesitated
      // (or why it could not decide) and therefore why a person is being asked. Absent when the
      // review layer is off, or when the action never reached it.
      review?: ReviewNote;
      // 阶段 15B 交付 2b: our records about the files this action names (who wrote them, how
      // many steps ago, size, digest) — structured metadata only, never file content.
      provenance?: ProvenanceEntry[];
      resolved?: ApprovalDecision;
    }
  | {
      kind: "dirreq";
      prompt?: PromptIdentity;
      reason: string;
      path?: string;
      writable?: boolean;
      resolved?: "granted" | "denied";
    }
  | {
      kind: "planreq";
      prompt?: PromptIdentity;
      plan: string;
      resolved?: "approved" | "rejected";
    }
  | {
      // A live ask_user prompt (attended sessions answer inline; unattended ones route to the Inbox).
      kind: "question";
      prompt?: PromptIdentity;
      question: string;
      options?: QuestionOption[];
      allow_text?: boolean;
      multi?: boolean;
      header?: string;
      questions?: GroupedQuestion[];
      resolved?: string;
      answered?: boolean; // An accepted empty answer is still resolved.
    }
  // 窗 35 (2026-09-26): a notice can be ABOUT one artifact path (a chip click that had to leave
  // Work — this conversation has no file panel — reports where the file went). `copyPath` is
  // that path, so the row can offer it back as a copy instead of making the person find it.
  // **F-20（2026-09-27）**：`detail` ＝**机器原文**（引擎给的原始报错／异常串）——它**只准出现在
  // 「原始」折叠里**，不许进可见那一行（Owner 口径：机器词只准出现在详情折叠里）。
  | { kind: "notice"; tone: "info" | "warn"; text: string; retriable?: boolean; copyPath?: string; detail?: string };

// -- W-7 T2 delivery result card ----------------------------------------------
// A satellite artifact (mp4/ppt/jpg) delivered back into the conversation as a
// pure-presentation card. `subject_kind` drives the preview affordance
// (video → HTML5, slide → page turn, image → lightbox); the card is
// satellite-neutral (no per-satellite UI). `degraded` marks the "receipt link +
// text" fallback (Owner #2 硬性) — never a field-less full card.
export interface ResultData {
  subject_kind?: "video" | "slide" | "image" | string;
  artifact_path?: string;
  receipt_path?: string;
  report_path?: string;
  gate_result?: string;
  summary: string;
  degraded?: boolean;
  // Deep-dive material (default-collapsed): raw receipt evidence chain.
  receipts?: unknown[];
  raw_receipt?: unknown;
}

// -- ask_user question metadata (OPE-51) --------------------------------------
// An option is a plain string (renders as today's pill) or a rich object: `label` is the answer
// value, `description` renders under it, `recommended` adds the green tag, `preview` is monospace
// text shown in the side pane (≥1 preview switches the card to the two-pane layout).
export type QuestionOption =
  | string
  | { label: string; description?: string; recommended?: boolean; preview?: string };

// One step of a grouped ask_user call (up to 4, rendered as a stepper). The answer map is keyed
// by `header` (falling back to `question`).
export interface GroupedQuestion {
  question: string;
  header?: string;
  options?: QuestionOption[];
  allow_text?: boolean;
  multi?: boolean;
}
