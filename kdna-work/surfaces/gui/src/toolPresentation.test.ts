import { beforeEach, describe, expect, it } from "vitest";
import i18n, { initI18n } from "./i18n";
import { summarizeToolActions, toolPresentation, type ToolPhase } from "./toolPresentation";

initI18n();
beforeEach(async () => { await i18n.changeLanguage("en"); });

describe("toolPresentation facts and readable actions", () => {
  it.each([
    ["list_files", { path: "/private/work/meeting" }, "List files · meeting", "listFiles"],
    ["read_file", { path: "/private/work/notes.md" }, "Read file · notes.md", "readFile"],
    ["read_file_lines", { path: "C:\\private\\notes.md", start: 2, end: 5 }, "Read file · notes.md", "readFile"],
    ["write_file", { path: "report.md", content: "NOT_FOR_SUMMARY" }, "Write file · report.md", "writeFile"],
    ["replace_in_file", { path: "report.md", old: "OLD_RAW", new: "NEW_RAW" }, "Edit files · report.md", "editFiles"],
    ["apply_patch", { patch: "RAW_PATCH_WITH_FILE_CONTENT" }, "Edit files", "editFiles"],
    ["apply_unified_diff", { diff: "RAW_DIFF_WITH_FILE_CONTENT" }, "Edit files", "editFiles"],
    ["grep", { pattern: "meeting date", path: "/private/work" }, "Search file contents · meeting date", "searchFiles"],
    ["web_search", { query: "meeting planning" }, "Search the web · meeting planning", "searchWeb"],
    ["todo_write", { todos: [{ content: "Check the revised date", status: "pending" }] }, "Update plan · Check the revised date", "updatePlan"],
    ["todo_write", { items: [{ content: "Legacy plan item", status: "done" }] }, "Update plan · Legacy plan item", "updatePlan"],
    ["propose_plan", { plan: "LONG_RAW_PLAN" }, "Propose plan", "proposePlan"],
    ["explore", { task: "Find relevant source files" }, "Delegate subtask · Find relevant source files", "delegateTask"],
    ["spawn_subagent", { description: "Review the revised brief" }, "Delegate subtask · Review the revised brief", "delegateTask"],
    ["spawn_subagents", { packages: [{ description: "Raw package contents" }] }, "Delegate subtask", "delegateTask"],
    ["load_skill", { name: "meeting-brief" }, "Read skill · meeting-brief", "loadSkill"],
    ["search_tools", { query: "read spreadsheet" }, "Find tool · read spreadsheet", "searchTools"],
    ["browser_click", { target: "RAW_CONTROL_SELECTOR" }, "Click control", "clickControl"],
    ["browser_type", { target: "RAW_CONTROL_SELECTOR", text: "PRIVATE_TYPED_TEXT" }, "Enter text", "fillInput"],
    ["browser_select", { target: "RAW_CONTROL_SELECTOR", value: "PRIVATE_SELECTED_VALUE" }, "Select option", "selectOption"],
    ["browser_upload_file", { target: "RAW_CONTROL_SELECTOR", path: "/private/attachment.csv" }, "Upload file · attachment.csv", "uploadFile"],
  ])("uses known fields for %s without claiming successful execution", (name, args, text, category) => {
    const result = toolPresentation(name as string, args, "error");
    expect(result.text).toBe(text);
    expect(result.category).toBe(category);
    expect(result.state).toBe("failed");
    expect(result.stateLabel).toBe("Failed");
    expect(result.text).toBe(`${result.action.pre}${result.action.obj || ""}${result.action.post || ""}`);
  });

  it("prefers shell purpose without exposing command or serialized arguments", () => {
    const args = { description: "Check available input files", command: "SHELL_COMMAND_PRIVATE_SENTINEL",
      environment: { token: "RAW_ARGUMENT_PRIVATE_SENTINEL" } };
    for (const status of ["…", "ok", "error", "unconfirmed"]) {
      const result = toolPresentation("run_shell", args, status, "started");
      expect(result.text).toBe("Run command · Check available input files");
      expect(JSON.stringify(result)).not.toContain("PRIVATE_SENTINEL");
      expect(result.text).not.toContain("Started");
      expect(result.text).not.toContain("Ran");
    }
    expect(toolPresentation("run_shell", { command: args.command }, "ok").text).toBe("Run command");
  });

  it("reports a successful background launch without claiming its command finished", () => {
    const result = toolPresentation("run_shell", { description: "Build the preview", run_in_background: true }, "ok");
    expect(result.text).toBe("Start background command · Build the preview");
    expect(result.category).toBe("runCommand");
    expect(result.state).toBe("completed"); // The named launch action completed.
    expect(result.text).not.toBe("Run command · Build the preview");
    expect(toolPresentation("run_shell", { run_in_background: "true" }, "ok").text).toBe("Run command");
  });

  it.each(["web_fetch", "browser_read_url", "browser_open_url"])("shows only the hostname for %s", name => {
    const text = toolPresentation(name, { url: "https://user:password@example.com/private/path?token=URL_PRIVATE#fragment" }, "ok").text;
    expect(text).toContain("example.com");
    for (const hidden of ["user", "password", "private/path", "URL_PRIVATE", "fragment"]) expect(text).not.toContain(hidden);
    expect(toolPresentation(name, { url: "invalid-private-url?token=SECRET" }, "ok").action.obj).toBeUndefined();
    expect(toolPresentation(name, { url: "file:///private/data" }, "ok").action.obj).toBeUndefined();
  });

  it.each(["vendor__opaque_tool", "__proto__", "constructor"])("keeps unknown %s out of the default label but available for details", name => {
    const result = toolPresentation(name, { description: "RAW_UNKNOWN_DESCRIPTION", secret: "RAW_UNKNOWN_ARGS" }, "ok");
    expect(result.text).toBe("Use tool"); expect(result.category).toBe("other");
    expect(result.rawName).toBe(name);
    expect(result.text).not.toContain("RAW_UNKNOWN");
  });

  it("bounds display fields without splitting unicode or emitting multiline/raw object text", () => {
    const result = toolPresentation("run_shell", { description: `\n  ${"😀".repeat(100)}\n  ` }, "ok");
    expect(Array.from(result.action.obj || "")).toHaveLength(64);
    expect(result.action.obj?.endsWith("…")).toBe(true);
    expect(result.text).not.toMatch(/[\r\n\u0000\uFFFD]/);
    for (const args of [null, [], "PRIVATE", { description: { private: "VALUE" } }])
      expect(toolPresentation("run_shell", args).text).toBe("Run command");
  });

  it("uses the active Chinese dictionary for both action and state", async () => {
    await i18n.changeLanguage("zh");
    const result = toolPresentation("read_file", { path: "/private/会议.md" }, "…", "proposed");
    expect(result.text).toBe("读取文件 · 会议.md");
    expect(result.stateLabel).toBe("待执行");
  });
});

describe("toolPresentation execution evidence", () => {
  it.each([
    ["…", "proposed", "proposed", "Proposed"],
    ["…", "started", "running", "Running"],
    ["…", undefined, "unconfirmed", "Status unconfirmed"],
    ["ok", "proposed", "completed", "Completed"],
    ["error", "started", "failed", "Failed"],
    ["interrupted", "started", "interrupted", "Interrupted"],
    ["denied", "proposed", "declined", "Not allowed"],
    ["hook_blocked", "started", "blocked", "Blocked"],
    ["refused", "started", "blocked", "Blocked"],
    ["unconfirmed", "started", "unconfirmed", "Status unconfirmed"],
    [undefined, "started", "unconfirmed", "Status unconfirmed"],
    ["unknown-success-like-state", "started", "unconfirmed", "Status unconfirmed"],
  ])("keeps status=%s phase=%s distinct from successful execution", (status, phase, state, stateLabel) => {
    const result = toolPresentation("write_file", { path: "brief.md" }, status, phase as ToolPhase | undefined);
    expect(result.state).toBe(state); expect(result.stateLabel).toBe(stateLabel);
    expect(result.text).toBe("Write file · brief.md");
  });

  it("never infers failure or execution from tool content or a tool's purpose", () => {
    const result = toolPresentation("load_skill", { name: "error-handling", preview: '{"error":"a documentation example"}' }, "ok");
    expect(result.state).toBe("completed"); expect(result.text).toBe("Read skill · error-handling");
    expect(toolPresentation("run_shell", { description: "Command completed" }, "…").state).toBe("unconfirmed");
  });
});

describe("summarizeToolActions", () => {
  const tools = [
    { name: "read_file", args: { path: "a.md" }, status: "ok" },
    { name: "read_file_lines", args: { path: "a.md" }, status: "error" },
    { name: "run_shell", args: { command: "RAW_PRIVATE_COMMAND" }, status: "…", phase: "proposed" as const },
    { name: "todo_write", args: { todos: [] }, status: "unconfirmed" },
    { name: "web_search", args: { query: "RAW_PRIVATE_QUERY" }, status: "ok" },
    { name: "write_file", args: { path: "PRIVATE_PATH.md" }, status: "ok" },
    { name: "run_shell", args: { command: "MORE_PRIVATE_COMMAND" }, status: "error" },
  ];
  it("deduplicates by action kind and counts extra categories rather than calls", () => {
    const result = summarizeToolActions(tools);
    expect(result.categories.map(category => category.id)).toEqual(["readFile", "runCommand", "updatePlan"]);
    expect(result.totalCategories).toBe(5); expect(result.additionalCategories).toBe(2);
    expect(result.text).toBe("Read file · Run command · Update plan · +2 more");
    expect(result.text).not.toContain("PRIVATE");
    expect(result.text).not.toMatch(/Completed|Running|Failed|%|\d+s\b/);
  });
  it("keeps encounter order, clamps the visible count, and leaves empty work empty", () => {
    expect(summarizeToolActions([])).toEqual({ text: "", categories: [], totalCategories: 0, additionalCategories: 0 });
    expect(summarizeToolActions(tools, 1).text).toBe("Read file · +4 more");
    expect(summarizeToolActions(tools, 500).categories).toHaveLength(3);
    expect(summarizeToolActions(tools, Number.NaN).categories).toHaveLength(3);
    expect(summarizeToolActions([{ name: "unknown-a" }, { name: "unknown-b" }]).text).toBe("Use tool");
  });
});
