import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { initI18n } from "../i18n";
import { itemsFromMessages } from "../itemsFromMessages";
import { ConversationProgress, Transcript } from "./Transcript";
import type { Item } from "../types";

initI18n();
afterEach(cleanup);

it("shows one current Work state, then a final answer and a bound delivery with history collapsed", () => {
  const items: Item[] = [
    { kind: "user", text: "整理青岛短途行程" },
    { kind: "assistant", text: "旧进度：先确认哪些信息缺失。", hasToolCalls: true },
    { kind: "tool", id: "read", name: "read_file", args: { path: "private-args-sentinel.md" }, status: "ok" },
    { kind: "assistant", text: "已经核对本地说明。", hasToolCalls: true, reasoning: "private-reasoning-sentinel" },
    { kind: "assistant", text: "已经核对本地说明。", hasToolCalls: true },
    { kind: "assistant", text: "路线会按交通时间来安排。", hasToolCalls: true },
    { kind: "question", question: "需要几天？", options: ["三天", "四天"] },
  ];
  const onApprove = vi.fn();
  const overview = <ConversationProgress items={items} pending="question" compacting={false} streaming=""
      todo={[{content:"整理路线", status:"in_progress"}]} running subagents={0} startedAt={null} connected
      readTrace={{ mode: "auto", assets: [] }} />;
  const view = render(<Transcript items={items} onApprove={onApprove} sessionId="trip-qa" replyArtifacts running
    workProgress={{ pending: true, overview }} />);
  const current = screen.getByTestId("turn-progress");
  expect(screen.getByTestId("turn-anchor").nextElementSibling?.contains(current)).toBe(true);
  expect(within(current).getByRole("status").textContent).toContain("需要你补充信息");
  const updates = within(screen.getByTestId("turn-progress-updates")).getAllByRole("listitem");
  expect(updates.map(update => update.textContent)).toEqual(["已经核对本地说明。", "路线会按交通时间来安排。"]);
  expect(screen.queryByText("旧进度：先确认哪些信息缺失。")).toBeNull();
  expect(screen.queryByTestId("turn-step")).toBeNull();
  fireEvent.click(screen.getByTestId("turn-progress-toggle"));
  expect(within(current).getByTestId("turn-read-trace").textContent).toContain("本轮未使用领域判断");
  expect(screen.queryByText("正在读取判断资产…")).toBeNull();
  for (const step of screen.getAllByTestId("turn-process-step")) fireEvent.click(step.querySelector("summary")!);
  expect(view.container.textContent).not.toMatch(/private-(arguments|args|reasoning)-sentinel/);
  expect(screen.getByTestId("turn-step").textContent).toContain("读取文件");
  const write: Item = { kind: "tool", id: "save", name: "write_file", args: { path: "三日行程.md" },
    status: "ok", artifactReplyId: "a".repeat(32), artifactPaths: ["三日行程.md"] };
  const finished: Item[] = [...items.slice(0, -1), { ...items[items.length - 1], answered: true } as Item,
    write, { kind: "assistant", text: "三日行程已经保存。" }];
  view.rerender(<Transcript items={finished} onApprove={onApprove} sessionId="trip-qa" replyArtifacts workProgress={{ pending: false }} />);
  expect(screen.getAllByTestId("assistant-answer")).toHaveLength(1);
  expect(screen.getByTestId("assistant-answer").textContent).toContain("三日行程已经保存。");
  expect(screen.getByTestId("artifact-chip").textContent).toContain("三日行程.md");
  expect(screen.getByTestId("completed-turn-process")).toHaveProperty("open", false);
  expect(screen.queryByTestId("turn-progress")).toBeNull();
});

it("shows a readable live state and keeps raw tool discovery parameters out of the running overview", () => {
  const items: Item[] = [{ kind: "user", text: "做行程" },
    { kind: "tool", id: "search", name: "search_tools", args: { query: "current_time" }, status: "…", phase: "started" }];
  const { container } = render(<ConversationProgress items={items} compacting={false} streaming=""
    todo={[]} running subagents={0} startedAt={null} connected />);
  expect(screen.getByRole("status").textContent).toContain("准备");
  expect(container.textContent).not.toContain("current_time");
  fireEvent.click(screen.getByTestId("turn-progress-toggle"));
  fireEvent.click(screen.getByTestId("turn-process-step").querySelector("summary")!);
  expect(screen.getByTestId("turn-step").textContent).toContain("查找工具");
  expect(screen.queryByRole("button", { name: /查看操作详情/ })).toBeNull();
  expect(container.textContent).not.toContain("current_time");
});

it("reopens a running turn with confirmed stages and no guessed acknowledgment", () => {
  const restored = (status: "ok" | "denied") => itemsFromMessages([
    { role: "user", content: "核对活动安排" },
    { role: "assistant", tool_calls: [{ id: "ask", function: { name: "ask_user", arguments: "{}" } }] },
    { role: "tool", tool_call_id: "ask", content: "private-response-sentinel", _display: { tool_status: status } },
    { role: "assistant", content: "先核对活动日期", tool_calls: [
      { id: "plan", function: { name: "todo_write", arguments: JSON.stringify({
        todos: [{ content: "先核对活动日期", status: "in_progress" }],
      }) } },
    ] },
    { role: "tool", tool_call_id: "plan", content: "saved", _display: { tool_status: "ok" } },
  ]);
  const progress = (status: "ok" | "denied") => <ConversationProgress items={restored(status)} compacting={false}
    streaming="" todo={[]} running subagents={0} startedAt={null} connected />;
  const view = render(progress("denied"));
  const updates = () => within(screen.getByTestId("turn-progress-updates")).getAllByRole("listitem")
    .map(update => update.textContent);
  expect(updates()).toEqual(["计划：先核对活动日期"]);
  view.rerender(progress("ok"));
  expect(updates()).toEqual(["收到你的回复，我会继续处理。", "计划：先核对活动日期"]);
  expect(view.container.textContent).not.toContain("private-response-sentinel");
});

it("keeps restored progress on the accepted task and still shows an unconfirmed later draft", () => {
  const items: Item[] = [
    { kind: "user", text: "已收到的任务" },
    { kind: "tool", id: "read", name: "read_file", args: { path: "source.md" }, status: "…", phase: "started" },
    { kind: "user", text: "还没确认发送的任务", delivery: "unconfirmed" },
  ];
  const overview = <ConversationProgress items={items} compacting={false} streaming=""
    todo={[]} running subagents={0} startedAt={null} connected />;
  const { container } = render(<Transcript items={items} onApprove={vi.fn()} running workProgress={{ pending: false, overview }} />);
  const [accepted, unconfirmed] = screen.getAllByTestId("turn-anchor");
  expect(accepted.nextElementSibling?.contains(screen.getByTestId("turn-progress"))).toBe(true);
  expect(screen.getByTestId("turn-progress").textContent).toContain("读取文件");
  expect(within(unconfirmed).getByTestId("message-unconfirmed")).toBeTruthy();
  expect(container.textContent).not.toContain("source.md");
});

it("keeps operation disclosure scoped to the selected conversation",()=>{
  const task=(name:string):Item[]=>[{kind:'user',text:'Check this task'},
    {kind:'tool',id:'check',name:'run_shell',args:{description:'Check task',command:name},status:'ok'}];
  const {container,rerender}=render(<Transcript sessionId="task-a" items={task('only-task-a-command')} onApprove={vi.fn()}/>);
  fireEvent.click(container.querySelector('summary.stepgroup-head')!);
  fireEvent.click(screen.getByRole('button',{name:/查看操作详情/}));
  expect(container.textContent).toContain('only-task-a-command');
  rerender(<Transcript sessionId="task-b" items={task('only-task-b-command')} onApprove={vi.fn()}/>);
  expect(container.textContent).not.toContain('only-task-a-command');
  expect(container.textContent).not.toContain('only-task-b-command');
  expect(screen.queryByTestId('turn-step')).toBeNull();
});

it("keeps a Work failure and retry visible while the preceding process is collapsed", () => {
  const items: Item[] = [
    { kind: "user", text: "整理行程" },
    { kind: "assistant", text: "先核对公交路线。" },
    { kind: "tool", id: "search", name: "web_search", args: { query: "公交路线" }, status: "error" },
    { kind: "notice", tone: "warn", text: "路线服务暂不可用", retriable: true },
  ];
  const onRetry = vi.fn();
  render(<Transcript items={items} workProgress={{ pending: false }} onApprove={vi.fn()} onRetry={onRetry} />);
  expect(screen.queryByText("先核对公交路线。")).toBeNull();
  expect(screen.getByText("路线服务暂不可用")).toBeTruthy();
  expect(screen.getByTestId("completed-turn-process")).toHaveProperty("open", false);
  fireEvent.click(screen.getByTestId("notice-retry"));
  expect(onRetry).toHaveBeenCalledOnce();
});

it("keeps the completed turn compact and public progress in order inside the process", () => {
  const items: Item[] = [
    {kind:"user",text:"整理活动说明"},
    {kind:"assistant",text:"我先核对笔记里的时间和费用。"},
    {kind:"tool",id:"read",name:"read_file",args:{path:"活动笔记.txt"},status:"ok"},
    {kind:"assistant",text:"费用已经核对，接下来单独保存修订稿。"},
    {kind:"tool",id:"write",name:"write_file",args:{path:"活动修订稿.md"},status:"ok"},
    {kind:"assistant",text:"修订稿已保存，旧稿保持原样。"},
  ];
  render(<Transcript items={items} onApprove={vi.fn()}/>);
  expect(screen.queryByText("我先核对笔记里的时间和费用。")).toBeNull();
  expect(screen.queryByText("费用已经核对，接下来单独保存修订稿。")).toBeNull();
  expect(screen.getAllByText("修订稿已保存，旧稿保持原样。")).toHaveLength(1);
  const process=screen.getByTestId("completed-turn-process");
  fireEvent.click(process.querySelector("summary")!);
  const sequence=screen.getAllByTestId("turn-process-step").map(step=>step.querySelector("summary")!.textContent);
  expect(sequence).toEqual(["我先核对笔记里的时间和费用。","费用已经核对，接下来单独保存修订稿。"]);
  expect(screen.queryAllByTestId("turn-step")).toHaveLength(0);
});

it("keeps the reported failure clear and raw commands behind an accessible detail control", () => {
  const items: Item[] = [
    {kind:"user",text:"核对旧文件"},
    {kind:"tool",id:"read",name:"read_file",args:{path:"旧稿.md"},status:"ok"},
    {kind:"tool",id:"check",name:"run_shell",args:{command:"private-command-sentinel --verbose",description:"核对旧稿是否保留"},status:"error",preview:"No matching file"},
    {kind:"assistant",text:"核对失败，需要处理缺失文件。"},
  ];
  const {container}=render(<Transcript items={items} onApprove={vi.fn()}/>);
  const summary=container.querySelector("summary.stepgroup-head")!;
  expect(screen.getByTestId("assistant-answer").textContent).toContain("核对失败");
  expect(summary.textContent).not.toContain("run_shell");
  expect(container.textContent).not.toContain("private-command-sentinel");
  fireEvent.click(summary);
  const step=screen.getByTestId("turn-process-step").querySelector("summary")!;
  expect(step.textContent).toBe("读取文件 · 运行命令");
  fireEvent.click(step);
  expect(screen.getByText("核对旧稿是否保留")).toBeTruthy();
  expect(screen.getByText("执行失败")).toBeTruthy();
  expect(container.textContent).not.toContain("private-command-sentinel");
  const details=screen.getAllByRole("button",{name:/查看操作详情/});
  expect(details).toHaveLength(2);
  fireEvent.click(details[1]);
  expect(container.textContent).toContain("private-command-sentinel --verbose");
  expect(container.textContent).toContain("No matching file");
});

it("keeps the failure result readable when a long write argument needs truncation", () => {
  const content=`ARGUMENT_START${"x".repeat(20000)}ARGUMENT_END`;
  const preview=`Permission denied sentinel\n${"Additional diagnostic detail.\n".repeat(1000)}RESULT_END`;
  const items:Item[]=[{kind:"user",text:"保存长文稿"},
    {kind:"tool",id:"long-write",name:"write_file",args:{path:"long-draft.md",content},status:"error",preview}];
  const {container}=render(<Transcript items={items} onApprove={vi.fn()}/>);
  expect(container.textContent).not.toContain("ARGUMENT_START");
  expect(container.textContent).not.toContain("Permission denied sentinel");
  fireEvent.click(container.querySelector("summary.stepgroup-head")!);
  expect(container.textContent).not.toContain("Permission denied sentinel");
  fireEvent.click(screen.getByRole("button",{name:/查看操作详情/}));
  const detail=container.querySelector("pre.operation-details")!;
  expect(detail.textContent).toContain("ARGUMENT_START");
  expect(detail.textContent).toContain("Permission denied sentinel");
  // Each large section remains bounded; the arguments cannot consume the result's space.
  expect(detail.textContent).not.toContain("ARGUMENT_END");
  expect(detail.textContent).not.toContain("RESULT_END");
});

it("pairs approval with its exact call id rather than the first same-name tool", () => {
  const items: Item[] = [
    {kind:"user",text:"核对两份稿件"},
    {kind:"approval",toolCallId:"second-call",name:"run_shell",args:{description:"核对第二份稿件"},reason:"",resolved:"once"},
    {kind:"tool",id:"first-call",name:"run_shell",args:{description:"核对第一份稿件"},status:"ok"},
    {kind:"tool",id:"second-call",name:"run_shell",args:{description:"核对第二份稿件"},status:"error"},
  ];
  const {container}=render(<Transcript items={items} onApprove={vi.fn()}/>);
  fireEvent.click(container.querySelector("summary.stepgroup-head")!);
  const rows=screen.getAllByTestId("turn-step");
  expect(rows).toHaveLength(2);
  expect(screen.queryByTestId("turn-ask")).toBeNull();
  expect(rows[0].textContent).toContain("核对第一份稿件");
  expect(within(rows[0]).queryByText("✓ 已批准")).toBeNull();
  expect(rows[1].textContent).toContain("核对第二份稿件");
  expect(within(rows[1]).getByText("✓ 已批准")).toBeTruthy();
  expect(within(rows[1]).getByText("执行失败")).toBeTruthy();
  expect(within(rows[1]).queryByText("已完成")).toBeNull();
  expect(screen.getAllByText("✓ 已批准")).toHaveLength(1);
});

it("keeps legacy and declined approvals separate and reveals denied command bytes only on request", () => {
  const legacy={command:"legacy-private-command",description:"核对旧记录"};
  const denied={command:"denied-private-command --remove-build",description:"清理临时文件"};
  const items: Item[] = [
    {kind:"user",text:"处理旧记录"},
    {kind:"approval",name:"run_shell",args:legacy,reason:"",resolved:"once"},
    {kind:"tool",id:"legacy-call",name:"run_shell",args:legacy,status:"ok"},
    {kind:"approval",toolCallId:"denied-call",name:"run_shell",args:denied,reason:"",resolved:"deny"},
    {kind:"tool",id:"denied-call",name:"run_shell",args:denied,status:"denied"},
  ];
  const {container}=render(<Transcript items={items} onApprove={vi.fn()}/>);
  expect(screen.getByTestId("stepgroup-declined").textContent).toBe("1 次被拒绝");
  expect(container.textContent).not.toContain("private-command");
  fireEvent.click(container.querySelector("summary.stepgroup-head")!);
  const steps=screen.getAllByTestId("turn-step"),asks=screen.getAllByTestId("turn-ask");
  expect(steps).toHaveLength(2); expect(asks).toHaveLength(2);
  for(const step of steps){
    expect(within(step).queryByText("✓ 已批准")).toBeNull();
    expect(within(step).queryByText("✕ 已拒绝")).toBeNull();
  }
  expect(asks[0].textContent).toContain("核对旧记录");
  expect(within(asks[0]).getByText("✓ 已批准")).toBeTruthy();
  expect(within(asks[0]).queryByText("✕ 已拒绝")).toBeNull();
  expect(asks[1].textContent).toContain("清理临时文件");
  expect(within(asks[1]).getByText("✕ 已拒绝")).toBeTruthy();
  expect(within(asks[1]).queryByText("✓ 已批准")).toBeNull();
  expect(container.textContent).not.toContain("private-command");
  const detail=within(asks[1]).getByRole("button",{name:"查看操作详情：运行命令 · 清理临时文件"});
  expect(detail.getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(detail);
  expect(asks[1].textContent).toContain("denied-private-command --remove-build");
  expect(container.textContent).not.toContain("legacy-private-command");
  const close=within(asks[1]).getByRole("button",{name:"收起操作详情：运行命令 · 清理临时文件"});
  expect(close.getAttribute("aria-expanded")).toBe("true");
  fireEvent.click(close);
  expect(container.textContent).not.toContain("private-command");
});

it("does not invent execution for proposed or unconfirmed tools and spins only an explicitly started call", () => {
  const items: Item[] = [
    {kind:"user",text:"检查两份文件"},
    {kind:"assistant",text:"先查看工具是否获准，再核对文件。"},
    {kind:"tool",id:"proposal",name:"run_shell",args:{description:"尚待执行的检查"},status:"…",phase:"proposed"},
    {kind:"tool",id:"unknown",name:"run_shell",args:{description:"未确认状态的检查"},status:"…"},
  ];
  const view=render(<Transcript items={items} onApprove={vi.fn()} running/>);
  expect(screen.queryByTestId("turn-live-line")).toBeNull();
  expect(view.container.querySelector(".spinner")).toBeNull();
  const summary=view.container.querySelector("summary.stepgroup-head")!;
  expect(summary.textContent).toContain("待执行");
  expect(summary.textContent).toContain("状态未确认");
  expect(screen.getByTestId("turn-narration").textContent).toContain("先查看工具是否获准");
  fireEvent.click(summary);
  const rows=screen.getAllByTestId("turn-step");
  expect(rows).toHaveLength(2);
  expect(within(rows[0]).getByText("待执行")).toBeTruthy();
  expect(within(rows[1]).getByText("状态未确认")).toBeTruthy();
  for(const row of rows)expect(within(row).queryByTestId("step-running")).toBeNull();

  view.rerender(<Transcript items={[...items,{kind:"tool",id:"started",name:"run_shell",
    args:{description:"已经开始的检查"},status:"…",phase:"started"}]} onApprove={vi.fn()} running/>);
  const active=screen.getByTestId("turn-live-line");
  expect(active.textContent).toContain("已经开始的检查");
  expect(active.textContent).not.toContain("尚待执行");
  expect(active.textContent).not.toContain("未确认状态");
  const updated=screen.getAllByTestId("turn-step");
  expect(updated).toHaveLength(3);
  expect(within(updated[0]).queryByTestId("step-running")).toBeNull();
  expect(within(updated[1]).queryByTestId("step-running")).toBeNull();
  expect(within(updated[2]).getByTestId("step-running")).toBeTruthy();
  expect(within(updated[2]).getByText("进行中")).toBeTruthy();
  expect(screen.getAllByTestId("step-running")).toHaveLength(1);
});
