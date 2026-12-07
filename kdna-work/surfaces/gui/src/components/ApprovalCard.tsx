import { useState } from "react";
import type { ApprovalDecision, Item, ProvenanceEntry, ReviewNote, TaskJudgmentReference } from "../types";
import { humanizeApprovalTitle, type HumanLine } from "../humanize";
import { tr } from "../i18n";
import { Icon } from "./Icon";
import { BoundedWorkControl } from "./BoundedWorkControl";

export function shortArgs(args: any): string {
  if (!args || typeof args !== "object") return "";
  return Object.entries(args)
    .map(([k, v]) => {
      let s = typeof v === "string" ? v : JSON.stringify(v);
      if (s.length > 96) s = s.slice(0, 95) + "...";
      return `${k}=${s.replace(/\n/g, " ")}`;
    })
    .join("  ");
}

// Human verbs kept for the §25 grant lines (the card title now comes from humanize.ts).
// Lazy: resolved at render time so the active language applies (module init runs
// before initI18n).
const VERB_KEYS: Record<string, [string, string]> = {
  write_file: ["approval.verbWrite", "Write a file"],
  replace_in_file: ["approval.verbEdit", "Edit a file"],
  apply_patch: ["approval.verbPatch", "Apply a patch"],
  apply_unified_diff: ["approval.verbPatch", "Apply a patch"],
  run_shell: ["approval.verbRun", "Run a command"],
  send_message: ["approval.verbSendMsg", "Send a message"],
  send_file: ["approval.verbSendFile", "Send a file"],
};
const toolVerb = (name: string): string => {
  const k = VERB_KEYS[name];
  return k ? tr(k[0], k[1]) : name;
};

// §35: routine workspace writes render as a compact ROW; everything else is a full card.
const FILE_WRITES = new Set(["write_file", "replace_in_file", "apply_patch", "apply_unified_diff"]);
export const isFileWrite = (name:string) => FILE_WRITES.has(name);
const PROJECT_ACTIONS=new Set(["delegate_project_task","continue_project_task"]);
export const isProjectAction=(name:string)=>PROJECT_ACTIONS.has(name);
// Actions that leave the Mac get the warm border + explicit destination note.
const EXTERNAL = new Set(["send_message", "send_file"]);

type ApprovalItem = Extract<Item, { kind: "approval" }>;
const PLANNED_START = "start_planned_project_task";
const PLANNED_JUDGMENT_REQUIRED = "project_planned_task_judgment_selection_required";
export type PlannedJudgmentTarget = {
  projectId: string;
  taskId: string;
  expectedAssignee: string;
  expectedAttempt: string;
  reference?: TaskJudgmentReference;
};

export function isPlannedJudgmentRequest(name: unknown, reason: unknown): boolean {
  return name === PLANNED_START && reason === PLANNED_JUDGMENT_REQUIRED;
}

function plannedJudgmentTarget(item:ApprovalItem):PlannedJudgmentTarget|undefined {
  const sessionId=item.prompt?.session_id;
  const source=typeof sessionId==="string"?sessionId.split("#"):undefined;
  const {task_id,expected_assignee,expected_attempt}=item.args??{};
  if(item.prompt?.prompt_kind!=="approval"||source?.length!==3||source[2]!=="conversation"
      ||!/^p[0-9a-f]{12}$/.test(source[0])||!/^j-[a-z0-9][a-z0-9_-]{0,47}$/.test(source[1])
      ||typeof task_id!=="string"||!/^[A-Za-z0-9._-]{1,128}$/.test(task_id)
      ||typeof expected_assignee!=="string"||!/^j-[a-z0-9][a-z0-9_-]{0,47}$/.test(expected_assignee)
      ||typeof expected_attempt!=="string")return undefined;
  const prior=expected_attempt.split("#");
  if(expected_attempt&&(prior.length!==4||prior[0]!==source[0]||prior[2]!==task_id||!prior[1]||!prior[3]))return undefined;
  const reference = item.plannedJudgment;
  const validReference = !!reference && typeof reference.title === "string" && !!reference.title.trim() &&
    (reference.version_mode === "choose" || reference.version_mode === "latest" ||
      (reference.version_mode === "exact" && typeof reference.version === "string" && !!reference.version.trim()));
  return {projectId:source[0],taskId:task_id,expectedAssignee:expected_assignee,expectedAttempt:expected_attempt,
    ...(validReference ? {reference} : {})};
}

// Per-tool button copy (§7): a skill proposal is an "add", not an "allow". Shared with the
// parked Inbox card so both dialects match.
export function approvalActionLabels(name?: string): { allow: string; deny: string } {
  return name === "save_skill"
    ? { allow: tr("approval.addSkill", "Add to my skills"), deny: tr("approval.notNow", "Not now") }
    : { allow: tr("approval.allowOnce", "Allow once"), deny: tr("approval.deny", "Deny") };
}
// The project-scope answer is one decision with one wording. The live card and the parked
// (Inbox / restored-after-restart) card both render it through here so the two cannot drift.
export function approvalScopeLabels(): { scope: string; title: string } {
  return {
    scope: tr("approval.projectScope", "Authorize this project"),
    title: tr(
      "approval.projectScopeTitle",
      "Approve this project once and let its employees keep working inside its own folder — no network, no publishing, nothing outside the project. Stop it any time in More → Project permissions.",
    ),
  };
}

// Engine reasons are diagnostic English. Only the ones a user actually reads are
// translated; anything else is shown verbatim rather than inventing a meaning.
const ENGINE_REASONS: Record<string, [string, string]> = {
  "new project scope needs your approval": [
    "reasonNewProjectScope",
    "Starting a project is a new scope, so it needs your decision.",
  ],
  // WF-45/WF-41 (读于 c42c721e): the project authority resolver returns these two English
  // diagnostic sentences (`coworker/project_authority.py:81/90`) and they reach THIS card
  // verbatim (`engine.py` → `PermissionRequest(reason=decision.reason)` → `ApprovalCard.tsx:525`
  // `engineReason(reason)`). Only the project-scope one was mapped; these two fell through in
  // English. The frequency/granularity of the ask is NOT changed here — only what the person
  // reads when it is asked.
  "project external action requires confirmation": [
    "reasonProjectExternalAction",
    "This step goes outside the project, so it is a separate decision that needs your confirmation.",
  ],
  "project deletion requires confirmation": [
    "reasonProjectDeletion",
    "Deleting inside a project is a separate decision, so it needs your confirmation.",
  ],
};
export function engineReason(reason: string): string {
  const entry = ENGINE_REASONS[reason];
  return entry ? tr(`approval.${entry[0]}`, entry[1]) : reason;
}

// save_skill's review surface (SKILLS-SPEC §5.2): description, the full instructions
// (clamped, expandable, scrollable), every bundled file, and the guaranteed footer that
// answers "added WHERE, available WHEN". Shared verbatim with the parked Inbox card —
// one decision, one dialect.
export function SaveSkillPreview({ args }: { args: any }) {
  return (
    <>
      {args?.description && <div className="approval-with">{String(args.description)}</div>}
      {args?.instructions && <PreviewBlock text={String(args.instructions)} mono={false} />}
      {Array.isArray(args?.files) && args.files.length > 0 && (
        <div data-testid="skill-bundle-files">
          {args.files.map((f: unknown, i: number) => (
            <span className="approval-filechip" key={i}>
              <span className="ico">
                <Icon name="file" size={13} />
              </span>
              {String(f).split(/[\\/]/).pop() || String(f)}
            </span>
          ))}
        </div>
      )}
      <div className="approval-with">
        {tr(
          "approval.skillFooter",
          "Approving adds it to your skills on this computer — usable in every conversation from then on.",
        )}
      </div>
    </>
  );
}

// A `permissions` proposal on the create_scheduled_task consent card (§25): reads are
// disclosure lines, writes are the standing grants the approval mints.
interface PermissionLine {
  tool: string;
  target: string;
  access: string;
}

function permissionLines(args: any): PermissionLine[] {
  const raw = args?.permissions;
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((p) => p && typeof p === "object" && p.tool && p.target)
    .map((p) => ({ tool: String(p.tool), target: String(p.target), access: String(p.access || "read") }));
}

export function TitleText({ line }: { line: HumanLine }) {
  return (
    <span className="approval-title">
      {line.pre}
      {line.obj && <b>{line.obj}</b>}
      {line.post}
    </span>
  );
}

// Plain-words scope note (replaces the "local action" badge): where does this act?
// Shared with the parked-approval card (InboxItemCard) so both dialects match (§35).
export function scopeNote(
  name: string,
  args: any,
  category?: string,
): { text: string; external: boolean } {
  // save_skill's corner answers WHERE (SKILLS-SPEC §5.2): the exact place to find, edit,
  // or turn off the skill afterwards.
  if (name === "save_skill")
    return { text: tr("approval.scopeSkill", "saves to Settings ▸ Skills"), external: false };
  if (category === "connector")
    return { text: tr("approval.scopeConnector", "acts on a connected service"), external: true };
  if (name === "web_search" || name === "web_fetch" || name === "research")
    return { text: tr("approval.scopeWeb", "contacts an online service"), external: true };
  if (EXTERNAL.has(name)) {
    const platform = String(args?.target ?? "").split(":")[0];
    const names: Record<string, string> = { slack: "Slack", telegram: "Telegram" };
    return {
      text: tr("approval.scopeExternal", "leaves this computer → {{target}}", {
        target: names[platform] || platform || "a connected chat",
      }),
      external: true,
    };
  }
  const overwrite = name === "write_file" && args?.overwrite;
  return {
    text:
      tr("approval.scopeLocal", "stays on this computer") +
      (overwrite ? tr("approval.scopeOverwrite", " · overwrites the existing file") : ""),
    external: false,
  };
}

// The proposed content/command, straight from the tool call's ARGS — the file/action
// doesn't exist yet, so no viewer could show it (§35; see UX-018 mock note).
// Clamps by CHARACTERS as well as lines: a one-paragraph Slack digest has no
// newlines at all and once ballooned the card to full-transcript height.
const PREVIEW_LINES = 5;
const PREVIEW_CHARS = 420;

export function PreviewBlock({ text, mono = true }: { text: string; mono?: boolean }) {
  const [all, setAll] = useState(false);
  const lines = text.split("\n");
  const clipped = lines.length > PREVIEW_LINES || text.length > PREVIEW_CHARS;
  let shown = text;
  if (!all && clipped) {
    shown = lines.slice(0, PREVIEW_LINES).join("\n");
    if (shown.length > PREVIEW_CHARS) shown = shown.slice(0, PREVIEW_CHARS).trimEnd() + "…";
  }
  return (
    <div className={"approval-prev" + (mono ? "" : " prose")}>
      {shown}
      {clipped && (
        <button className="approval-prev-more" onClick={() => setAll((v) => !v)}>
          {all
            ? tr("approval.showLess", "show less")
            : lines.length > PREVIEW_LINES
              ? tr("approval.showAllLines", "show all {{count}} lines", { count: lines.length })
              : tr("approval.showFull", "show the full message")}
        </button>
      )}
    </div>
  );
}

// Show the exact proposal the permission request binds, not a fabricated full-file
// diff. Shared by live and parked approvals so neither asks for a blind edit.
export function FileChangePreview({name,args}:{name:string;args:any}) {
  if(name==="write_file"&&typeof args?.content==="string")return <PreviewBlock text={args.content}/>;
  if(name==="replace_in_file"&&typeof args?.old==="string"&&typeof args?.new==="string")return <div className="approval-file-change" data-testid="file-change-preview">
    <div className="approval-with">{tr("approval.replaceScope","Exact text replacement · expected matches: {{count}}",{count:args.expected_replacements??1})}</div>
    <div className="approval-with">{tr("approval.beforeChange","Find this text")}</div><PreviewBlock text={args.old}/>
    <div className="approval-with">{tr("approval.afterChange","Replace with")}</div><PreviewBlock text={args.new||tr("approval.emptyReplacement","(delete the matched text)")}/>
  </div>;
  const patch=name==="apply_patch"?args?.patch:name==="apply_unified_diff"?args?.diff:undefined;
  if(typeof patch==="string")return <PreviewBlock text={patch}/>;
  return <p className="approval-with" role="status">{tr("approval.previewUnavailable","This request does not include a readable change. Ask for the change before approving.")}</p>;
}

export function ProjectActionPreview({name,args}:{name:string;args:any}) {
  const continuing = name === "continue_project_task";
  return <div className="approval-project-scope" data-testid="project-action-preview">
    {continuing && <p>{tr("approval.projectContinue","Continue the existing project")}</p>}
    <p className="approval-scope-description">{tr("approval.projectScopeChoice", "Allow once to approve this action. Project authorization covers work inside this folder only.")}</p>
    {!continuing && (
      <p className="approval-with">{tr("approval.projectRoles","Implementation: {{role}} · {{review}}",{role:String(args?.role_title||tr("approval.projectWorker","project employee")),review:tr(args?.independent_review===false?"approval.projectNoReview":"approval.projectReview",args?.independent_review===false?"no independent review requested":"separate review employee")})}</p>
    )}
    {(args?.instructions || args?.feedback || args?.input_files?.length > 0) &&
      <details className="approval-disclosure">
        <summary>{tr("approval.projectPlanDetails", "View task details")}</summary>
        {args?.instructions && <div className="approval-plan-text">{String(args.instructions)}</div>}
        {args?.feedback && <div className="approval-plan-text">{String(args.feedback)}</div>}
        {Array.isArray(args?.input_files) && args.input_files.length > 0 && <div className="approval-with">
          {tr("approval.projectInputs","Reference files copied into this project")}
          <ul>{args.input_files.map((file:unknown,i:number)=><li key={i}><code>{String(file)}</code></li>)}</ul>
        </div>}
      </details>}
  </div>;
}

// --------------------------------------------------------------------------- #
// 阶段 15B 交付 2c — why a person is being asked, and whose artifact this is
// --------------------------------------------------------------------------- #

// The independent reviewer's own verdict, rendered in its own words. The requirement (§15B 2c)
// is *展示已有字段*, not a second explanation invented by the UI: `reason` is exactly the
// `ReviewOutcome.reason` the engine recorded, so the card and the audit trail cannot drift.
export function ReviewHesitation({ note }: { note?: ReviewNote }) {
  if (!note) return null;
  const reason = String(note.reason || "").trim();
  const paused = note.reviewer === "paused";
  const hesitating = note.verdict !== "allow" || note.degraded === true;
  if (!paused && !hesitating && !reason) return null;
  return (
    <div className="approval-review" data-testid="approval-review" data-verdict={note.verdict || ""}>
      <span className="approval-review-label max-w-full">
        {paused
          ? tr("approval.reviewPaused", "Independent review is paused. Please decide this step.")
          : hesitating
          ? tr("approval.reviewHesitation", "The independent reviewer is unsure")
          : tr("approval.reviewClear", "Independent review — no objection")}
      </span>
      {!paused && note.independent === false && (
        <span className="approval-review-flag" data-testid="approval-review-not-independent">
          {tr("approval.reviewNotIndependent", "not an independent model")}
        </span>
      )}
      {paused ? <>
        <span className="approval-review-reason">{tr("approval.reviewPausedReason", "Independent review was not called for this step. Please decide whether to continue.")}</span>
        {reason && <details className="approval-review-reason w-full">
          <summary>{tr("approval.reviewDetails", "View the recorded review details")}</summary>
          <span>{reason}</span>
        </details>}
      </> : reason && <span className="approval-review-reason">{reason}</span>}
    </div>
  );
}

const provenanceTool = (tool?: string): string => {
  const name = String(tool || "").trim();
  if (!name) return "";
  return VERB_KEYS[name] ? toolVerb(name) : name;
};

function ProvenanceRow({ entry }: { entry: ProvenanceEntry }) {
  const path = String(entry.path || entry.target || "");
  const origin = String(entry.origin || "unknown");
  const size = typeof entry.length === "number" ? entry.length : null;
  const tool = provenanceTool(entry.written_by);
  const parts: string[] = [];
  if (origin === "agent") {
    const steps = typeof entry.steps_ago === "number" ? entry.steps_ago : null;
    parts.push(
      steps === null
        ? tr("approval.provenanceAgentNoStep", "the Agent created it in this session (step unknown)")
        : tr("approval.provenanceAgent", "the Agent created it {{steps}} steps ago in this session", {
            steps,
          }),
    );
    if (tool) parts.push(tr("approval.provenanceByTool", "via {{tool}}", { tool }));
    if (entry.existed_before === true) {
      parts.push(tr("approval.provenanceOverwrote", "overwrote an existing file"));
    }
    if (entry.changed_since_write === true) {
      parts.push(tr("approval.provenanceChanged", "changed again after that write"));
    }
  } else {
    // Two different "unknown"s, told apart by the facts we hold: a file that is *not there*
    // (the write would create it) must not read as "someone else made this".
    parts.push(
      size === null
        ? tr("approval.provenanceAbsent", "this file does not exist yet — nothing created it")
        : tr("approval.provenanceUnknown", "source unknown"),
    );
  }
  if (size !== null) {
    parts.push(tr("approval.provenanceSize", "{{size}} bytes", { size }));
  }
  return (
    <div className="approval-prov-row" data-origin={origin}>
      {path && <span className="approval-prov-path">{path.split("/").pop() || path}</span>}
      <span className="approval-prov-line">{parts.join(" · ")}</span>
    </div>
  );
}

// Structured provenance (交付 2b) as the person reads it: who made this file, how long ago, and
// whether it is still the file we wrote. Never blank — an entry we cannot attribute says
// "source unknown" instead of leaving the reader to guess.
export function ProvenanceList({ entries }: { entries?: ProvenanceEntry[] }) {
  const rows = (entries || []).filter((entry) => entry && (entry.path || entry.target));
  if (!rows.length) return null;
  return (
    <div className="approval-provenance" data-testid="approval-provenance">
      <span className="approval-prov-title">{tr("approval.provenanceTitle", "Source")}</span>
      {rows.map((entry, index) => (
        <ProvenanceRow entry={entry} key={index} />
      ))}
    </div>
  );
}

// Outbound message text: short one-liners keep the cozy inline quote; anything
// long (or multi-line) gets the clamped preview so the card stays card-sized.
function MessagePreview({ text, label }: { text: string; label?: string }) {
  if (text.length <= 220 && !text.includes("\n")) {
    return (
      <div className="approval-with">
        {label ? `${label}: ` : ""}“{text}”
      </div>
    );
  }
  return <PreviewBlock text={text} mono={false} />;
}

function Buttons({
  item,
  onApprove,
  runTask,
  primaryLabel,
  submitting = false,
  denyLabel = tr("approval.deny", "Deny"),
}: {
  item: ApprovalItem;
  onApprove: (decision: ApprovalDecision) => void;
  runTask?: { id: string; title: string } | null;
  primaryLabel: string;
  submitting?: boolean;
  denyLabel?: string;
}) {
  const connector = item.category === "connector";
  const publicWebTool = item.name === "web_search" || item.name === "web_fetch" || item.name === "research";
  const onceOnly = item.reconfirmation || publicWebTool;
  const offerPublicWebTurn = Boolean(item.reconfirmation && publicWebTool);
  const offerStanding = !onceOnly && item.name!==PLANNED_START && !!(runTask && item.standingTarget);
  if (isProjectAction(item.name)) return <div className="approval-btns approval-project-buttons" aria-busy={submitting}>
    <button className="btn quiet-deny" disabled={submitting} onClick={() => onApprove("deny")}>{denyLabel}</button>
    <span className="spacer" />
    <button className="btn" disabled={submitting} onClick={() => onApprove("once")}>{primaryLabel}</button>
    <button className="btn approval-primary" disabled={submitting} data-testid="approval-project-scope"
      title={approvalScopeLabels().title} onClick={() => onApprove("project_scope")}>{approvalScopeLabels().scope}</button>
  </div>;
  return (
    <div className="approval-btns" aria-busy={submitting}>
      <button className="btn approval-primary" disabled={submitting} onClick={() => onApprove("once")}>
        {primaryLabel}
      </button>
      {offerPublicWebTurn && (
        <button
          className="btn"
          disabled={submitting}
          data-testid="approval-allow-public-web-turn"
          title={tr(
            "approval.allowPublicWebTurnTitle",
            "Allow read-only public web search and page reads for the rest of this turn only (never covers messages, browser sessions, or shell commands); resets next turn.",
          )}
          onClick={() => onApprove("allow_public_web_turn")}
        >
          {tr("approval.allowPublicWebTurn", "Allow public web this turn")}
        </button>
      )}
      {offerStanding && (
        <button
          className="btn"
          disabled={submitting}
          title={tr("inbox.cardAllowEveryTimeTitle", "Always allow against {{target}} for “{{task}}” — revoke any time on its Automations page", {
            target: item.standingTarget,
            task: runTask?.title || tr("inbox.cardThisAutomation", "this automation"),
          })}
          onClick={() => onApprove("always_task")}
        >
          {tr("approval.allowEveryTime", "Allow every time")}
        </button>
      )}
      {/* In a run context the task-persistent grant replaces the session-scoped one —
          a run session is ephemeral, and two adjacent "always" buttons would blur
          exactly the scope distinction §25 exists to draw. Same rule for run_shell:
          the command-scoped button below is the specific (safer) grant, so the
          tool-wide one stays out of the card. */}
      {/* save_skill: no session-wide "always" — every skill proposal gets its own review
          (SKILLS-SPEC §5: one gate, always). */}
      {!onceOnly && !connector && !offerStanding && item.name !== "run_shell" && item.name !== "save_skill" && item.name!==PLANNED_START && (
        <button
          className="btn"
          disabled={submitting}
          title={tr("approval.alwaysAllowTitle", "Always allow {{verb}} for this session", {
            verb: VERB_KEYS[item.name] ? toolVerb(item.name).toLowerCase() : item.name,
          })}
          onClick={() => onApprove("always_tool")}
        >
          {tr("approval.alwaysAllow", "Always allow")}
        </button>
      )}
      {!onceOnly && item.name === "run_shell" && (
        <button className="btn" disabled={submitting} onClick={() => onApprove("always_command")}>
          {tr("approval.alwaysAllowCommand", "Always allow this command")}
        </button>
      )}
      <span className="spacer" />
      <button className="btn quiet-deny" disabled={submitting} onClick={() => onApprove("deny")}>
        {denyLabel}
      </button>
    </div>
  );
}

export function ApprovalCard({
  item,
  onApprove,
  onChooseJudgment,
  runTask,
  compact = false,
  submitting = false,
}: {
  item: ApprovalItem;
  onApprove: (decision: ApprovalDecision) => void;
  onChooseJudgment?: (target:PlannedJudgmentTarget)=>void;
  // Present when this approval was raised inside an automation run — unlocks the
  // task-persistent "Allow every time" (in-app only, §25).
  runTask?: { id: string; title: string } | null;
  compact?: boolean;
  submitting?: boolean;
}) {
  const [peek, setPeek] = useState(false);
  const judgmentRequired=isPlannedJudgmentRequest(item.name,item.reason);
  const judgmentTarget=judgmentRequired?plannedJudgmentTarget(item):undefined;
  const canChooseJudgment=!!judgmentTarget&&!!onChooseJudgment;
  const projectAction = isProjectAction(item.name);
  const webSearch = item.name === "web_search";
  const webPage = item.name === "web_fetch" && typeof item.args?.url === "string" ? item.args.url : "";
  const query = item.args?.query;
  const queries: string[] = webSearch ? (Array.isArray(query) ? query.filter(term => typeof term === "string")
    : typeof query === "string" ? [query] : []) : [];
  const title = judgmentRequired?{pre:tr("approval.plannedJudgmentTitle","Choose judgments for the planned task")}
    :webSearch?{pre:tr("approval.searchTitle","Allow web search")}
    :webPage?{pre:tr("approval.readWebTitle","Allow reading this page")}
    :humanizeApprovalTitle(item.name, item.args);
  const scope = scopeNote(item.name, item.args, item.category);
  const grants = item.name === "create_scheduled_task" ? permissionLines(item.args) : [];
  // R3-a (2026-09-26): the engine's default is already a product-language sentence ("需要你确认"),
  // so nothing needs filtering here — matching an English literal was the fragile part (a reworded
  // or clause-extended default would have slipped onto the card). Show whatever the engine said.
  const reason = item.reason || "";
  const offerStanding = !!(runTask && item.standingTarget);
  const dock = compact ? " approval-dock" : "";

  // §35 compact row: routine workspace writes — one line, preview expands inline from the
  // tool args. Standing/grant flows keep the full card (they carry §25 consent weight).
  if (FILE_WRITES.has(item.name) && !offerStanding && !grants.length && !item.resolved) {
    return (
      <div className={"approval approval-row" + dock} data-testid="approval-row">
        <div className="approval-row-line">
          <TitleText line={title} />
          {(
            <button className="approval-peek" aria-expanded={peek} onClick={() => setPeek((v) => !v)}>
              {tr("approval.preview", "preview")} {peek ? "▴" : "▾"}
            </button>
          )}
          <span className="spacer" />
          <Buttons
            item={item}
            onApprove={onApprove}
            runTask={runTask}
            submitting={submitting}
            primaryLabel={tr("approval.allow", "Allow")}
          />
        </div>
        {peek && <FileChangePreview name={item.name} args={item.args}/>}
        {reason && <div className="approval-reason">{reason}</div>}
        {/* 交付 2c: in a compact ROW the two lines still have to be there — a routine-looking
            write is exactly where "this overwrites a file we did not make" matters. */}
        <ReviewHesitation note={item.review} />
        <ProvenanceList entries={item.provenance} />
        {item.prompt && <BoundedWorkControl sessionId={item.prompt.session_id} promptId={item.prompt.prompt_id} />}
      </div>
    );
  }

  return (
    <div className={"approval" + (scope.external ? " approval-external" : "") + (projectAction || webSearch || webPage ? " approval-decision" : "") + dock}>
      <div className="approval-top">
        <div className="approval-heading">
          <span className="approval-ico" title={tr("approval.toolTitle", "Tool: {{name}}", { name: item.name })}>
            <Icon name="shield" size={15} />
          </span>
          <TitleText line={title} />
        </div>
        <span className={"approval-scope" + (scope.external ? " out" : "")}>{scope.text}</span>
      </div>

      {/* Tool-shaped previews — the proposal, not an args dump. */}
      {item.name === "run_shell" && item.args?.command && (
        <PreviewBlock text={String(item.args.command)} />
      )}
      {FILE_WRITES.has(item.name) && <FileChangePreview name={item.name} args={item.args}/>}
      {projectAction && <ProjectActionPreview name={item.name} args={item.args}/>}
      {webSearch && queries.length > 0 && <div className="approval-queries">
        <p>{tr("approval.searchDestination", "The configured search service will receive these queries.")}</p>
        <ul>{queries.map((term, index) => <li key={index}>{term}</li>)}</ul>
      </div>}
      {webPage && <div className="approval-queries">
        <p>{tr("approval.readWebDestination", "The app will open this address to read the page.")}</p>
        <ul><li>{webPage}</li></ul>
      </div>}
      {item.reconfirmation && item.externalSources && item.externalSources.length > 0 && <details className="approval-disclosure">
        <summary>{tr("approval.externalSources", "Earlier external sources")}</summary>
        <ul>{item.externalSources.map((source, index) => <li key={index}>{source.target || source.tool}</li>)}</ul>
      </details>}
      {item.name === "send_file" && (
        <>
          <span className="approval-filechip">
            <span className="ico">
              <Icon name="file" size={13} />
            </span>
            {String(item.args?.path ?? "").split("/").pop() || "file"}
            {item.args?.as_screenshot ? tr("approval.asScreenshot", " · as a PNG screenshot") : ""}
          </span>
          {item.args?.comment && (
            <MessagePreview text={String(item.args.comment)} label={tr("approval.withMessage", "With the message")} />
          )}
        </>
      )}
      {item.name === "send_message" && item.args?.text && (
        <MessagePreview text={String(item.args.text)} />
      )}
      {/* save_skill (SKILLS-SPEC §5.2): the arguments ARE the review surface. */}
      {item.name === "save_skill" && <SaveSkillPreview args={item.args} />}

      {grants.length > 0 && (
        <div className="approval-grants" data-testid="approval-grants">
          {grants.map((g, i) => (
            <div className="approval-grant" key={i} data-access={g.access}>
              <span className={"grant-mark" + (g.access === "write" ? " write" : "")}>
                {g.access === "write" ? "✓" : "·"}
              </span>
              <span className="grant-line">
                {toolVerb(g.tool)} <code className="approval-tool">{g.target}</code>
                <span className="grant-note">
                  {g.access === "write"
                    ? tr("approval.grantWrite", " — always allowed once you approve")
                    : tr("approval.grantRead", " — read-only")}
                </span>
              </span>
            </div>
          ))}
        </div>
      )}
      {/* Long-tail tools: no bespoke preview — fall back to the compact args line. */}
      {!FILE_WRITES.has(item.name) &&
        !projectAction &&
        !webSearch &&
        !webPage &&
        !["run_shell", "send_message", "send_file", "save_skill"].includes(item.name) &&
        !grants.length &&
        shortArgs(item.args) && <div className="approval-rest">{shortArgs(item.args)}</div>}
      {reason && !(projectAction && reason === "new project scope needs your approval") && <div className="approval-reason">{judgmentRequired?
        canChooseJudgment?tr("approval.plannedJudgmentReason","Choose the asset, version, and judgments in this task, then confirm execution.")
          :tr("approval.plannedJudgmentUnavailable","This planned task could not be located. Open it again from the project.")
        :engineReason(reason)}</div>}
      {/* 交付 2c: why the reviewer hesitated (its own words), then whose artifact this is
          (交付 2b — our records, or an explicit "source unknown"). */}
      <ReviewHesitation note={item.review} />
      <ProvenanceList entries={item.provenance} />
      {!judgmentRequired && !item.resolved && item.prompt && <BoundedWorkControl sessionId={item.prompt.session_id} promptId={item.prompt.prompt_id} />}

      {item.resolved ? (
        <div className="resolved">
          {tr("approval.resolved", "Approved: {{decision}}", {
            decision: tr(`approval.decision_${item.resolved}`, item.resolved.replace("_", " ")),
          })}
        </div>
      ) : judgmentRequired ? (
        <div className="approval-btns">
          {judgmentTarget&&onChooseJudgment&&<button type="button" className="btn approval-primary" disabled={submitting} onClick={()=>onChooseJudgment(judgmentTarget)}>
            {tr("approval.openPlannedJudgment","Open task and choose judgments")}
          </button>}
          <span className="spacer" />
          <button type="button" className="btn quiet-deny" disabled={submitting} onClick={()=>onApprove("deny")}>{approvalActionLabels(item.name).deny}</button>
        </div>
      ) : (
        <Buttons
          item={item}
          onApprove={onApprove}
          runTask={runTask}
          submitting={submitting}
          primaryLabel={approvalActionLabels(item.name).allow}
          denyLabel={approvalActionLabels(item.name).deny}
        />
      )}
    </div>
  );
}
