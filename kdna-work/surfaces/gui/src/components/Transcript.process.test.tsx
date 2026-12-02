import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { initI18n } from "../i18n";
import { Transcript } from "./Transcript";
import type { Item } from "../types";

initI18n();
afterEach(cleanup);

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

it("keeps public progress visible in chronological order while tool details stay folded", () => {
  const items: Item[] = [
    {kind:"user",text:"整理活动说明"},
    {kind:"assistant",text:"我先核对笔记里的时间和费用。"},
    {kind:"tool",id:"read",name:"read_file",args:{path:"活动笔记.txt"},status:"ok"},
    {kind:"assistant",text:"费用已经核对，接下来单独保存修订稿。"},
    {kind:"tool",id:"write",name:"write_file",args:{path:"活动修订稿.md"},status:"ok"},
    {kind:"assistant",text:"修订稿已保存，旧稿保持原样。"},
  ];
  const {container}=render(<Transcript items={items} onApprove={vi.fn()}/>);
  expect(screen.getByText("我先核对笔记里的时间和费用。")).toBeTruthy();
  expect(screen.getByText("费用已经核对，接下来单独保存修订稿。")).toBeTruthy();
  expect(screen.getAllByText("修订稿已保存，旧稿保持原样。")).toHaveLength(1);
  expect(screen.queryAllByTestId("turn-step")).toHaveLength(0);
  const sequence=[...container.querySelectorAll('[data-testid="turn-narration"],summary.stepgroup-head,[data-testid="assistant-answer"]')]
    .map(node=>node.textContent);
  expect(sequence).toHaveLength(5);
  expect(sequence[0]).toContain("我先核对");
  expect(sequence[1]).toContain("读取文件");
  expect(sequence[2]).toContain("接下来");
  expect(sequence[3]).toContain("写入文件");
  expect(sequence[4]).toContain("修订稿已保存");
});

it("keeps failure visible when folded and raw commands behind an accessible detail control", () => {
  const items: Item[] = [
    {kind:"user",text:"核对旧文件"},
    {kind:"tool",id:"read",name:"read_file",args:{path:"旧稿.md"},status:"ok"},
    {kind:"tool",id:"check",name:"run_shell",args:{command:"private-command-sentinel --verbose",description:"核对旧稿是否保留"},status:"error",preview:"No matching file"},
    {kind:"assistant",text:"核对失败，需要处理缺失文件。"},
  ];
  const {container}=render(<Transcript items={items} onApprove={vi.fn()}/>);
  const summary=container.querySelector("summary.stepgroup-head")!;
  expect(summary.textContent).toContain("读取文件");
  expect(summary.textContent).toContain("运行命令");
  expect(summary.textContent).toContain("失败");
  expect(summary.textContent).not.toContain("run_shell");
  expect(container.textContent).not.toContain("private-command-sentinel");
  fireEvent.click(summary);
  expect(screen.getByText("核对旧稿是否保留")).toBeTruthy();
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
