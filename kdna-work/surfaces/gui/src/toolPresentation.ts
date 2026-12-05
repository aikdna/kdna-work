import { tr } from "./i18n";
import type { HumanLine } from "./humanize";

const ACTIONS = {
  runCommand: "Run command", checkCommand: "Check command output", stopCommand: "Stop command",
  listFiles: "List files", readFile: "Read file", writeFile: "Write file", editFiles: "Edit files",
  searchFiles: "Search file contents", searchWeb: "Search the web", readWebPage: "Read web page",
  updatePlan: "Update plan", proposePlan: "Propose plan", delegateTask: "Delegate subtask",
  checkTask: "Check subtask", stopTask: "Stop subtask", loadSkill: "Read skill",
  askUser: "Ask you", browsePage: "Browse page", sendMessage: "Send message", other: "Use tool",
  readProjectConversation: "Read project conversation", sendProjectMessage: "Send project message",
  openPage: "Open page", clickControl: "Click control", fillInput: "Enter text", selectOption: "Select option",
  uploadFile: "Upload file", waitPage: "Wait for page", capturePage: "Capture page", closePage: "Close page",
  listSkills: "List skills", searchTools: "Find tool",
} as const;
export type ToolActionCategory = keyof typeof ACTIONS;
export type ToolPhase = "proposed" | "started";
export type ToolPresentationState = "proposed" | "running" | "completed" | "failed" |
  "interrupted" | "declined" | "blocked" | "unconfirmed";
const STATES: Record<ToolPresentationState, string> = {
  proposed: "Proposed", running: "Running", completed: "Completed", failed: "Failed",
  interrupted: "Interrupted", declined: "Not allowed", blocked: "Blocked", unconfirmed: "Status unconfirmed",
};
const TOOL_ACTIONS: Record<string, ToolActionCategory> = {
  run_shell: "runCommand", shell_task_output: "checkCommand", shell_task_kill: "stopCommand",
  list_files: "listFiles", list_directory: "listFiles", read_file: "readFile", read_file_lines: "readFile",
  write_file: "writeFile", replace_in_file: "editFiles", apply_patch: "editFiles", apply_unified_diff: "editFiles",
  grep: "searchFiles", web_search: "searchWeb", web_fetch: "readWebPage", research: "searchWeb",
  todo_write: "updatePlan", propose_plan: "proposePlan", explore: "delegateTask",
  spawn_subagent: "delegateTask", spawn_subagents: "delegateTask", list_subagents: "checkTask",
  delegate_project_task: "delegateTask", continue_project_task: "delegateTask",
  read_project_conversation: "readProjectConversation",
  send_project_message: "sendProjectMessage", send_project_member_message: "sendProjectMessage",
  get_subagent: "checkTask", subagent_diff: "checkTask", cancel_subagent: "stopTask", load_skill: "loadSkill",
  list_skills: "listSkills", search_tools: "searchTools", ask_user: "askUser", send_message: "sendMessage",
  browser_open_url: "openPage", browser_read_url: "readWebPage", browser_snapshot: "browsePage",
  browser_get_text: "readWebPage", browser_screenshot: "capturePage", browser_click: "clickControl",
  browser_type: "fillInput", browser_select: "selectOption", browser_upload_file: "uploadFile",
  browser_wait: "waitPage", browser_close: "closePage",
};
const OFFICE_ACTIONS = new Map<string, ToolActionCategory>([
  ["create_docx", "writeFile"], ["create_xlsx", "writeFile"], ["create_pptx", "writeFile"], ["create_pdf", "writeFile"],
  ["read_docx", "readFile"], ["read_xlsx", "readFile"], ["read_pptx", "readFile"], ["read_pdf", "readFile"],
  ["replace_docx_text", "editFiles"],
]);
const label = (key: string, fallback: string, options?: Record<string, unknown>) =>
  tr(`toolPresentation.${key}`, fallback, options);

// Only explicit display fields are eligible. Never serialize an argument object, command,
// patch, file contents, raw result, or unknown tool name into the default process summary.
function shortText(value: unknown, limit = 64): string {
  if (typeof value !== "string") return "";
  const text = value.replace(/[\u0000-\u001f\u007f]+/g, " ").replace(/\s+/g, " ").trim();
  const points = Array.from(text);
  return points.length > limit ? `${points.slice(0, limit - 1).join("")}…` : text;
}
function fileName(value: unknown): string {
  if (typeof value !== "string") return "";
  const path = value.replace(/\\/g, "/").replace(/\/+$/, "");
  return shortText(path.split("/").pop());
}
function webHost(value: unknown): string {
  if (typeof value !== "string") return "";
  try {
    const url = new URL(value);
    return /^https?:$/.test(url.protocol) ? shortText(url.hostname) : "";
  } catch { return ""; }
}
function stateOf(status: string | undefined, phase: ToolPhase | undefined): ToolPresentationState {
  if (status === "ok") return "completed";
  if (status === "error") return "failed";
  if (status === "interrupted") return "interrupted";
  if (status === "denied") return "declined";
  if (status === "hook_blocked" || status === "refused") return "blocked";
  if (status === "…" && phase === "started") return "running";
  if (status === "…" && phase === "proposed") return "proposed";
  return "unconfirmed";
}

export interface ToolPresentation {
  action: HumanLine;
  text: string;
  category: ToolActionCategory;
  categoryLabel: string;
  state: ToolPresentationState;
  stateLabel: string;
  /** Retained for an explicit technical-details view, never part of the default label. */
  rawName: string;
}

/** Neutral action and object, with execution status kept separate from the wording. */
export function toolPresentation(name: string, args: unknown, status?: string, phase?: ToolPhase): ToolPresentation {
  const a = args && typeof args === "object" && !Array.isArray(args) ? args as Record<string, unknown> : {};
  const category = name === "office_document" && typeof a.action === "string"
    ? OFFICE_ACTIONS.get(a.action) ?? "other"
    : Object.prototype.hasOwnProperty.call(TOOL_ACTIONS, name) ? TOOL_ACTIONS[name] : "other";
  const categoryLabel = label(category, ACTIONS[category]);
  // An ok background-launch call proves the launch, not completion of the process it started.
  const actionLabel = name === "run_shell" && a.run_in_background === true
    ? label("startBackgroundCommand", "Start background command") : categoryLabel;
  let object = "";
  switch (category) {
    case "runCommand": object = shortText(a.description); break;
    case "listFiles": case "readFile": case "writeFile": case "editFiles": case "uploadFile":
      object = fileName(a.path); break;
    case "searchFiles": object = shortText(a.pattern, 48); break;
    case "searchWeb": case "searchTools": object = shortText(a.query, 48); break;
    case "readWebPage": case "browsePage": case "openPage": object = webHost(a.url); break;
    case "loadSkill": object = shortText(a.name); break;
    case "delegateTask": object = shortText(a.title) || shortText(a.description) || shortText(a.task); break;
    case "askUser": object = shortText(a.question); break;
    case "updatePlan": {
      const todos = Array.isArray(a.todos) ? a.todos : Array.isArray(a.items) ? a.items : [];
      if (todos.length === 1) object = shortText(todos[0]?.content);
      break;
    }
  }
  const action: HumanLine = object ? { pre: `${actionLabel} · `, obj: object } : { pre: actionLabel };
  const state = stateOf(status, phase);
  return { action, text: `${action.pre}${action.obj || ""}`, category, categoryLabel,
    state, stateLabel: label(state, STATES[state]), rawName: name };
}

export interface ToolActionInput { name: string; args?: unknown; status?: string; phase?: ToolPhase }
export interface ToolActionSummary {
  text: string;
  categories: { id: ToolActionCategory; label: string }[];
  totalCategories: number;
  additionalCategories: number;
}

/** A bounded inventory of observed action kinds; it makes no claim about work completion. */
export function summarizeToolActions(tools: readonly ToolActionInput[], maxCategories = 3): ToolActionSummary {
  const all = new Map<ToolActionCategory, string>();
  for (const tool of tools) {
    const presentation = toolPresentation(tool.name, tool.args, tool.status, tool.phase);
    if (!all.has(presentation.category)) all.set(presentation.category, presentation.categoryLabel);
  }
  const limit = Number.isFinite(maxCategories) ? Math.max(1, Math.min(3, Math.floor(maxCategories))) : 3;
  const categories = Array.from(all, ([id, text]) => ({ id, label: text })).slice(0, limit);
  const additionalCategories = all.size - categories.length;
  const parts = categories.map(category => category.label);
  if (additionalCategories) parts.push(label("more", "+{{count}} more", { count: additionalCategories }));
  return { text: parts.join(" · "), categories, totalCategories: all.size, additionalCategories };
}
