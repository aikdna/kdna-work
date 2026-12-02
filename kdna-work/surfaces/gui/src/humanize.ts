// UX-015 (§33): tool calls render as English one-liners. The model does NOT emit a purpose
// per call — the stream is name+args+result — so the sentence is synthesized here from
// per-tool templates. `run_shell` is the exception: its optional `description` argument is
// model-written intent and is preferred when present. Fallback: "Used <tool> — <short args>".

import { shortArgs } from "./components/ApprovalCard";
import { tr } from "./i18n";

// Locale-aware literal: resolves through the active dictionary when i18n is up
// (app runtime), falls back to the English source in bare contexts (tests).
const T = (key: string, en: string, opts?: Record<string, unknown>): string =>
  tr(`humanize.${key}`, en, opts);

// A one-line sentence in three segments so the UI can emphasize the object:
// "Read " + <b>runbook.md</b> + " from the shared folder".
export interface HumanLine {
  pre: string;
  obj?: string;
  post?: string;
}

const trunc = (s: string, n: number) => (s.length > n ? s.slice(0, n - 1) + "…" : s);
const baseName = (p: string) => p.replace(/\/+$/, "").split("/").pop() || p;

// send_message targets are "platform:chat" or "platform:chat:thread" — show the platform
// by name and the last human-ish segment of the chat id.
function messageTarget(target: string): { platform: string; tail: string } {
  const [platform, ...rest] = String(target).split(":");
  const chat = rest[0] || "";
  const tail = chat.includes("/") ? chat.split("/").pop() || chat : chat;
  const names: Record<string, string> = { slack: "Slack", telegram: "Telegram" };
  return { platform: names[platform] || platform, tail };
}

export function humanizeTool(name: string, args: any): HumanLine {
  const a = args && typeof args === "object" ? args : {};
  switch (name) {
    case "run_shell": {
      const cmd = trunc(String(a.command ?? ""), 60);
      const desc = typeof a.description === "string" && a.description.trim() ? a.description.trim() : "";
      const pre = a.run_in_background ? T("ranBg", "Started in the background: ") : T("ran", "Ran ");
      return {
        pre,
        obj: cmd,
        ...(desc ? { post: ` — ${desc.charAt(0).toLowerCase()}${desc.slice(1)}` } : {}),
      };
    }
    case "shell_task_output":
      return { pre: T("bgChecked", "Checked on a background command") };
    case "shell_task_kill":
      return { pre: T("bgKilled", "Stopped a background command") };
    case "read_file":
      return { pre: T("read", "Read "), obj: baseName(String(a.path ?? T("aFile", "a file"))) };
    case "write_file":
      return { pre: T("wrote", "Wrote "), obj: baseName(String(a.path ?? T("aFile", "a file"))) };
    case "replace_in_file":
    case "apply_patch":
    case "apply_unified_diff":
      return { pre: T("edited", "Edited "), obj: a.path ? baseName(String(a.path)) : T("files", "files") };
    case "grep":
      return { pre: T("searched", "Searched the code for "), obj: `“${trunc(String(a.pattern ?? ""), 40)}”` };
    case "git_log":
      return { pre: T("gitLog", "Looked through recent git history") };
    case "todo_write": {
      // `todos` is current; `items` renders histories from before the rename (the old
      // key breaks Together's GLM-5.2 chat template — see coworker/tools/todo.py).
      const items = Array.isArray(a.todos) ? a.todos : Array.isArray(a.items) ? a.items : [];
      if (items.length === 1) {
        const it = items[0] || {};
        const status = String(it.status || "").replace(/_/g, " ");
        return {
          pre: T("todoOne", "Updated the plan — "),
          obj: `“${trunc(String(it.content ?? ""), 70)}”`,
          ...(status ? { post: ` → ${status}` } : {}),
        };
      }
      return { pre: T("todoMany", "Updated the plan — {{count}} items", { count: items.length }) };
    }
    case "send_message": {
      const { platform, tail } = messageTarget(String(a.target ?? ""));
      if (!tail) return { pre: T("sentMsg", "Sent a message") };
      return { pre: T("sentMsgTo", "Sent a {{platform}} message to ", { platform }), obj: tail };
    }
    case "web_search":
      return { pre: T("webSearch", "Searched the web — "), obj: `“${trunc(String(a.query ?? ""), 60)}”` };
    case "web_fetch": {
      let host = String(a.url ?? "");
      try {
        host = new URL(host).host || host;
      } catch {
        /* keep raw */
      }
      return { pre: T("webFetch", "Read a web page — "), obj: trunc(host, 50) };
    }
    case "explore":
      return { pre: T("explore", "Sent a sub-agent to explore — "), obj: `“${trunc(String(a.task ?? a.prompt ?? ""), 60)}”` };
    case "load_skill":
      // SKILLS-SPEC §4.1 #4 — the trust line: the transcript always shows the moment a
      // skill's instructions were picked up, model-invoked or forced via /skill.
      return { pre: T("usedSkill", "Used skill: "), obj: String(a.name ?? "") };
    case "ask_user":
      return { pre: T("asked", "Asked you a question") };
    case "propose_plan":
      return { pre: T("proposed", "Proposed a plan") };
    case "request_directory":
      return { pre: T("askedFolder", "Asked for folder access — "), obj: String(a.path ?? "") };
    default: {
      const rest = trunc(shortArgs(a), 80);
      return { pre: T("usedTool", "Used {{name}}", { name }), ...(rest ? { post: ` — ${rest}` } : {}) };
    }
  }
}

// The approval card's headline (§35): the ask, phrased as the action being decided.
// run_shell leads with the model's own description ("Run a command — fetch stock data").
export function humanizeApprovalTitle(name: string, args: any): HumanLine {
  const a = args && typeof args === "object" ? args : {};
  switch (name) {
    case "write_file":
      return { pre: T("aWrite", "Write "), obj: baseName(String(a.path ?? T("aFile", "a file"))) };
    case "replace_in_file":
    case "apply_patch":
    case "apply_unified_diff":
      return { pre: T("aEdit", "Edit "), obj: a.path ? baseName(String(a.path)) : T("files", "files") };
    case "run_shell": {
      const desc = typeof a.description === "string" && a.description.trim() ? a.description.trim() : "";
      return {
        pre: T("aRun", "Run a command"),
        ...(desc ? { post: ` — ${desc.charAt(0).toLowerCase()}${desc.slice(1)}` } : {}),
      };
    }
    case "send_message": {
      const { tail } = messageTarget(String(a.target ?? ""));
      return tail ? { pre: T("aSendMsgTo", "Send a message to "), obj: tail } : { pre: T("aSendMsg", "Send a message") };
    }
    case "send_file": {
      const { tail } = messageTarget(String(a.target ?? ""));
      return tail ? { pre: T("aSendFileTo", "Send a file to "), obj: tail } : { pre: T("aSendFile", "Send a file") };
    }
    case "create_scheduled_task":
      return a.title
        ? { pre: T("aAuto", "Create the automation "), obj: `“${trunc(String(a.title), 60)}”` }
        : { pre: T("aAutoBare", "Create an automation") };
    case "save_skill":
      // SKILLS-SPEC §5.2/§7: "Add", never "install"; destination is "your skills".
      return a.name
        ? { pre: T("aSkill", "Add skill "), obj: String(a.name), post: T("aSkillPost", " to your skills") }
        : { pre: T("aSkillBare", "Add a skill to your skills") };
    // Project delegation: never show the internal tool name to the user.
    case "delegate_project_task":
      return a.title
        ? { pre: T("aDelegateProject", "Start the project "), obj: `“${trunc(String(a.title), 60)}”` }
        : { pre: T("aDelegateProjectBare", "Start a project") };
    case "continue_project_task":
      return a.title
        ? { pre: T("aContinueProject", "Continue the project "), obj: `“${trunc(String(a.title), 60)}”` }
        : { pre: T("aContinueProjectBare", "Continue the project") };
    default:
      return { pre: T("aUse", "Use {{name}}", { name }) };
  }
}

// Approvals with no executed tool call (typically declined): the ask, phrased as intent.
export function humanizeAsk(name: string, args: any): HumanLine {
  const a = args && typeof args === "object" ? args : {};
  switch (name) {
    case "run_shell":
      return { pre: T("qRun", "Wanted to run "), obj: trunc(String(a.command ?? ""), 60) };
    case "write_file":
      return { pre: T("qWrite", "Wanted to write "), obj: baseName(String(a.path ?? T("aFile", "a file"))) };
    case "replace_in_file":
    case "apply_patch":
    case "apply_unified_diff":
      return { pre: T("qEdit", "Wanted to edit "), obj: a.path ? baseName(String(a.path)) : T("files", "files") };
    case "send_message": {
      const { platform, tail } = messageTarget(String(a.target ?? ""));
      if (!tail) return { pre: T("qSend", "Wanted to send a message") };
      return { pre: T("qSendTo", "Wanted to message "), obj: tail, post: T("qOn", " on {{platform}}", { platform }) };
    }
    case "delegate_project_task":
      return a.title
        ? { pre: T("qDelegateProject", "Wanted to start the project "), obj: `“${trunc(String(a.title), 60)}”` }
        : { pre: T("qDelegateProjectBare", "Wanted to start a project") };
    case "continue_project_task":
      return a.title
        ? { pre: T("qContinueProject", "Wanted to continue the project "), obj: `“${trunc(String(a.title), 60)}”` }
        : { pre: T("qContinueProjectBare", "Wanted to continue the project") };
    default:
      return { pre: T("qUse", "Wanted to use {{name}}", { name }) };
  }
}

// WF-24 (Owner 2026-09-25): the engine marks a resumed turn with the machine marker
// `(resumed)` (coworker/engine.py::resume → _turn_start_event("(resumed)")), and the transcript
// printed it verbatim: a bare, English, subject-less capsule in the middle of a Chinese
// conversation. Translate the marker (and only the marker) at the one place the turn input becomes
// a transcript line, so nothing else about the input changes.
export const RESUME_TURN_MARKER = "(resumed)";

export function turnInputText(
  input: unknown,
  t: (key: string, options?: { defaultValue?: string }) => string,
): string {
  const raw = typeof input === "string" ? input : input == null ? "" : String(input);
  return raw.trim() === RESUME_TURN_MARKER ? t("chat.resumedTurn", { defaultValue: "已恢复连接，继续上次的工作" }) : raw;
}

// WF-24/R3 (Owner 2026-09-25, seen in V's screenshots): collapsed turn headers were a bare
// "› N 步" — every group looked identical, so someone returning to the conversation could not
// tell what the group did without opening it. The information is already on screen (the group's
// first tool, which the expanded rows and the activity line both name); this puts it in the
// header. No new metric, no new field: with no named first step it stays exactly as before.
export function stepGroupTitle(stepsLabel: string, firstStepLabel: string): string {
  return firstStepLabel ? `${firstStepLabel} · ${stepsLabel}` : stepsLabel;
}

/**
 * Localize an untitled or backend-default session title ("New session" / "新会话" / empty)
 * so Chinese UI never leaks raw English "New session" and English UI never leaks raw Chinese.
 */
export function displaySessionTitle(
  title: string | null | undefined,
  t: (key: string) => string,
): string {
  const trimmed = (title || "").trim();
  if (!trimmed || trimmed.toLowerCase() === "new session" || trimmed === "新会话") {
    return t("session.untitled");
  }
  return trimmed;
}


