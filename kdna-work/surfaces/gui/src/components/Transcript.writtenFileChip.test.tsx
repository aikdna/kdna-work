// 门⑥ `followup-deliverable-accessible`（2026-09-26 fail）：turn 真的写出了文件，会话里必须有
// **可点开的入口**，而不是只靠模型自己记得写 `[name](artifact:path)`。
// 本测试钉住形状：写文件的工具行自己带一枚 chip，且点它派发既有的取件事件。
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { initI18n } from "../i18n";
import { itemsFromMessages } from "../itemsFromMessages";
import { applyToolCompletion, applyToolProposal } from "../sessionRecovery";
import { OPEN_ARTIFACT_EVENT } from "./Markdown";
import { Transcript } from "./Transcript";
import type { Item } from "../types";

initI18n();
afterEach(cleanup);

const turn = (tool: any): Item[] => [
  { kind: "user", text: "把培训材料写出来" },
  tool,
  { kind: "assistant", text: "三份都写好了。" },
];

describe("a file this turn wrote is clickable in the conversation", () => {
  it("write_file(ok) puts a chip on its own row and the chip dispatches the open event", () => {
    const items = turn({
      kind: "tool", id: "t1", name: "write_file",
      args: { path: "培训材料/讲义.md" }, status: "ok",
    });
    const { container } = render(<Transcript items={items} onApprove={vi.fn()} />);
    fireEvent.click(container.querySelector("summary.stepgroup-head")!);
    fireEvent.click(screen.getByTestId("turn-process-step").querySelector("summary")!);

    const chips = screen.getAllByTestId("artifact-chip");
    expect(chips).toHaveLength(1);
    expect(chips[0].textContent).toContain("讲义.md");

    const opened: string[] = [];
    const onOpen = (e: any) => opened.push(e.detail?.path);
    window.addEventListener(OPEN_ARTIFACT_EVENT, onOpen);
    try {
      fireEvent.click(chips[0]);
    } finally {
      window.removeEventListener(OPEN_ARTIFACT_EVENT, onOpen);
    }
    expect(opened).toEqual(["培训材料/讲义.md"]);
  });

  it("apply_patch names every file it adds or updates (and never a deleted one)", () => {
    const items = turn({
      kind: "tool", id: "t2", name: "apply_patch",
      args: { patch: "*** Add File: 培训材料/练习册.md\n+x\n*** Update File: 培训材料/维护说明.md\n-y\n+z\n*** Delete File: 培训材料/旧版.md\n" },
      status: "ok",
    });
    const { container } = render(<Transcript items={items} onApprove={vi.fn()} />);
    fireEvent.click(container.querySelector("summary.stepgroup-head")!);
    fireEvent.click(screen.getByTestId("turn-process-step").querySelector("summary")!);
    const labels = screen.getAllByTestId("artifact-chip").map((c) => c.textContent);
    expect(labels).toHaveLength(2);
    expect(labels.join(" ")).toContain("练习册.md");
    expect(labels.join(" ")).toContain("维护说明.md");
  });

  it.each(["live", "reopened"])("opens the exact script output in a %s session before a final reply", mode => {
    const replyId = "a".repeat(32);
    const path = "exports/handoff.md";
    const proposal = { tool_call_id: "shell", name: "run_shell", arguments: { command: "python report.py" } };
    const user = { kind: "user" as const, text: "生成交接报告" };
    const items = mode === "live"
      ? applyToolCompletion(applyToolProposal([user], proposal), {
          ...proposal, status: "ok", artifact_reply_id: replyId, artifact_paths: [path],
        })
      : itemsFromMessages([
          { role: "user", content: user.text },
          { role: "assistant", tool_calls: [{ id: "shell", function: { name: "run_shell", arguments: "{}" } }] },
          { role: "tool", tool_call_id: "shell", content: "saved",
            _display: { tool_status: "ok" }, artifact_reply_id: replyId, artifact_paths: [path] },
        ]);
    const { container } = render(<Transcript items={items} sessionId="code-session" replyArtifacts onApprove={vi.fn()} />);
    const disclosure = container.querySelector<HTMLDetailsElement>("details.stepgroup")!;
    expect(disclosure.open).toBe(false);
    const collapsedChip = screen.getByTestId("artifact-chip");
    expect(disclosure.contains(collapsedChip)).toBe(false);
    const onOpen = vi.fn();
    window.addEventListener(OPEN_ARTIFACT_EVENT, onOpen);
    try {
      fireEvent.click(collapsedChip);
      expect(disclosure.open).toBe(false);
      fireEvent.click(disclosure.querySelector("summary")!);
      expect(disclosure.open).toBe(true);
      expect(disclosure.contains(screen.getByTestId("artifact-chip"))).toBe(true);
      fireEvent.click(screen.getByTestId("artifact-chip"));
      expect(onOpen).toHaveBeenCalledTimes(2);
      const exactVersion = expect.objectContaining({
        detail: expect.objectContaining({ path, sessionId: "code-session", replyId }),
      });
      expect(onOpen).toHaveBeenNthCalledWith(1, exactVersion);
      expect(onOpen).toHaveBeenNthCalledWith(2, exactVersion);
    } finally {
      window.removeEventListener(OPEN_ARTIFACT_EVENT, onOpen);
    }
  });

  it("keeps an unfinished earlier delivery accessible after a later user turn is answered", () => {
    const earlierReply = "a".repeat(32);
    const laterReply = "b".repeat(32);
    const answerReply = "c".repeat(32);
    const path = "exports/handoff.md";
    const items = itemsFromMessages([
      { role: "user", content: "生成交接看板" },
      { role: "assistant", content: "先生成预览。", tool_calls: [{ id: "first-shell", function: { name: "run_shell", arguments: "{}" } }] },
      { role: "tool", tool_call_id: "first-shell", content: "saved", _display: { tool_status: "ok" },
        artifact_reply_id: earlierReply, artifact_paths: [path] },
      { role: "assistant", content: "再查看项目状态。", tool_calls: [{ id: "check", function: { name: "git_status", arguments: "{}" } }] },
      { role: "tool", tool_call_id: "check", content: "checked", _display: { tool_status: "ok" } },
      { role: "user", content: "修订看板里的编号" },
      { role: "assistant", tool_calls: [{ id: "second-shell", function: { name: "run_shell", arguments: "{}" } }] },
      { role: "tool", tool_call_id: "second-shell", content: "saved", _display: { tool_status: "ok" },
        artifact_reply_id: laterReply, artifact_paths: [path] },
      { role: "assistant", content: "[修订后的看板](artifact:exports/handoff.md)", artifact_reply_id: answerReply,
        artifact_linked_writes: [{ path, tool_path: path, tool_reply_id: laterReply }] },
    ]);
    render(<Transcript items={items} sessionId="code-session" replyArtifacts onApprove={vi.fn()} />);

    const chips = screen.getAllByTestId("artifact-chip");
    expect(chips).toHaveLength(2);
    expect(screen.getByTestId("assistant-answer").contains(chips[1])).toBe(true);
    const onOpen = vi.fn();
    window.addEventListener(OPEN_ARTIFACT_EVENT, onOpen);
    try {
      fireEvent.click(chips[0]);
      fireEvent.click(chips[1]);
      expect(onOpen.mock.calls.map(([event]) => event.detail.replyId)).toEqual([earlierReply, answerReply]);
    } finally {
      window.removeEventListener(OPEN_ARTIFACT_EVENT, onOpen);
    }
  });

  const report = "exports/周报.md";
  const detail = "exports/明细.csv";
  const reportLink = `[周报](artifact:${report})`;
  it.each([
    { name: "interrupted", files: [report], answer: "", matches: [], expected: [report] },
    { name: "answer with ordinary text", files: [report], answer: "周报已经写好。", matches: [], expected: [report] },
    { name: "same version actually linked", files: [report], answer: reportLink, matches: [report], expected: [report] },
    { name: "one of two deliveries linked", files: [report, detail], answer: reportLink, matches: [report], expected: [report, detail] },
    { name: "a Markdown code example", files: [report], answer: "`" + reportLink + "`", matches: [report], expected: [report] },
    { name: "a bare artifact address", files: [report], answer: `artifact:${report}`, matches: [report], expected: [report] },
    { name: "a Markdown comment", files: [report], answer: `<!-- ${reportLink} -->`, matches: [report], expected: [report] },
  ])("shows each available delivery exactly once with $name", ({files, answer, matches, expected}) => {
    const toolReply = "d".repeat(32), answerReply = "e".repeat(32);
    const items = itemsFromMessages([
      { role: "user", content: "生成周报" },
      { role: "assistant", tool_calls: [{ id: "build", function: { name: "run_shell", arguments: "{}" } }] },
      { role: "tool", tool_call_id: "build", content: "saved", _display: { tool_status: "ok" },
        artifact_reply_id: toolReply, artifact_paths: files },
      ...(answer ? [{ role: "assistant", content: answer, artifact_reply_id: answerReply,
        artifact_linked_writes: matches.map(path => ({ path, tool_path: path, tool_reply_id: toolReply })) }] : []),
    ]);
    const { container } = render(<Transcript items={items} sessionId="saved-work" replyArtifacts onApprove={vi.fn()} />);
    expect(container.querySelector<HTMLDetailsElement>("details.stepgroup")?.open).toBe(false);
    expect(screen.getAllByTestId("artifact-chip").map(chip => chip.getAttribute("title"))).toEqual(expected);
    const replies = screen.queryByTestId("assistant-answer")?.querySelectorAll('[data-testid="artifact-chip"]');
    expect(replies?.length ?? 0).toBe(answer === reportLink ? 1 : 0);
  });

  it("shows the linked delivery once and keeps earlier versions in the process", () => {
    const firstWrite = "a".repeat(32), secondWrite = "b".repeat(32), answerReply = "c".repeat(32);
    const items: Item[] = [
      { kind: "user", text: "写出周报，两次保存" },
      { kind: "tool", id: "first", name: "run_shell", args: {}, status: "ok", artifactPaths: [report], artifactReplyId: firstWrite },
      { kind: "tool", id: "second", name: "run_shell", args: {}, status: "ok", artifactPaths: [report], artifactReplyId: secondWrite },
      { kind: "assistant", text: reportLink, artifactReplyId: answerReply,
        artifactLinkedWrites: [{ path: report, tool_path: report, tool_reply_id: secondWrite }] },
    ];
    render(<Transcript items={items} sessionId="saved-work" replyArtifacts onApprove={vi.fn()} />);
    const open = vi.fn();
    window.addEventListener(OPEN_ARTIFACT_EVENT, open);
    try {
      fireEvent.click(screen.getByTestId("artifact-chip"));
      expect(open.mock.calls.map(([event]) => event.detail.replyId)).toEqual([answerReply]);

      fireEvent.click(screen.getByTestId("completed-turn").querySelector("summary")!);
      for (const summary of screen.getByTestId("completed-turn").querySelectorAll("details details > summary")) {
        fireEvent.click(summary);
      }
      const earlier = screen.getAllByTestId("artifact-chip").filter(chip => !screen.getByTestId("assistant-answer").contains(chip));
      earlier.forEach(chip => fireEvent.click(chip));
      expect(open.mock.calls.map(([event]) => event.detail.replyId)).toContain(firstWrite);
    } finally {
      window.removeEventListener(OPEN_ARTIFACT_EVENT, open);
    }
  });

  it("uses a visible narration link to the exact version while a later operation is pending", () => {
    const toolReply = "d".repeat(32), answerReply = "e".repeat(32);
    const items: Item[] = [
      { kind: "user", text: "生成周报并检查" },
      { kind: "tool", id: "write", name: "run_shell", args: {}, status: "ok", artifactPaths: [report], artifactReplyId: toolReply },
      { kind: "assistant", text: reportLink, artifactReplyId: answerReply,
        artifactLinkedWrites: [{ path: report, tool_path: report, tool_reply_id: toolReply }] },
      { kind: "tool", id: "check", name: "read_file", args: { path: report }, status: "…" },
    ];
    render(<Transcript items={items} sessionId="saved-work" replyArtifacts running onApprove={vi.fn()} />);
    expect(screen.queryByTestId("assistant-answer")).toBeNull();
    expect(screen.getByTestId("turn-narration").contains(screen.getByTestId("artifact-chip"))).toBe(true);
  });

  it("opens a saved file write by exact version while a legacy write stays under the disclosure", () => {
    const path = "exports/handoff.md";
    const replyId = "c".repeat(32);
    const items = itemsFromMessages([
      { role: "user", content: "生成交接报告" },
      { role: "assistant", tool_calls: [
        { id: "bound-write", function: { name: "write_file", arguments: JSON.stringify({ path }) } },
        { id: "legacy-write", function: { name: "write_file", arguments: JSON.stringify({ path: "exports/old.md" }) } },
      ] },
      { role: "tool", tool_call_id: "bound-write", content: "saved", _display: { tool_status: "ok" }, artifact_reply_id: replyId },
      { role: "tool", tool_call_id: "legacy-write", content: "saved", _display: { tool_status: "ok" } },
    ]);
    const { container } = render(<Transcript items={items} sessionId="saved-work" replyArtifacts onApprove={vi.fn()} />);
    const chip = screen.getByTestId("artifact-chip");
    expect(chip.getAttribute("title")).toBe(path);
    const onOpen = vi.fn();
    window.addEventListener(OPEN_ARTIFACT_EVENT, onOpen);
    try {
      fireEvent.click(chip);
      expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({
        detail: { path, sessionId: "saved-work", replyId },
      }));
    } finally {
      window.removeEventListener(OPEN_ARTIFACT_EVENT, onOpen);
    }
    fireEvent.click(container.querySelector("summary.stepgroup-head")!);
    expect(screen.getAllByTestId("artifact-chip").map(button => button.getAttribute("title"))).toEqual([path, "exports/old.md"]);
  });

  it("does not surface an unproven write while its user turn lacks an answer", () => {
    const path = "draft.md";
    const tool = { kind: "tool", id: "shell", name: "run_shell", args: { command: "python report.py" },
      artifactPaths: [path] } as const;
    const items: Item[] = [
      { kind: "user", text: "生成交接报告" },
      { ...tool, id: "unbound", status: "ok", artifactPaths: [path] },
      { ...tool, id: "failed", status: "error", artifactPaths: [path], artifactReplyId: "a".repeat(32) },
      { ...tool, id: "stdout-only", status: "ok", artifactPaths: [], artifactReplyId: "b".repeat(32), preview: path },
    ];
    render(<Transcript items={items} sessionId="code-session" replyArtifacts onApprove={vi.fn()} />);
    expect(screen.queryAllByTestId("artifact-chip")).toHaveLength(0);
  });

  it("no chip when the write failed, and none for a tool that writes nothing", () => {
    const failed = turn({
      kind: "tool", id: "t3", name: "write_file",
      args: { path: "培训材料/失败.md" }, status: "error",
    });
    const { container } = render(<Transcript items={failed} onApprove={vi.fn()} />);
    fireEvent.click(container.querySelector("summary.stepgroup-head")!);
    fireEvent.click(screen.getByTestId("turn-process-step").querySelector("summary")!);
    expect(screen.queryAllByTestId("artifact-chip")).toHaveLength(0);
    cleanup();

    const readOnly = turn({
      kind: "tool", id: "t4", name: "read_file", args: { path: "培训材料/讲义.md" }, status: "ok",
    });
    const second = render(<Transcript items={readOnly} onApprove={vi.fn()} />);
    fireEvent.click(second.container.querySelector("summary.stepgroup-head")!);
    fireEvent.click(screen.getByTestId("turn-process-step").querySelector("summary")!);
    expect(screen.queryAllByTestId("artifact-chip")).toHaveLength(0);
    cleanup();

    const unboundShell = turn({
      kind: "tool", id: "t5", name: "run_shell",
      args: { command: "python report.py --output draft.md" }, status: "ok", artifactPaths: ["draft.md"],
    });
    const third = render(<Transcript items={unboundShell} sessionId="code-session" replyArtifacts onApprove={vi.fn()} />);
    fireEvent.click(third.container.querySelector("summary.stepgroup-head")!);
    expect(screen.queryAllByTestId("artifact-chip")).toHaveLength(0);
  });
});
