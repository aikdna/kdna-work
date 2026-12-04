import { useEffect, useId, useRef, useState } from "react";
import { summarizeToolActions, toolPresentation } from "../toolPresentation";
import { useTranslation } from "react-i18next";
import type { PersonalMemorySaveResult } from "../api";
import {
  artifactReplyIdOf,
  type ApprovalDecision,
  type Item,
  type PersonalContextTrace,
  type ReadTrace,
  type TurnKdna,
} from "../types";
import { type HumanLine } from "../humanize";
import { ArtifactChip, Markdown, visibleArtifactPaths } from "./Markdown";
import { ConnectorMessageCard } from "./ConnectorMessageCard";
import { ResultCard } from "./ResultCard";
import { Icon } from "./Icon";
import { BrandMark } from "./BrandMark";
import { formatDuration } from "./TurnProgress";
import { assistantActivity, type AssistantPending } from "./AssistantActivity";
import { useKdnaDeclaredScope } from "../useKdnaDeclaredScope";

// Long user pastes swallow the transcript (owner ask 2026-07-30): clamp past a generous
// threshold with a more…/less… toggle. Normal typed messages never see the control; the
// full text still drives copy (BubbleMeta) and is what the model received.
const USER_CLAMP_CHARS = 1200;

/**
 * **F-09（Owner 2026-09-27）· 派单消息的机器载荷不许原样上屏**。
 *
 * 派单提示词（`coworker/server/manager.py:6981`）的第一行是一句**样板话**，紧跟**一坨 JSON**
 * （`project_id` / `permissions` / `charter` …），最后才是 `任务：` 加那件活的说明。这里把它拆成两半：
 * **可见的一行＝人话**（`任务：` 加那件活自己的说明——那个标签是提示词自己的字，不是新词条），
 * **原始载荷进折叠**（折叠标题复用既有词条 `projectDetail.instructions`「完整任务说明」）。
 * 只认**派单提示词自己的开头**；别的用户消息一个字不动。
 */
function dispatchPromptOf(text: string): { visible: string; raw: string } | null {
  if (!text.startsWith("完成以下项目任务。")) return null;
  const marker = "\n任务：\n";
  const at = text.indexOf(marker);
  const tail = at >= 0 ? text.slice(at + marker.length).trim() : "";
  return { visible: `任务：${tail}`, raw: text };
}

function ClampedUserText({ text }: { text: string }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  if (text.length <= USER_CLAMP_CHARS) return <>{text}</>;
  return (
    <>
      {open ? text : text.slice(0, USER_CLAMP_CHARS).trimEnd() + "…"}
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="block ml-auto mt-1.5 text-[12.5px] font-medium opacity-75 hover:opacity-100"
      >
        {open ? t("transcript.less") : t("transcript.more")}
      </button>
    </>
  );
}

// Hover affordances for a message bubble (FB-005): copy the raw text + the message's time.
// Lives in a ZERO-HEIGHT strip under the bubble (absolute, inside the transcript's 20px gap)
// so revealing it on group-hover never shifts the layout. `ts` is unix seconds — canonical
// messages carry it, pre-stamp history doesn't, so the time simply omits itself when absent.
// Phase 2: user bubbles also get a "记住这条" affordance (per-message save switch) when an
// `onRemember` callback is provided — one click saves the message as a personal-memory axiom.
function BubbleMeta({
  text,
  ts,
  align,
  onRemember,
  onDistillJudgment,
  onQuote,
  alwaysVisible,
  sessionId,
}: {
  text: string;
  ts?: number;
  align: "left" | "right";
  onRemember?: (text: string) => Promise<PersonalMemorySaveResult>;
  onDistillJudgment?: () => void;
  // Step 5 (D15): the answer's action bar stands in the open (WorkBuddy's does) instead of
  // waiting for a hover. The user's own bubble keeps the hover strip — it is the answer that
  // people come back to act on.
  onQuote?: (text: string) => void;
  alwaysVisible?: boolean;
  sessionId?: string;
}) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState(false);
  const [rememberState, setRememberState] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const [rememberError, setRememberError] = useState("");
  const rememberGeneration = useRef(0);
  const rememberLock = useRef(false);
  const rememberTimer = useRef<number>();
  const rememberErrorId = useId();
  useEffect(() => {
    rememberGeneration.current += 1;
    rememberLock.current = false;
    setRememberState("idle");
    setRememberError("");
    return () => {
      rememberGeneration.current += 1;
      window.clearTimeout(rememberTimer.current);
    };
  }, [text, sessionId]);
  const when = typeof ts === "number" ? new Date(ts * 1000) : null;
  const copy = () => {
    // "Copied" only after the write actually lands — WebKit can reject outside a
    // trusted gesture, and claiming success on a silent no-op would gaslight the user.
    navigator.clipboard
      ?.writeText(text)
      .then(() => {
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1200);
      })
      .catch(() => {});
  };
  const remember = async () => {
    if (!onRemember || rememberLock.current) return;
    const generation = rememberGeneration.current;
    rememberLock.current = true;
    window.clearTimeout(rememberTimer.current);
    setRememberState("saving");
    setRememberError("");
    try {
      const result = await onRemember(text);
      if (generation !== rememberGeneration.current) return;
      if (result?.ok !== true || (result.saved !== true && result.already_present !== true)) {
        throw new Error(result?.error || t("transcript.rememberUnconfirmed"));
      }
      setRememberState("saved");
      rememberTimer.current = window.setTimeout(() => {
        if (generation === rememberGeneration.current) setRememberState("idle");
      }, 1500);
    } catch (error) {
      if (generation !== rememberGeneration.current) return;
      setRememberState("error");
      setRememberError(t("transcript.rememberFailed", {
        error: error instanceof Error ? error.message : t("transcript.rememberUnconfirmed"),
      }));
    } finally {
      if (generation === rememberGeneration.current) rememberLock.current = false;
    }
  };
  return (
    <div className={"relative select-none " + (rememberError ? "w-full pb-1 pt-6" : "h-0")}>
      <div
        className={
          // **F-21（第 39 回合）**：这一行是 hover 才出的**动作行**（复制／记住／引用）⇒ 元信息 ⇒
          // 取唯一的更小档 `text-micro`（11px），不再是裸 px 的 10.5。
          "absolute top-1 flex items-center gap-1.5 text-micro leading-none text-faint whitespace-nowrap transition-opacity " +
          (alwaysVisible || rememberState !== "idle" ? "opacity-100 " : "opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 ") +
          (align === "right" ? "right-0" : "left-0")
        }
      >
        <button
          className="flex items-center cursor-pointer hover:text-muted"
          data-testid="bubble-copy"
          title={t("transcript.copyMessage")}
          onClick={copy}
        >
          {copied ? t("transcript.copied") : <Icon name="copy" size={11} />}
        </button>
        {onRemember && (
          <button
            className="flex items-center cursor-pointer hover:text-muted"
            data-testid="bubble-remember"
            title={t("transcript.rememberThis")}
            onClick={() => void remember()}
            disabled={rememberState === "saving"}
            aria-busy={rememberState === "saving"}
            aria-describedby={rememberError ? rememberErrorId : undefined}
            aria-live="polite"
          >
            {t(rememberState === "saving" ? "transcript.rememberSaving" : rememberState === "saved" ? "transcript.remembered" : "transcript.remember")}
          </button>
        )}
        {onDistillJudgment && (
          <button
            type="button"
            className="flex items-center gap-1 cursor-pointer hover:text-muted"
            data-testid="bubble-distill-judgment"
            title={t("transcript.distillJudgmentHint")}
            onClick={onDistillJudgment}
          >
            <Icon name="diamond" size={10} />
            {t("transcript.distillJudgment")}
          </button>
        )}
        {onQuote && (
          <button
            className="flex items-center gap-1 cursor-pointer hover:text-muted"
            data-testid="bubble-quote"
            title={t("transcript.quoteHint")}
            onClick={() => onQuote(text)}
          >
            <Icon name="quote" size={11} />
            {t("transcript.quote")}
          </button>
        )}
        {when && (
          <span data-testid="bubble-ts" title={when.toLocaleString()}>
            {when.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}
          </span>
        )}
      </div>
      {rememberError && <p id={rememberErrorId} role="alert" className="whitespace-normal break-words text-caption text-warnInk">{rememberError}</p>}
    </div>
  );
}

// Reasoning-model thinking text (model-layer roadmap item 4): a quiet disclosure —
// collapsed by default, the trace one click away. `live` = still streaming (pulsing label);
// App renders that variant above the transcript, this one rides a finalized assistant item.
export function ThinkingBlock({ text, live }: { text: string; live?: boolean }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  return (
    <div className="thinking">
      <button
        className="thinking-head"
        onClick={() => setOpen((v) => !v)}
        data-testid="thinking-toggle"
      >
        <Icon name="chevronDown" size={12} className={"thinking-caret" + (open ? " open" : "")} />
        {live && <BrandMark size={12} mode="working" className="thinking-mark" />}
        <span>
          {live ? t("transcript.thinking") : t("transcript.thoughtProcess")}
        </span>
      </button>
      {open && (
        <div className="thinking-body" data-testid="thinking-body">
          {text}
        </div>
      )}
    </div>
  );
}

type ToolItem = Extract<Item, { kind: "tool" }>;
type ApprovalItem = Extract<Item, { kind: "approval" }>;
type AssistantItem = Extract<Item, { kind: "assistant" }>;
type TurnItem = ToolItem | ApprovalItem | AssistantItem;

// Narration stays in reading order. Assistant turns keep their decisions and tool work
// together, while older presentations can pair a decision with its executed tool.
type TurnRow =
  | { type: "step"; tool: ToolItem; approval?: ApprovalItem }
  | { type: "ask"; approval: ApprovalItem };

function buildRows(items: TurnItem[], pairApprovals: boolean): TurnRow[] {
  const tools = items.filter((item): item is ToolItem => item.kind === "tool");
  const paired = new Map<ToolItem, ApprovalItem>();
  for (const item of items) {
    if (!pairApprovals || item.kind !== "approval" || !item.toolCallId || item.resolved === "deny") continue;
    const tool = tools.find(tool => tool.id === item.toolCallId && tool.name === item.name);
    if (tool && !paired.has(tool)) paired.set(tool, item);
  }
  return items.flatMap((item): TurnRow[] => {
    if (item.kind === "tool") return [{ type: "step", tool: item, approval: paired.get(item) }];
    if (item.kind === "approval" && ![...paired.values()].includes(item)) return [{ type: "ask", approval: item }];
    return [];
  });
}

function ApprovalChip({ resolved }: { resolved: ApprovalDecision | undefined }) {
  const { t } = useTranslation();
  if (resolved === "deny")
    return <span className="text-micro px-1.5 rounded-full bg-dangerSoft text-danger shrink-0">{t("transcript.declinedChip")}</span>;
  return (
    <span
      className="text-micro px-1.5 rounded-full bg-okSoft text-ok shrink-0"
      title={resolved ? t("transcript.approvedDetailTitle", {
        detail: resolved === "project_scope" ? t("approval.projectScope") : resolved.replace(/_/g, " "),
      }) : t("transcript.approvedTitle")}
    >
      {t("transcript.approvedChip")}
    </span>
  );
}

function LineText({ line }: { line: HumanLine }) {
  return (
    <span className="min-w-0 text-[13px] leading-relaxed">
      <span className="text-muted">{line.pre}</span>
      {line.obj && <span className="text-ink">{line.obj}</span>}
      {line.post && <span className="text-muted">{line.post}</span>}
    </span>
  );
}

// 门⑥ (`assistant-routing`) · `followup-deliverable-accessible` fail (2026-09-26): the turn
// really wrote three files (讲义／练习册／维护说明) and the conversation showed no door to any of
// them — because the only chip producer was the model's own markdown link. A file this turn
// wrote is a fact of the turn, so the row that wrote it offers the door itself, through the
// SAME plumbing the markdown chip uses (`ArtifactChip` → OPEN_ARTIFACT_EVENT → RightRail, which
// already falls back to handing the file to the system when the rail isn't hosted, WF-27).
// The tool list mirrors the engine's own "which tools write files" set
// (`coworker/recovery.py:316-319 SNAPSHOT_WRITE_TOOLS`) so the two cannot drift apart.
const WRITES_FILES = new Set([
  "write_file",
  "replace_in_file",
  "apply_patch",
  "apply_unified_diff",
]);

function writtenPaths(tool: ToolItem): string[] {
  const args: any = tool.args || {};
  if (tool.name === "write_file" || tool.name === "replace_in_file") {
    return typeof args.path === "string" && args.path.trim() ? [args.path] : [];
  }
  if (tool.name === "apply_patch") {
    const patch = typeof args.patch === "string" ? args.patch : "";
    // Update/Add only: a `*** Delete File:` has nothing left to open — the engine still
    // snapshots it (same regexes, different question), but a chip pointing at a deleted path
    // would only produce a dead click.
    return [...new Set([...patch.matchAll(/^\*\*\* (?:Update|Add) File: (.+?)\s*$/gm)].map((m) => m[1]))];
  }
  if (tool.name === "apply_unified_diff") {
    const diff = typeof args.diff === "string" ? args.diff : "";
    const paths = [...diff.matchAll(/^\+\+\+\s+(.+?)\s*$/gm)]
      .map((m) => m[1].replace(/^[ab]\//, ""))
      .filter((p) => p && p !== "/dev/null");
    return [...new Set(paths)];
  }
  return [];
}

function toolArtifactPaths(tool: ToolItem, replyId?: string | null): string[] {
  if (tool.status !== "ok") return [];
  return (replyId ? tool.artifactPaths : undefined)
    ?? (WRITES_FILES.has(tool.name) ? writtenPaths(tool) : []);
}

function OperationDetails({ name, args, preview, action }: { name: string; args: unknown; preview?: string; action: string }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const id = useId();
  // A long write/patch must not consume the result's space, especially its failure reason.
  const limit = 8000;
  const bounded = (value: string) => `${value.slice(0, limit)}${value.length > limit ? `\n… ${t("transcript.detailsTruncated")}` : ""}`;
  const text = open ? `${name}\n${bounded(JSON.stringify(args ?? {}, null, 2) ?? "")}${preview ? `\n→ ${bounded(preview)}` : ""}` : "";
  return <>
    <button type="button" className="operation-details-toggle" aria-expanded={open} aria-controls={id}
      aria-label={t(open ? "transcript.hideDetailControl" : "transcript.detailControl", { action })}
      onClick={() => setOpen(value => !value)}>{t("transcript.detailLabel")}</button>
    {open && <pre id={id} className="operation-details">{text}</pre>}
  </>;
}

function StepRow({ tool, approval, replySessionId, onOpenBrowser }: {
  tool: ToolItem; approval?: ApprovalItem; replySessionId?: string; onOpenBrowser?: () => void;
}) {
  const { t } = useTranslation();
  const presentation = toolPresentation(tool.name, tool.args, tool.status, tool.phase);
  const running = presentation.state === "running";
  const warning = !["completed", "running", "proposed"].includes(presentation.state);
  const isBrowserTool = tool.name.startsWith("browser_");
  const replyId = artifactReplyIdOf(tool.artifactReplyId);
  const artifactReply = replySessionId ? { sessionId: replySessionId, replyId: replyId ?? null } : undefined;
  const files = toolArtifactPaths(tool, artifactReply?.replyId);
  return <div className="operation-row" data-testid="turn-step">
    <span className={"operation-state " + (warning ? "text-danger" : running ? "text-accent" : "text-faint")}>
      {running ? <span className="spinner" data-testid="step-running" /> : <span aria-hidden="true">{presentation.state === "completed" ? "✓" : "·"}</span>}
    </span>
    <div className="operation-content">
      <LineText line={presentation.action} />
      <span className={"operation-status " + (warning ? "text-danger" : "text-faint")}>{presentation.stateLabel}</span>
      {approval && <ApprovalChip resolved={approval.resolved} />}
      {files.map(path => <ArtifactChip key={path} path={path} title={path.split("/").pop() || path} artifactReply={artifactReply} />)}
      {isBrowserTool && onOpenBrowser && (
        <button
          type="button"
          className="text-caption text-accent hover:underline ml-1.5"
          data-testid="step-open-browser"
          onClick={onOpenBrowser}
        >
          {t("rail.viewInBrowser")}
        </button>
      )}
      {!!tool.standingRule && <span className="text-micro px-1.5 rounded-full bg-tealSoft text-tealInk" data-testid="tool-standing-rule"
        title={t("transcript.standingRuleTitle", {rule:tool.standingRule})}>{t("transcript.autoAllowed")}</span>}
      {!!tool.hidden && <span className="text-micro text-warnInk" data-testid="tool-hidden-count"
        title={t("transcript.hiddenTitle")}>{t("transcript.hiddenCount", {count:tool.hidden})}</span>}
    </div>
    <OperationDetails name={tool.name} args={tool.args} preview={tool.preview} action={presentation.text} />
  </div>;
}

function AskRow({ approval }: { approval: ApprovalItem }) {
  const presentation = toolPresentation(approval.name, approval.args);
  return <div className="operation-row" data-testid="turn-ask">
    <span className="operation-state text-faint">·</span>
    <div className="operation-content"><LineText line={presentation.action} /><ApprovalChip resolved={approval.resolved} /></div>
    <OperationDetails name={approval.name} args={approval.args} action={presentation.text} />
  </div>;
}

const toolArtifactKey = (replyId: string, path: string) => JSON.stringify([replyId, path]);

function TurnGroup({items, replySessionId, showCollapsedArtifacts, linkedWrites, onOpenBrowser, singleActivity, showRecordSteps, liveLabel}: {
  items: TurnItem[];
  replySessionId?: string;
  showCollapsedArtifacts: boolean;
  linkedWrites?: ReadonlySet<string>;
  onOpenBrowser?: () => void;
  singleActivity?: boolean;
  showRecordSteps?: boolean;
  liveLabel?: string;
}) {
  const {t} = useTranslation();
  const rows = buildRows(items, !singleActivity);
  const tools = items.filter((item): item is ToolItem => item.kind === "tool");
  const [open, setOpen] = useState(false);
  // Only server-bound deliveries earn a shortcut. The open group owns the normal tool-row chip.
  const collapsedArtifacts = new Map<string, {path: string; replyId: string}>();
  if (showCollapsedArtifacts && replySessionId) {
    for (const tool of tools) {
      const replyId = artifactReplyIdOf(tool.artifactReplyId);
      if (!replyId) continue;
      for (const path of toolArtifactPaths(tool, replyId)) {
        const key = toolArtifactKey(replyId, path);
        if (!linkedWrites?.has(key)) collapsedArtifacts.set(key, {path, replyId});
      }
    }
  }
  const summary = summarizeToolActions(tools.length ? tools : items.filter((item): item is ApprovalItem => item.kind === "approval"));
  const states = tools.map(tool => toolPresentation(tool.name, tool.args, tool.status, tool.phase));
  const active = states.find(state => state.state === "running");
  const warnings = [...new Map(states.filter(state => !["completed","running","proposed"].includes(state.state)).map(state => [state.state, state.stateLabel])).values()];
  const proposed = states.some(state => state.state === "proposed");
  const declined = items.filter(item => item.kind === "approval" && item.resolved === "deny").length;
  const hiddenTotal = tools.reduce((total, tool) => total + (tool.hidden || 0), 0);
  const hasBrowser = tools.some(tool => tool.name.startsWith("browser_"));
  const steps = <div className="stepgroup-body">{rows.map((row,i) => row.type === "step"
    ? <StepRow tool={row.tool} approval={row.approval} replySessionId={replySessionId} onOpenBrowser={onOpenBrowser} key={row.tool.id || i} />
    : <AskRow approval={row.approval} key={`approval-${i}`} />)}</div>;
  if (showRecordSteps) return steps;
  const disclosure = <details className={"stepgroup" + (singleActivity ? " stepgroup-assistant" : "") + (collapsedArtifacts.size && open ? " w-full" : "")}
    data-testid={singleActivity ? "assistant-turn-activity" : undefined} open={open}>
    <summary className="stepgroup-head" onClick={event => {event.preventDefault();setOpen(value => !value);}}>
      <Icon name="chevronRight" size={12} className={"stepgroup-chevron" + (open ? " open" : "")} />
      {singleActivity ? <span className="stepgroup-title" role="status">
        {liveLabel || t("assistantDesk.turnProcess")}
        {!liveLabel && <span className="stepgroup-count"> · {t("transcript.steps", {count:rows.length})}</span>}
      </span> : <>
        <span className="stepgroup-title">{summary.text}<span className="stepgroup-count"> · {t("transcript.steps", {count:rows.length})}</span></span>
        {active && <span className="stepgroup-current" data-testid="turn-live-line"><span className="spinner" />{active.text}</span>}
        {!active && proposed && <span className="text-faint">{t("toolPresentation.proposed")}</span>}
      </>}
      {!liveLabel && warnings.map(label => <span className="text-danger" key={label}>{label}</span>)}
      {declined > 0 && <span className="text-danger" data-testid="stepgroup-declined">{t("transcript.declinedCount",{count:declined})}</span>}
      {hiddenTotal > 0 && <span className="text-warnInk" data-testid="stepgroup-hidden">{t("transcript.hiddenByFilters",{count:hiddenTotal})}</span>}
      {hasBrowser && onOpenBrowser && (
        <button
          type="button"
          className="text-caption text-accent hover:underline ml-auto shrink-0"
          data-testid="turn-open-browser"
          onClick={event => { event.preventDefault(); event.stopPropagation(); onOpenBrowser(); }}
        >
          {t("rail.viewInBrowser")}
        </button>
      )}
    </summary>
    {open && steps}
  </details>;
  if (!singleActivity && (!replySessionId || !collapsedArtifacts.size)) return disclosure;
  return <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
    {disclosure}
    {replySessionId && !open && [...collapsedArtifacts].map(([key, {path, replyId}]) =>
      <ArtifactChip key={key} path={path} title={path.split("/").pop() || path}
        artifactReply={{sessionId: replySessionId, replyId}} />)}
  </div>;
}

interface Props {
  items: Item[];
  onApprove: (decision: ApprovalDecision) => void;
  // The session's live flag. While true, the FINAL run's trailing assistant text is still
  // narration (status), not the answer — promoting it early made each line flash as a full
  // ASSISTANT bubble and then vanish into the group when the next tool call arrived
  // (owner report 2026-07-13). The answer bubble appears once, when the turn ends.
  running?: boolean;
  activity?: { pending?: AssistantPending; compacting: boolean; streaming: boolean };
  projectRecord?: boolean;
  // Sub-threshold streamed text (streamGate mode "quiet") — handed to the live turn group.
  streamingText?: string;
  // Re-run the failed turn (no new user message). Offered only on a retriable notice that
  // is the transcript tail of an idle session — anywhere else the error is history.
  onRetry?: () => void;
  // Phase 2: user-initiated "记住这条" — save a user message as a personal-memory axiom.
  onRemember?: (text: string) => Promise<PersonalMemorySaveResult>;
  // K14 feedback-to-judgment loop: user-initiated action opening the draft proposal sheet
  // (never auto-saves; requires explicit confirmation inside the sheet).
  onDistillJudgment?: (payload: { text: string; turnIndex: number; ts?: number }) => void;
  // Step 5 (D15): quote-an-answer → the composer's prefill channel (App's prefillComposer).
  // Nothing new is invented here: it is the same "put text in the input box" door the KDNA
  // panel and the starter chips already use.
  onQuote?: (text: string) => void;
  // The turn that just finished, in ms (App's own clock). It rides the identity row of the
  // LAST answer — the inline progress line used to float this number in the middle of the
  // column, where it belonged to nothing.
  lastTurnMs?: number | null;
  // Open the judgment recorded for this answer, including its version.
  onOpenJudgment?: (judgment: TurnKdna) => void;
  // Wave E · Pillar E1: lightweight per-turn attribution correction → opens FeedbackToJudgmentSheet
  // prefilled with this turn's actual judgment asset / version / judgment id.
  onCorrectJudgment?: (payload: { kdna: TurnKdna; text: string; turnIndex: number }) => void;
  // Wave E · Pillar E3: per-turn file checkpoints (1-based turn index → checkpoint summary) and
  // handler to jump straight to the right-rail Review diff & restore view for that turn.
  checkpointsByTurn?: Record<number, { turn_checkpoint_id: string; file_count: number; restorable?: boolean }>;
  onCompareChanges?: (checkpointId: string) => void;
  /** Jump directly to the right-rail Browser pane when a browser tool runs. */
  onOpenBrowser?: () => void;
  // W-7 T2: the session id, threaded through to ResultCard so its previews can
  // resolve the range-request streaming endpoint (artifacts are session-scoped).
  sessionId?: string;
  replyArtifacts?: boolean;
  // Step 12 (D22): the transcript item the history popover just jumped to. The user bubble at
  // that index wears a short-lived highlight so the eye lands where the scroll stopped — the
  // scroll alone leaves the reader searching for what moved.
  flashItem?: number | null;
  liveReadTrace?: ReadTrace | null;
  livePersonalContextTrace?: PersonalContextTrace | null;
  onOpenCitation?: (target: {
    assetId: string;
    version?: string;
    judgmentId?: string | null;
    title?: string;
  }) => void;
  onOpenSoulTopic?: (topicId?: string | null) => void;
  soulMuted?: boolean;
  onToggleSoulMuted?: () => void;
}

function PersonalContextPills({
  trace,
  onOpenSoulTopic,
  soulMuted = false,
  onToggleSoulMuted,
}: {
  trace?: PersonalContextTrace | null;
  onOpenSoulTopic?: (topicId?: string | null) => void;
  soulMuted?: boolean;
  onToggleSoulMuted?: () => void;
}) {
  const { t } = useTranslation();
  const [soulOpen, setSoulOpen] = useState(false);
  if (!trace) return null;
  const soulTopics = trace.soul_topics ?? [];
  const soulCount = trace.soul_topic_count > 0 ? trace.soul_topic_count : soulTopics.length;
  const showMemory = trace.memory_count > 0;
  const showSoul = trace.soul_active || soulCount > 0;
  const showEphemeral = trace.ephemeral;
  if (!showMemory && !showSoul && !showEphemeral) return null;
  return (
    <div className="personal-context-wrap">
      <div className="personal-context-pills" data-testid="personal-context-trace">
        {showEphemeral && (
          <span className="personal-context-pill ephemeral" data-testid="trace-pill-ephemeral">
            {t("turnAttribution.ephemeralPill")}
          </span>
        )}
        {showMemory && (
          <span className="personal-context-pill memory" data-testid="trace-pill-memory">
            {t("turnAttribution.memoryPill", { count: trace.memory_count })}
          </span>
        )}
        {showSoul && (
          <button
            type="button"
            className="personal-context-pill soul is-clickable"
            data-testid="trace-pill-soul"
            aria-expanded={soulOpen}
            onClick={(event) => {
              event.stopPropagation();
              setSoulOpen((prev) => !prev);
            }}
          >
            <Icon name="shield" size={11} />
            <span>
              {soulCount > 0
                ? t("turnAttribution.soulPillCount", { count: soulCount })
                : t("turnAttribution.soulPill")}
            </span>
          </button>
        )}
      </div>

      {showSoul && soulOpen && (
        <div
          className="soul-attribution-popover"
          role="region"
          aria-label={t("turnAttribution.soulPopoverTitle")}
          data-testid="soul-attribution-popover"
          onClick={(event) => event.stopPropagation()}
        >
          <div className="soul-attribution-popover-head">
            <strong>{t("turnAttribution.soulPopoverTitle")}</strong>
            <button
              type="button"
              className="soul-attribution-close"
              aria-label={t("common.close")}
              onClick={() => setSoulOpen(false)}
            >
              <Icon name="x" size={12} />
            </button>
          </div>

          {soulTopics.length > 0 ? (
            <ul className="soul-attribution-list">
              {soulTopics.map((topic) => (
                <li
                  key={topic.topic_id}
                  className="soul-attribution-item"
                  data-testid="soul-attribution-topic"
                  data-topic-id={topic.topic_id}
                >
                  <div className="soul-attribution-item-copy">
                    <div className="soul-attribution-item-head">
                      <span className="soul-attribution-topic-title">{topic.title}</span>
                      {typeof topic.judgment_count === "number" && topic.judgment_count > 0 && (
                        <span className="soul-attribution-topic-count">
                          {t("turnAttribution.soulJudgmentCount", { count: topic.judgment_count })}
                        </span>
                      )}
                    </div>
                    {topic.summary && (
                      <p className="soul-attribution-topic-summary">{topic.summary}</p>
                    )}
                  </div>
                  <button
                    type="button"
                    className="soul-attribution-link"
                    data-testid="soul-attribution-view-topic"
                    onClick={() => {
                      setSoulOpen(false);
                      onOpenSoulTopic?.(topic.topic_id);
                    }}
                  >
                    {t("turnAttribution.soulViewTopic")}
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <div className="soul-attribution-fallback">
              <span>
                {soulCount > 0
                  ? t("turnAttribution.soulPopoverFallbackCount", { count: soulCount })
                  : t("turnAttribution.soulPopoverFallback")}
              </span>
              <button
                type="button"
                className="soul-attribution-link"
                data-testid="soul-attribution-view-topic"
                onClick={() => {
                  setSoulOpen(false);
                  onOpenSoulTopic?.(null);
                }}
              >
                {t("turnAttribution.soulViewTopic")}
              </button>
            </div>
          )}

          {onToggleSoulMuted && (
            <div className="soul-attribution-popover-footer">
              <button
                type="button"
                className="soul-attribution-mute-btn"
                data-testid="soul-attribution-mute-session"
                onClick={() => {
                  onToggleSoulMuted();
                  setSoulOpen(false);
                }}
              >
                {soulMuted
                  ? t("turnAttribution.soulUnmuteSession")
                  : t("turnAttribution.soulMuteSession")}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function readTraceModeLabel(mode: ReadTrace["mode"], t: (key: string) => string): string {
  switch (mode) {
    case "auto":
      return t("turnAttribution.readTraceModeAuto");
    case "custom":
      return t("turnAttribution.readTraceModeCustom");
    case "none":
      return t("turnAttribution.readTraceModeNone");
    case "legacy":
      return t("turnAttribution.readTraceModeLegacy");
    default:
      return mode;
  }
}

function ReadTraceDisclosure({
  trace,
  streaming = false,
  onOpenCitation,
}: {
  trace?: ReadTrace | null;
  streaming?: boolean;
  onOpenCitation?: Props["onOpenCitation"];
}) {
  const { t } = useTranslation();
  if (!trace) return null;
  const assets = trace.assets || [];
  if (!streaming && assets.length === 0) return null;
  const totalJudgments = assets.reduce(
    (sum, a) => sum + Math.max(a.read_judgment_ids.length, a.cited_judgment_ids.length),
    0,
  );
  const totalUnverified = assets.reduce((sum, a) => sum + (a.unverified_citation_count || 0), 0);
  const totalTruncated = assets.reduce((sum, a) => sum + (a.truncated_total || 0), 0);
  return (
    <details
      className="read-trace-disclosure"
      data-testid="turn-read-trace"
      data-streaming={streaming ? "true" : undefined}
    >
      <summary className="read-trace-summary">
        <Icon name="diamond" size={11} />
        <span className="read-trace-mode">{readTraceModeLabel(trace.mode, t)}</span>
        <span className="read-trace-summary-text">
          {streaming && assets.length === 0
            ? t("turnAttribution.readTraceStreaming")
            : t("turnAttribution.readTraceToggle", {
                assets: assets.length,
                judgments: totalJudgments,
              })}
        </span>
        {totalUnverified > 0 && (
          <span className="read-trace-flag warn" data-testid="read-trace-unverified-flag">
            !
          </span>
        )}
      </summary>
      <div className="read-trace-body">
        {assets.map((asset) => {
          const title = asset.title || asset.asset_id;
          const firstTargetId = asset.cited_judgment_ids[0] ?? asset.read_judgment_ids[0] ?? null;
          return (
            <div
              key={`${asset.asset_id}@${asset.asset_version}`}
              className="read-trace-asset"
              data-testid="read-trace-asset"
            >
              <div className="read-trace-asset-head">
                <button
                  type="button"
                  className="read-trace-asset-title"
                  onClick={() =>
                    onOpenCitation?.({
                      assetId: asset.asset_id,
                      version: asset.asset_version,
                      judgmentId: firstTargetId,
                      title,
                    })
                  }
                >
                  <span>{title}</span>
                  {asset.asset_version && (
                    <span className="read-trace-asset-version">v{asset.asset_version}</span>
                  )}
                </button>
                <span className="read-trace-asset-counts">
                  {t("turnAttribution.readTraceReadSummary", {
                    read: asset.read_judgment_ids.length,
                    cited: asset.cited_judgment_ids.length,
                  })}
                </span>
              </div>
              {asset.cited_judgment_ids.length > 0 && (
                <div className="read-trace-citations" data-testid="read-trace-citations">
                  <span className="read-trace-citations-label">
                    {t("turnAttribution.readTraceCitedTitle")}
                  </span>
                  <div className="read-trace-citation-list">
                    {asset.cited_judgment_ids.map((jid) => (
                      <button
                        key={jid}
                        type="button"
                        className="read-trace-citation-card"
                        data-testid="read-trace-citation-card"
                        data-asset-id={asset.asset_id}
                        data-judgment-id={jid}
                        title={t("turnAttribution.readTraceOpenCitation", { id: jid })}
                        onClick={() =>
                          onOpenCitation?.({
                            assetId: asset.asset_id,
                            version: asset.asset_version,
                            judgmentId: jid,
                            title,
                          })
                        }
                      >
                        <span className="read-trace-verified-mark" aria-hidden="true">✓</span>
                        <span>{jid}</span>
                      </button>
                    ))}
                  </div>
                </div>
              )}
              {asset.unverified_citation_count > 0 && (
                <div className="read-trace-warn" role="status" data-testid="read-trace-unverified-warn">
                  {t("turnAttribution.readTraceUnverifiedWarn", {
                    count: asset.unverified_citation_count,
                  })}
                </div>
              )}
              {asset.truncated_total > 0 && (
                <div className="read-trace-note" data-testid="read-trace-truncated-warn">
                  {t("turnAttribution.readTraceTruncatedWarn", {
                    count: asset.truncated_total,
                  })}
                </div>
              )}
            </div>
          );
        })}
        {assets.length === 0 && totalUnverified === 0 && totalTruncated === 0 && streaming && (
          <div className="read-trace-note">{t("turnAttribution.readTraceStreaming")}</div>
        )}
      </div>
    </details>
  );
}

// ── D7 ① step 7: the judgment chip, plus what the asset declares about itself ──────────────
// The chip states WHICH judgment the turn carried (step 6). Step 7 adds the second half: the
// scope that judgment declares ABOUT ITSELF (`judgment_role` in its own capsule). It is read
// from the asset's bytes — never from a form field, the ledger summary, or a guess of ours —
// and the entry does not exist at all unless the asset really declares something.
//
// Kept as its own component because it resolves per-asset state with a hook, and the transcript
// renders messages in a list (a hook cannot live in the map).
function JudgmentChip({
  kdna,
  onOpen,
}: {
  kdna: TurnKdna;
  onOpen?: Props["onOpenJudgment"];
}) {
  const { t } = useTranslation();
  const title = kdna.title || kdna.asset_id || "";
  // Only the asset's own word: unreadable / silent / mismatched identity → null → nothing below.
  const scope = useKdnaDeclaredScope(kdna.asset_id ?? null, kdna.version ?? null);
  const scopeId = useId();
  if (!title) return null;
  const version = kdna.version ? `v${kdna.version}` : "";
  return (
    <span className="msg-judgment-wrap">
      <button
        type="button"
        className="msg-judgment"
        data-testid="message-kdna"
        title={t("transcript.judgmentHint", { title, version })}
        aria-label={t("transcript.judgmentOpen", { title })}
        // The declaration is the button's DESCRIPTION: a screen reader reads it on focus
        // without it ever becoming part of the chip's visible length.
        aria-describedby={scope ? scopeId : undefined}
        onClick={() => onOpen?.(kdna)}
      >
        <Icon name="diamond" size={11} />
        <span className="msg-judgment-name">{t("transcript.judgmentWho", { title })}</span>
        {kdna.version && <span className="msg-judgment-version">v{kdna.version}</span>}
      </button>
      {scope && (
        <span className="msg-scope" id={scopeId} data-testid="message-kdna-scope">
          <span className="msg-scope-head">
            {t("transcript.judgmentScopeHead", { title })}
          </span>
          <span className="msg-scope-list">
            {scope.acts_as && (
              <span className="msg-scope-row">
                <span className="msg-scope-label">{t("transcript.judgmentScopeActsAs")}</span>
                <span className="msg-scope-text">{scope.acts_as}</span>
              </span>
            )}
            {scope.does_not_act_as && (
              <span className="msg-scope-row">
                <span className="msg-scope-label">{t("transcript.judgmentScopeDoesNot")}</span>
                <span className="msg-scope-text">{scope.does_not_act_as}</span>
              </span>
            )}
            {scope.responsibility && (
              <span className="msg-scope-row">
                <span className="msg-scope-label">{t("transcript.judgmentScopeResponsibility")}</span>
                <span className="msg-scope-text">{scope.responsibility}</span>
              </span>
            )}
          </span>
          <span className="msg-scope-src">{t("transcript.judgmentScopeSource")}</span>
        </span>
      )}
    </span>
  );
}

// The transcript index whose notice gets the Retry button: the tail error notice, looking
// through info notices after it (model switches must not consume the retry — switching
// models and THEN retrying is the intended recovery path). -1 when the tail is anything else.
export function retryAnchor(items: Item[]): number {
  for (let i = items.length - 1; i >= 0; i--) {
    const it = items[i];
    if (it.kind !== "notice") return -1;
    if (it.retriable) return i;
    if (it.tone !== "info") return -1;
  }
  return -1;
}

// 窗 35 (2026-09-26): a notice can be ABOUT one artifact path — the click that had to leave Work
// because this conversation has no file panel reports where the file went. `copyPath` is that
// path; the button gives it back rather than making the person retype it out of the sentence.
// Its own component so the "copied" beat has a state to live in (the notice branch below runs
// inside a map, where hooks are not allowed).
function NoticeRow({
  item,
  running,
  onRetry,
  onRetryAnchor,
}: {
  item: Extract<Item, { kind: "notice" }>;
  running?: boolean;
  onRetry?: () => void;
  onRetryAnchor: boolean;
}) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState(false);
  const copy = () => {
    // "Copied" only after the write actually lands — same rule as the message copy above
    // (WebKit can reject outside a trusted gesture; claiming success on a no-op misleads).
    navigator.clipboard
      ?.writeText(item.copyPath || "")
      .then(() => {
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1200);
      })
      .catch(() => {});
  };
  return (
    <div className={"notice " + (item.tone === "warn" ? "warn" : "")}>
      {item.text}
      {/* **F-20（2026-09-27）**：可见那一行是人话；**机器原文进这个折叠**（默认收起，形状照
          F-09 的 `dispatch-raw`：`<details><summary>` ＋ `<pre>`；summary 复用既有词条
          `transcript.raw`「原始」）。有原文才出折叠——没有原文时**不硬造**一个空壳。 */}
      {item.detail && (
        <details className="notice-raw" data-testid="notice-original">
          <summary>{t("transcript.raw")}</summary>
          <pre className="notice-raw-payload">{item.detail}</pre>
        </details>
      )}
      {item.retriable && !running && onRetry && onRetryAnchor && (
        <button className="btn ml-2" data-testid="notice-retry" onClick={onRetry}>
          {t("state.retry")}
        </button>
      )}
      {item.copyPath && (
        <button
          className="btn ml-2"
          data-testid="notice-copy-path"
          title={item.copyPath}
          onClick={copy}
        >
          {copied ? t("transcript.copied") : t("rail.copyPath")}
        </button>
      )}
    </div>
  );
}

export function Transcript({
  items,
  running,
  activity,
  projectRecord,
  streamingText,
  onRetry,
  onRemember,
  onDistillJudgment,
  onQuote,
  lastTurnMs,
  onOpenJudgment,
  onCorrectJudgment,
  checkpointsByTurn,
  onCompareChanges,
  onOpenBrowser,
  sessionId,
  replyArtifacts,
  flashItem = null,
  liveReadTrace = null,
  livePersonalContextTrace = null,
  onOpenCitation,
  onOpenSoulTopic,
  soulMuted = false,
  onToggleSoulMuted,
}: Props) {
  const { t } = useTranslation();
  const singleActivity = !!activity || !!projectRecord;
  const replySessionId = replyArtifacts ? sessionId : undefined;
  const replyOf = (replyId?: string) => replySessionId ? { sessionId: replySessionId, replyId: replyId ?? null } : undefined;
  // §33 grouping: a turn = the maximal run of assistant/tool/resolved-approval items between
  // breakers (user, connector, notices, plan/dir requests…). Trailing assistant texts are the
  // ANSWER and render as bubbles after the group; interior assistant texts are narration and
  // stay inside. A run with no activity at all is just bubbles (unchanged chat behavior).
  const blocks: Array<{ turn: TurnItem[]; turnIndex: number } | { narration: AssistantItem } | { item: Item; i: number; turnIndex?: number }> = [];
  const linkedWritesByTurn = new Map<number, Set<string>>();
  const activityByTurn = new Map<number, TurnItem[]>();
  let run: TurnItem[] = [];
  let currentTurn = 0;
  let fallbackTurn = 0;
  const turnActivity = () => {
    const existing = activityByTurn.get(currentTurn);
    if (existing) return existing;
    const turn: TurnItem[] = [];
    activityByTurn.set(currentTurn, turn);
    blocks.push({ turn, turnIndex: currentTurn });
    return turn;
  };
  const flush = (live = false) => {
    if (!run.length) return;
    const turn = [...run];
    run = [];
    const answers: AssistantItem[] = [];
    // A live run with tool activity keeps its trailing text inside as the status line;
    // a live run with NO activity is a plain streaming reply — bubbles, as ever.
    const keepTrailing = live && turn.some((it) => it.kind !== "assistant");
    if (!keepTrailing)
      while (turn.length && turn[turn.length - 1].kind === "assistant")
        answers.unshift(turn.pop() as AssistantItem);
    let operations: TurnItem[] = [];
    const flushOperations = () => {
      if (operations.length) {
        if (singleActivity) turnActivity().push(...operations);
        else blocks.push({turn: operations, turnIndex: currentTurn});
      }
      operations = [];
    };
    for (const item of turn) {
      if (item.kind === "assistant") {
        flushOperations();
        if (item.text) blocks.push({narration:item});
      } else operations.push(item);
    }
    flushOperations();
    if (answers.length) {
      const resolvedTurn = currentTurn > 0 ? currentTurn : ++fallbackTurn;
      answers.forEach((a) => blocks.push({ item: a, i: -1, turnIndex: resolvedTurn }));
    }
  };
  items.forEach((item, i) => {
    if (replySessionId && currentTurn > 0 && item.kind === "assistant" && typeof item.text === "string"
        && item.artifactReplyId && item.artifactLinkedWrites?.length) {
      const visiblePaths = visibleArtifactPaths(item.text);
      const writes = linkedWritesByTurn.get(currentTurn) ?? new Set<string>();
      for (const link of item.artifactLinkedWrites) {
        if (visiblePaths.has(link.path)) writes.add(toolArtifactKey(link.tool_reply_id, link.tool_path));
      }
      linkedWritesByTurn.set(currentTurn, writes);
    }
    if (item.kind === "tool" || item.kind === "assistant" || (item.kind === "approval" && item.resolved))
      run.push(item);
    else if (
      // PENDING interactive items render elsewhere (approval/question → composer head) and
      // nothing here — if they broke the run, the trailing narration would flash into an
      // answer bubble exactly while the user is being asked to decide.
      (item.kind === "approval" || item.kind === "dirreq" || item.kind === "planreq" || item.kind === "question") &&
      !item.resolved
    ) {
      return;
    } else {
      flush();
      blocks.push({ item, i });
      if (item.kind === "user" || item.kind === "connector") {
        currentTurn += 1;
        if (singleActivity) turnActivity();
      }
    }
  });
  flush(!!running);
  let liveLabel: string | undefined;
  if (activity && (running || activity.pending)) {
    const { current, proposed } = assistantActivity(items);
    const tool = current || proposed;
    if (activity.pending) {
      const key = activity.pending === "question" ? "answerNeeded" : activity.pending === "planreq"
        ? "planDecisionNeeded" : tool?.name === "delegate_project_task" ? "projectPermissionNeeded" : "permissionNeeded";
      liveLabel = t(`assistantDesk.${key}`);
    } else if (activity.compacting) {
      liveLabel = t("app.compacting");
    } else if (tool) {
      const presentation = toolPresentation(tool.name, tool.args, tool.status, tool.phase);
      liveLabel = `${presentation.stateLabel} · ${presentation.text}`;
    } else {
      liveLabel = t(activity.streaming ? "assistantDesk.replying" : "assistantDesk.preparingNext");
    }
    turnActivity();
  }

  // The answer that carries the finished-turn duration: the last assistant bubble in the
  // transcript (a turn's answer, not one of its interior narration rows).
  const lastAnswerIndex = blocks.reduce(
    (acc, b, i) => ("item" in b && b.item.kind === "assistant" ? i : acc),
    -1,
  );
  // Last answer block index per 1-based turn so per-turn checkpoint actions appear once per turn.
  const lastAnswerByTurn = new Map<number, number>();
  blocks.forEach((b, i) => {
    if ("item" in b && b.item.kind === "assistant" && typeof b.turnIndex === "number") {
      lastAnswerByTurn.set(b.turnIndex, i);
    }
  });
  return (
    <div className="transcript" key={sessionId}>
      {blocks.map((block, bi) => {
        if ("turn" in block) {
          const label = block.turnIndex === currentTurn ? liveLabel : undefined;
          if (!block.turn.length && !label) return null;
          return (
            <TurnGroup
              items={block.turn}
              replySessionId={replySessionId}
              showCollapsedArtifacts={block.turnIndex > 0}
              linkedWrites={linkedWritesByTurn.get(block.turnIndex)}
              onOpenBrowser={onOpenBrowser}
              singleActivity={singleActivity}
              showRecordSteps={projectRecord}
              liveLabel={label}
              key={singleActivity ? `turn-activity-${block.turnIndex}` : bi}
            />
          );
        }
        if ("narration" in block) return <div className="turn-narr" key={bi} data-testid="turn-narration">
          <Markdown text={block.narration.text} artifactReply={replyOf(block.narration.artifactReplyId)} />
        </div>;
        const { item } = block;
        switch (item.kind) {
          case "connector":
            return <ConnectorMessageCard source={item.source} key={bi} />;
          case "result":
            return <ResultCard result={item.result} sessionId={sessionId} key={bi} />;
          case "user": {
            // **F-09**：派单那一类消息＝人话一行 ＋ 原始载荷折叠（别的用户消息原样）。
            const dispatchOf = dispatchPromptOf(item.text || "");
            if (projectRecord && (dispatchOf || block.i === 0)) return (
              <details className="project-role-goal project-record-instructions" key={bi}>
                <summary>{t("projectDetail.instructions")}</summary>
                <p>{dispatchOf?.visible || item.text}</p>
              </details>
            );
            return (
              // Step 12 (D22): the user bubble is a turn's ANCHOR — the history popover jumps
              // here. The index is the item's own position in `items`, carried as data so the
              // jump is a lookup of the node that renders that exact message, never a guess
              // from ordering (a connector card or a notice between turns would break that).
              <div
                className={
                  "group self-end max-w-[78%] flex flex-col items-end" +
                  (block.i === flashItem ? " turn-anchor-flash" : "")
                }
                key={bi}
                data-item-index={block.i}
                data-testid="turn-anchor"
              >
                <div className="bubble-user px-3.5 py-2.5 rounded-[14px_14px_4px_14px] bg-solid text-onSolid text-[14.5px] leading-relaxed whitespace-pre-wrap">
                  {item.attachments && item.attachments.length > 0 && (
                    <div className="bubble-attachments">
                      {item.attachments.map((a, i) =>
                        a.kind === "image" ? (
                          <img key={i} className="msg-img" src={a.data_url} alt={a.name} />
                        ) : (
                          <span key={i} className="msg-file">📄 {a.name}</span>
                        ),
                      )}
                    </div>
                  )}
                  {dispatchOf ? (
                    <>
                      {/* **F-09**：可见的**这一行是人话**（派单提示词自己的 `任务：` ＋ 那件活）…… */}
                      <span data-testid="dispatch-human-line">{dispatchOf.visible}</span>
                      {/* ……**原始载荷进折叠**（默认收起；机器词只准出现在这里面）。 */}
                      <details className="dispatch-raw" data-testid="dispatch-raw">
                        <summary>{t("projectDetail.instructions")}</summary>
                        <pre className="dispatch-raw-payload">{dispatchOf.raw}</pre>
                      </details>
                    </>
                  ) : (
                    <ClampedUserText text={item.text} />
                  )}
                </div>
                {item.delivery==="unconfirmed"&&<div className="msg-when" role="status" data-testid="message-unconfirmed">{t("transcript.deliveryUnconfirmed")}</div>}
                <BubbleMeta
                  text={item.text}
                  ts={item.ts}
                  align="right"
                  onRemember={onRemember}
                  onDistillJudgment={
                    onDistillJudgment && !dispatchOf && item.text.trim()
                      ? () => onDistillJudgment({ text: item.text, turnIndex: block.i, ts: item.ts })
                      : undefined
                  }
                  sessionId={sessionId}
                />
              </div>
            );
          }
          case "assistant": {
            // Thinking-only item (stopped mid-reasoning): just the disclosure, no bubble.
            if (!item.text && item.reasoning)
              return (
                <div key={bi}>
                  <ThinkingBlock text={item.reasoning} />
                </div>
              );
            const hasJudgment = Boolean(item.kdna?.title || item.kdna?.asset_id);
            const completedMs = bi === lastAnswerIndex && typeof lastTurnMs === "number" ? lastTurnMs : null;
            const attrTitle = item.kdna?.title || item.kdna?.asset_id || "";
            const attrCount =
              (item.kdna?.judgment_ids && item.kdna.judgment_ids.length > 0
                ? item.kdna.judgment_ids.length
                : item.kdna?.adopted_count) || 0;
            const turnCheckpoint =
              typeof block.turnIndex === "number" &&
              lastAnswerByTurn.get(block.turnIndex) === bi &&
              checkpointsByTurn
                ? checkpointsByTurn[block.turnIndex]
                : undefined;
            return (
              <div className="group bubble-assistant" key={bi} data-testid="assistant-answer">
                {/* Replies start with their content. Only measured timing or actual judgment
                    attribution earns a context line; no repeated avatar/name or empty spacer. */}
                {(hasJudgment || completedMs !== null) && <div className="msg-context" data-testid="message-context">
                  {hasJudgment && item.kdna && <JudgmentChip kdna={item.kdna} onOpen={onOpenJudgment} />}
                  {completedMs !== null && (
                    <span
                      className="msg-when"
                      data-testid="message-completed"
                      title={t("transcript.completedInHint", { time: formatDuration(completedMs) })}
                    >
                      {t("transcript.completedIn", { time: formatDuration(completedMs) })}
                    </span>
                  )}
                </div>}
                {item.reasoning && <ThinkingBlock text={item.reasoning} />}
                <PersonalContextPills
                  trace={item.personalContextTrace}
                  onOpenSoulTopic={onOpenSoulTopic}
                  soulMuted={soulMuted}
                  onToggleSoulMuted={onToggleSoulMuted}
                />
                <Markdown text={item.text} artifactReply={replyOf(item.artifactReplyId)} />
                <ReadTraceDisclosure
                  trace={item.readTrace}
                  onOpenCitation={onOpenCitation}
                />
                {hasJudgment && item.kdna && (
                  <div
                    className="turn-attribution-bar"
                    data-testid="turn-attribution-bar"
                    aria-label={t("turnAttribution.aria")}
                  >
                    <button
                      type="button"
                      className="turn-attribution-link"
                      data-testid="turn-attribution-open"
                      title={t("turnAttribution.openHint", { title: attrTitle })}
                      onClick={() => onOpenJudgment?.(item.kdna!)}
                    >
                      <Icon name="diamond" size={11} />
                      <span className="turn-attribution-title">
                        {t("turnAttribution.basedOn", { title: attrTitle })}
                      </span>
                      {item.kdna.version && (
                        <span className="turn-attribution-meta">v{item.kdna.version}</span>
                      )}
                      {attrCount > 0 && (
                        <span className="turn-attribution-meta">
                          · {t("turnAttribution.itemCount", { count: attrCount })}
                        </span>
                      )}
                    </button>
                    {onCorrectJudgment && (
                      <button
                        type="button"
                        className="turn-attribution-correct"
                        data-testid="turn-attribution-correct"
                        title={t("turnAttribution.correctHint")}
                        onClick={() =>
                          onCorrectJudgment({
                            kdna: item.kdna!,
                            text: item.text,
                            turnIndex: block.turnIndex ?? 1,
                          })
                        }
                      >
                        {t("turnAttribution.correct")}
                      </button>
                    )}
                  </div>
                )}
                {turnCheckpoint && turnCheckpoint.file_count > 0 && onCompareChanges && (
                  <div className="turn-changes-bar" data-testid="turn-changes-bar">
                    <button
                      type="button"
                      className="turn-changes-link"
                      data-testid="turn-changes-compare"
                      onClick={() => onCompareChanges(turnCheckpoint.turn_checkpoint_id)}
                    >
                      {t("turnChanges.inlineCompare", { count: turnCheckpoint.file_count })}
                    </button>
                    {turnCheckpoint.restorable !== false && (
                      <>
                        <span className="turn-changes-sep" aria-hidden="true">·</span>
                        <button
                          type="button"
                          className="turn-changes-link"
                          data-testid="turn-changes-restore"
                          onClick={() => onCompareChanges(turnCheckpoint.turn_checkpoint_id)}
                        >
                          {t("turnChanges.inlineRestore")}
                        </button>
                      </>
                    )}
                  </div>
                )}
                <BubbleMeta text={item.text} ts={item.ts} align="left" alwaysVisible onQuote={onQuote} />
              </div>
            );
          }
          case "dirreq":
            if (!item.resolved) return null;
            return (
              <div className="approval-inline" key={bi}>
                <span className={"status " + (item.resolved === "granted" ? "ok" : "denied")}>
                  {item.resolved === "granted" ? "✓" : "✕"}
                </span>
                <span>{item.resolved === "granted" ? t("access.grantedFolder") : t("access.declinedFolder")}</span>
                {item.path && <span className="dim">{item.path}</span>}
              </div>
            );
          case "planreq":
            if (!item.resolved) return null; // pending plan renders in the composer head
            return (
              <div className="bubble-assistant" key={bi}>
                <div className="who">{t("plan.who")}</div>
                <Markdown text={item.plan} />
                <div className="approval-inline">
                  <span className={"status " + (item.resolved === "approved" ? "ok" : "denied")}>
                    {item.resolved === "approved" ? "✓" : "✕"}
                  </span>
                  <span>{item.resolved === "approved" ? t("plan.approved") : t("plan.sentBack")}</span>
                </div>
              </div>
            );
          case "notice":
            return (
              <NoticeRow
                item={item}
                running={running}
                onRetry={onRetry}
                onRetryAnchor={block.i === retryAnchor(items)}
                key={bi}
              />
            );
          default:
            return null;
        }
      })}
      {running && (livePersonalContextTrace || liveReadTrace) && (
        <div className="turn-live-traces" data-testid="turn-live-traces">
          <PersonalContextPills
            trace={livePersonalContextTrace}
            onOpenSoulTopic={onOpenSoulTopic}
            soulMuted={soulMuted}
            onToggleSoulMuted={onToggleSoulMuted}
          />
          <ReadTraceDisclosure
            trace={liveReadTrace}
            streaming
            onOpenCitation={onOpenCitation}
          />
        </div>
      )}
      {running && streamingText && <div className="turn-narr" data-testid="turn-live-stream"><Markdown text={streamingText} artifactReply={replyOf()}/><span className="stream-cursor">▍</span></div>}
    </div>
  );
}
