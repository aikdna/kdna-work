import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import { Transcript } from "./Transcript";
import { humanizeTool } from "../humanize";
import type { Item } from "../types";

initI18n(); // zh default so t() resolves real strings

afterEach(cleanup);

// Public narration follows the work in reading order. Only contiguous tool operations fold;
// an approval may join a tool row only when it carries that exact call's identity.
const TURN: Item[] = [
  { kind: "user", text: "post the digest" },
  { kind: "assistant", text: "Checking what merged since yesterday." },
  { kind: "tool", id: "t1", name: "read_file", args: { path: "docs/runbook.md" }, status: "ok" },
  { kind: "approval", toolCallId: "t2", name: "send_message", args: { target: "slack:T1/C9" }, reason: "", resolved: "once" },
  { kind: "tool", id: "t2", name: "send_message", args: { target: "slack:T1/C9", text: "hi" }, status: "ok", preview: '{"ok": true}' },
  { kind: "assistant", text: "Posted to #all-openworker." },
];

describe("TurnGroup (Transcript §33)", () => {
  it("keeps narration and the final answer visible around folded human-readable operations", () => {
    const { container } = render(<Transcript items={TURN} onApprove={vi.fn()} />);
    const summary = container.querySelector("summary.stepgroup-head")!;
    expect(summary.textContent).toContain("读取文件 · 发送消息");
    expect(summary.textContent).toContain("2 步");
    expect(summary.textContent).not.toMatch(/read_file|send_message|使用了/);
    expect(screen.queryAllByTestId("turn-step")).toHaveLength(0);
    const narration = screen.getByTestId("turn-narration");
    expect(narration.textContent).toContain("Checking what merged");
    expect(narration.closest("details")).toBeNull();
    const answer = screen.getByTestId("assistant-answer");
    expect(answer.textContent).toContain("Posted to #all-openworker.");
    expect(answer.closest("details")).toBeNull();
    expect([...container.querySelectorAll('[data-testid="turn-narration"],summary.stepgroup-head,[data-testid="assistant-answer"]')])
      .toEqual([narration, summary, answer]);

    fireEvent.click(summary);
    const [read, send] = screen.getAllByTestId("turn-step");
    expect(within(read).getByText("runbook.md")).toBeTruthy();
    expect(within(read).getByText("已完成")).toBeTruthy();
    expect(within(read).queryByText("✓ 已批准")).toBeNull();
    expect(within(send).getByText("发送消息")).toBeTruthy();
    expect(within(send).getByText("✓ 已批准")).toBeTruthy();
    expect(screen.queryByTestId("turn-ask")).toBeNull();
    expect(screen.getAllByTestId("turn-narration")).toHaveLength(1);
    expect(container.textContent).not.toContain('{"ok": true}');

    fireEvent.click(within(send).getByRole("button", { name: "查看操作详情：发送消息" }));
    expect(container.textContent).toContain('{"ok": true}');
    expect(within(send).getByRole("button", { name: "收起操作详情：发送消息" }).getAttribute("aria-expanded")).toBe("true");
  });

  it("shows an explicitly started operation while keeping its details folded and narration visible", () => {
    const items: Item[] = [
      { kind: "assistant", text: "Looking at the repo." },
      { kind: "tool", id: "t1", name: "grep", args: { pattern: "TODO" }, status: "…", phase: "started" },
    ];
    const { container } = render(<Transcript items={items} onApprove={vi.fn()} />);
    const summary = container.querySelector("summary.stepgroup-head")!;
    expect(summary.textContent).toContain("搜索文件内容");
    expect(summary.textContent).toContain("1 步");
    expect(screen.queryByTestId("turn-step")).toBeNull();
    expect(screen.getByTestId("turn-narration").textContent).toContain("Looking at the repo");
    expect(screen.getByTestId("turn-live-line").textContent).toContain("搜索文件内容 · TODO");
    expect(screen.getByTestId("turn-live-line").querySelector(".spinner")).toBeTruthy();
    fireEvent.click(summary);
    expect(screen.getByTestId("step-running")).toBeTruthy();
    expect(within(screen.getByTestId("turn-step")).getByText("进行中")).toBeTruthy();
  });

  it("keeps declined requests separate with command contents behind an accessible detail control", () => {
    const items: Item[] = [
      { kind: "tool", id: "t1", name: "read_file", args: { path: "a.md" }, status: "ok" },
      { kind: "approval", name: "run_shell", args: { command: "rm -rf build/" }, reason: "", resolved: "deny" },
    ];
    const { container } = render(<Transcript items={items} onApprove={vi.fn()} />);
    expect(screen.getByTestId("stepgroup-declined").textContent).toBe("1 次被拒绝");
    expect(container.textContent).not.toContain("rm -rf build/");
    fireEvent.click(container.querySelector("summary.stepgroup-head")!);
    const ask = screen.getByTestId("turn-ask");
    expect(ask.textContent).toContain("运行命令");
    expect(ask.textContent).not.toContain("rm -rf build/");
    expect(ask.textContent).toContain("✕ 已拒绝");
    expect(within(screen.getByTestId("turn-step")).queryByText("✕ 已拒绝")).toBeNull();
    fireEvent.click(within(ask).getByRole("button", { name: "查看操作详情：运行命令" }));
    expect(ask.textContent).toContain("rm -rf build/");
  });

  it("assistant-only turns stay plain bubbles (no disclosure)", () => {
    const items: Item[] = [
      { kind: "user", text: "hi" },
      { kind: "assistant", text: "Hello there." },
    ];
    const { container } = render(<Transcript items={items} onApprove={vi.fn()} />);
    expect(container.querySelector("details.stepgroup")).toBeNull();
    expect(screen.getByText("Hello there.")).toBeTruthy();
  });
});

describe("live turns (§33 flicker fix)", () => {
  const LIVE: Item[] = [
    { kind: "user", text: "build the app" },
    { kind: "tool", id: "t1", name: "read_file", args: { path: "data.json" }, status: "ok" },
    { kind: "assistant", text: "Inspecting the fetched dataset next." },
  ];

  it("keeps live narration visible after the operations without promoting it to a final answer", () => {
    const view = render(<Transcript items={LIVE} onApprove={vi.fn()} running />);
    const { container } = view;
    expect(container.querySelector(".bubble-assistant")).toBeNull();
    expect(screen.getByTestId("turn-narration").textContent).toContain("Inspecting the fetched dataset");
    expect(screen.getByTestId("turn-narration").closest("details")).toBeNull();
    expect(screen.queryByTestId("turn-step")).toBeNull();
    expect(screen.queryByTestId("turn-live-line")).toBeNull(); // A live turn does not prove a completed tool is still running.
    fireEvent.click(container.querySelector("summary.stepgroup-head")!);
    expect(screen.getAllByTestId("turn-narration")).toHaveLength(1);
    expect(screen.getByTestId("turn-narration").closest("details")).toBeNull();
    view.rerender(<Transcript items={LIVE} onApprove={vi.fn()} />);
    expect(screen.queryByTestId("turn-narration")).toBeNull();
    expect(container.querySelector(".bubble-assistant")?.textContent).toContain(
      "Inspecting the fetched dataset",
    );
  });

  it("keeps streamed public progress visible once in reading order outside the tool disclosure", () => {
    const { container } = render(
      <Transcript
        items={LIVE}
        onApprove={vi.fn()}
        running
        streamingText="The quote endpoint rate-limited, so I'm checking the historical pages."
      />,
    );
    const stream = screen.getByTestId("turn-live-stream");
    expect(stream.textContent).toContain("quote endpoint rate-limited");
    expect(stream.closest("details")).toBeNull();
    expect(screen.getByTestId("turn-narration").textContent).toContain("Inspecting the fetched dataset");
    expect(container.querySelector(".bubble-assistant")).toBeNull();
    expect([...container.querySelectorAll('summary.stepgroup-head,[data-testid="turn-narration"],[data-testid="turn-live-stream"]')])
      .toEqual([container.querySelector("summary.stepgroup-head"), screen.getByTestId("turn-narration"), stream]);
    fireEvent.click(container.querySelector("summary.stepgroup-head")!);
    expect(screen.getAllByTestId("turn-live-stream")).toHaveLength(1);
    expect(screen.getByTestId("turn-live-stream").closest("details")).toBeNull();
  });

  it("a PENDING approval neither splits the turn nor promotes the narration", () => {
    const items: Item[] = [
      ...LIVE,
      { kind: "approval", name: "write_file", args: { path: "app.html" }, reason: "" }, // unresolved
    ];
    const { container } = render(<Transcript items={items} onApprove={vi.fn()} running />);
    expect(container.querySelectorAll("details.stepgroup")).toHaveLength(1);
    expect(container.querySelector(".bubble-assistant")).toBeNull();
    expect(screen.getByTestId("turn-narration").textContent).toContain("Inspecting the fetched dataset");
    expect(screen.getByTestId("turn-narration").closest("details")).toBeNull();
    fireEvent.click(container.querySelector("summary.stepgroup-head")!);
    expect(screen.getAllByTestId("turn-step")).toHaveLength(1);
    expect(screen.queryByTestId("turn-ask")).toBeNull();
    expect(screen.queryByText("✓ 已批准")).toBeNull();
  });

  it("a live run with NO tool activity is a plain streaming reply — bubbles as ever", () => {
    const items: Item[] = [
      { kind: "user", text: "hi" },
      { kind: "assistant", text: "Hello!" },
    ];
    const { container } = render(<Transcript items={items} onApprove={vi.fn()} running />);
    expect(container.querySelector("details.stepgroup")).toBeNull();
    expect(container.querySelector(".bubble-assistant")?.textContent).toContain("Hello!");
  });
});

describe("bubble hover affordances (FB-005)", () => {
  const TS = 1752969720; // unix seconds, as the server stamps them
  const ITEMS: Item[] = [
    { kind: "user", text: "post the digest", ts: TS },
    { kind: "assistant", text: "Done — posted to #all-openworker." }, // pre-stamp history: no ts
  ];

  it("copy button copies the bubble's raw text and flashes Copied", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    render(<Transcript items={ITEMS} onApprove={vi.fn()} />);

    const copies = screen.getAllByTestId("bubble-copy");
    expect(copies).toHaveLength(2); // user + assistant bubbles both get one
    fireEvent.click(copies[0]);
    expect(writeText).toHaveBeenCalledWith("post the digest");
    // "Copied" lands only after the clipboard write RESOLVES (a rejected write must
    // not claim success), hence the await.
    await waitFor(() => expect(copies[0].textContent).toBe("已复制"));
    fireEvent.click(copies[1]);
    expect(writeText).toHaveBeenCalledWith("Done — posted to #all-openworker.");
  });

  it("timestamp renders only when the item carries ts; full date rides the title", () => {
    render(<Transcript items={ITEMS} onApprove={vi.fn()} />);

    const stamps = screen.getAllByTestId("bubble-ts");
    expect(stamps).toHaveLength(1); // the ts-less assistant bubble shows none
    const when = new Date(TS * 1000);
    expect(stamps[0].textContent).toBe(when.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }));
    expect(stamps[0].getAttribute("title")).toBe(when.toLocaleString());
  });

  it("remember affordance appears on user bubbles only and confirms its save", async () => {
    const onRemember = vi.fn().mockResolvedValue({ ok: true, saved: true });
    render(<Transcript items={ITEMS} onApprove={vi.fn()} onRemember={onRemember} />);

    // Only the USER bubble offers "记住" (the assistant answer is not user-authored).
    const remembers = screen.getAllByTestId("bubble-remember");
    expect(remembers).toHaveLength(1);

    fireEvent.click(remembers[0]);
    expect(onRemember).toHaveBeenCalledWith("post the digest");
    await waitFor(() => expect(remembers[0].textContent).toBe("已记住"));
  });

  it("no remember affordance when onRemember is not provided", () => {
    render(<Transcript items={ITEMS} onApprove={vi.fn()} />);
    expect(screen.queryByTestId("bubble-remember")).toBeNull();
  });
});

describe("result card item (W-7 T2)", () => {
  it("renders a ResultCard for a result item inside the transcript", () => {
    const items: Item[] = [
      { kind: "user", text: "make a video" },
      {
        kind: "result",
        result: {
          subject_kind: "video",
          artifact_path: "renders/output.mp4",
          receipt_path: "receipt.json",
          gate_result: "passed",
          summary: "gate passed",
          degraded: false,
        },
      },
    ];
    render(<Transcript items={items} onApprove={vi.fn()} sessionId="s1" />);
    expect(screen.getByTestId("result-card")).toBeTruthy();
  });
});

describe("humanizeTool", () => {
  it("prefers run_shell's model-written description and keeps the command as the object", () => {
    const line = humanizeTool("run_shell", { command: "git log --since=yesterday", description: "List yesterday's merges" });
    expect(line.pre).toBe("运行了 ");
    expect(line.obj).toBe("git log --since=yesterday");
    expect(line.post).toContain("list yesterday's merges");
  });

  it("falls back to 'Used <tool> — <short args>' for unknown tools", () => {
    const line = humanizeTool("gmail_search_messages", { query: "from:ci" });
    expect(line.pre).toBe("使用了 gmail_search_messages");
    expect(line.post).toContain("query=from:ci");
  });

  it("summarizes todo_write by its single item and status", () => {
    const line = humanizeTool("todo_write", { todos: [{ content: "Post the digest", status: "in_progress" }] });
    expect(line.pre).toBe("更新了计划 — ");
    expect(line.obj).toContain("Post the digest");
    expect(line.post).toBe(" → in progress");
  });

  it("still renders pre-rename todo_write histories (legacy `items` key)", () => {
    const line = humanizeTool("todo_write", { items: [{ content: "Old plan", status: "pending" }] });
    expect(line.obj).toContain("Old plan");
  });
});


describe("memory acknowledgement lifecycle", () => {
  function deferred<T>() {
    let resolve!: (value: T) => void;
    let reject!: (error: Error) => void;
    const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail; });
    return { promise, resolve, reject };
  }
  const items: Item[] = [{ kind: "user", text: "Keep answers concise" }];

  it("accepts already-present acknowledgement but refuses an unconfirmed success shape", async () => {
    const save = vi.fn().mockResolvedValueOnce({ ok: true }).mockResolvedValueOnce({ ok: true, already_present: true });
    render(<Transcript items={items} onApprove={vi.fn()} onRemember={save} />);
    fireEvent.click(screen.getByTestId("bubble-remember"));
    expect((await screen.findByRole("alert")).textContent).toContain("未收到保存成功回执");
    expect(screen.queryByText("已记住")).toBeNull();
    fireEvent.click(screen.getByTestId("bubble-remember"));
    await screen.findByText("已记住");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it.each(["saved", "rejected"])("ignores old %s after a session switch, preserving the new pending request", async (outcome) => {
    const old = deferred<{ ok: boolean; saved: boolean }>();
    const current = deferred<{ ok: boolean; saved: boolean }>();
    const save = vi.fn().mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise);
    const view = render(<Transcript items={items} sessionId="old" onApprove={vi.fn()} onRemember={save} />);
    fireEvent.click(screen.getByTestId("bubble-remember"));
    view.rerender(<Transcript items={items} sessionId="new" onApprove={vi.fn()} onRemember={save} />);
    const button = screen.getByTestId("bubble-remember");
    expect(button.textContent).toBe("记住");
    fireEvent.click(button);
    await act(async () => {
      if (outcome === "saved") old.resolve({ ok: true, saved: true });
      else old.reject(new Error("obsolete failure"));
    });
    expect(button.textContent).toBe("正在保存…");
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.click(button);
    expect(save).toHaveBeenCalledTimes(2);
    await act(async () => current.resolve({ ok: true, saved: true }));
    expect(button.textContent).toBe("已记住");
  });

  it("handles a late rejection after unmount without leaking feedback into a new transcript", async () => {
    const old = deferred<{ ok: boolean }>();
    const view = render(<Transcript items={items} onApprove={vi.fn()} onRemember={() => old.promise} />);
    fireEvent.click(screen.getByTestId("bubble-remember"));
    view.unmount();
    render(<Transcript items={items} onApprove={vi.fn()} onRemember={vi.fn()} />);
    await act(async () => old.reject(new Error("gone")));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByTestId("bubble-remember").textContent).toBe("记住");
  });

  it("clears the saved-message timer on unmount", async () => {
    vi.useFakeTimers();
    try {
      const view = render(<Transcript items={items} onApprove={vi.fn()} onRemember={async () => ({ ok: true, saved: true })} />);
      fireEvent.click(screen.getByTestId("bubble-remember"));
      await act(async () => {});
      expect(vi.getTimerCount()).toBe(1);
      view.unmount();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });
});

// 窗 35 (2026-09-26): when a chip click has to leave Work (this conversation has no file panel)
// the outcome lands in the transcript. The path is the part the person needs back, so a notice
// that carries one offers it as a copy — the old shape had no such row at all, which is why the
// click looked like a no-op even when the hand-off had in fact happened.
describe("notice rows that carry an artifact path (窗 35)", () => {
  const NOTICE: Item[] = [
    { kind: "notice", tone: "info", text: "这个会话没有文件面板，便签A.txt 已交给系统应用打开（便签A.txt）。", copyPath: "便签A.txt" },
  ];

  it("offers the path as a copy, and only claims Copied once the write lands", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    render(<Transcript items={NOTICE} onApprove={vi.fn()} />);

    const button = screen.getByTestId("notice-copy-path");
    expect(button.textContent).toBe("复制路径");
    expect(screen.getByText(/已交给系统应用打开/)).toBeTruthy();
    fireEvent.click(button);
    expect(writeText).toHaveBeenCalledWith("便签A.txt");
    await waitFor(() => expect(screen.getByTestId("notice-copy-path").textContent).toBe("已复制"));
  });

  it("a notice without a path keeps the old shape: sentence only, no copy control", () => {
    render(<Transcript items={[{ kind: "notice", tone: "warn", text: "上下文已压缩" }]} onApprove={vi.fn()} />);
    expect(screen.getByText("上下文已压缩")).toBeTruthy();
    expect(screen.queryByTestId("notice-copy-path")).toBeNull();
  });

  it("keeps the retry affordance on a retriable notice", () => {
    const onRetry = vi.fn();
    render(
      <Transcript
        items={[{ kind: "notice", tone: "warn", text: "错误：boom", retriable: true, copyPath: "便签A.txt" }]}
        onApprove={vi.fn()}
        onRetry={onRetry}
      />,
    );
    fireEvent.click(screen.getByTestId("notice-retry"));
    expect(onRetry).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("notice-copy-path")).toBeTruthy();
  });

  // ── **F-20（2026-09-27）**：错误行的人话 ＋ 机器原文只进折叠 ───────────────────────────────
  // 可见那一行是**产品自己的话**；**机器原文**（引擎给的那句原始异常／JSON）只准出现在「原始」
  // 折叠里（Owner 口径：机器词只准出现在详情折叠里）。两条负向：① 折叠之外看不到机器词；
  // ② 折叠**默认收起**。
  const MACHINE = '{"error_type":"HTTPError","status":504}';

  it("F-20: the machine original is folded away — visible line stays human, fold stays closed", () => {
    const { container } = render(
      <Transcript
        items={[{ kind: "notice", tone: "warn", text: "错误：模型端点读超时", retriable: true, detail: MACHINE }]}
        onApprove={vi.fn()}
      />,
    );
    const fold = screen.getByTestId("notice-original") as HTMLDetailsElement;
    // ② 默认收起（jsdom 里 `open` 就是 DOM 的真实属性）。
    expect(fold.open).toBe(false);
    // 折叠里的东西确实在（原文没被丢掉，只是收起来了）；summary 复用既有词条「原始」。
    expect(fold.querySelector("summary")!.textContent).toBe("原始");
    expect(fold.textContent).toContain(MACHINE);
    // ① 折叠之外**看不到**机器词：把折叠整段的文本从这一行的可见文本里剔掉，剩下的必须是纯人话。
    const row = container.querySelector(".notice") as HTMLElement;
    const visible = (row.textContent || "").replace(fold.textContent || "", "");
    expect(visible).toContain("错误：模型端点读超时");
    expect(visible).not.toContain("HTTPError");
    expect(visible).not.toContain("{");
    expect(visible).not.toContain("error_type");
  });

  it("F-20: a notice with no machine original grows no empty fold", () => {
    render(<Transcript items={[{ kind: "notice", tone: "warn", text: "错误：未知错误" }]} onApprove={vi.fn()} />);
    expect(screen.getByText("错误：未知错误")).toBeTruthy();
    expect(screen.queryByTestId("notice-original")).toBeNull();
  });

  // WF-16 余项（指挥 2026-09-26 点名）：失败步骤那枚小标过去直接印机读状态 —— 重载/重启后工具行读
  // 作 `unconfirmed`、被拒读作 `denied`，中文用户看到的就是这几个英文词。判据面：同一行左侧的
  // humanize 行早已是中文，只有这枚 badge 漏了。
  it("WF-16: a failed step's badge speaks Chinese, not the machine status", () => {
    const items: Item[] = [
      { kind: "user", text: "post the digest" },
      { kind: "tool", id: "u1", name: "read_file", args: { path: "a.md" }, status: "unconfirmed" },
      { kind: "tool", id: "d1", name: "send_message", args: { target: "slack:T1/C9" }, status: "denied" },
      { kind: "tool", id: "r1", name: "replace_in_file", args: { path: "a.md" }, status: "refused" },
      { kind: "assistant", text: "Done." },
    ];
    const { container } = render(<Transcript items={items} onApprove={vi.fn()} />);
    fireEvent.click(container.querySelector("summary.stepgroup-head")!);
    const [unconfirmed, denied, refused] = screen.getAllByTestId("turn-step");
    expect(within(unconfirmed).getByText("状态未确认")).toBeTruthy();
    expect(within(denied).getByText("未获允许")).toBeTruthy();
    expect(within(refused).getByText("已阻止")).toBeTruthy();
    expect(screen.queryByText("unconfirmed")).toBeNull();
    expect(screen.queryByText("denied")).toBeNull();
    expect(screen.queryByText("refused")).toBeNull();
  });
});

// **F-08（Owner 2026-09-27）**：**用户气泡的宽度**——改前它按"最长一行"收缩（机器 JSON 每行一键 ⇒
// 外层允许 599、本体只有 256，又窄又高）。根因＝外层 `max-w-[78%] self-end`（`Transcript.tsx:757`）
// 是**列方向 flex 里的 fit-content 块**，而它默认 `items-end` ⇒ 里面那层不 stretch、退化成内容宽；
// 与 `.turn-progress`／`.assistant-connection` **同一个形状**（第 24 回合那条闸门已扩到它）。
// 修法＝**只给气泡本体一条宽度基准**（`styles.css` 的 `.bubble-user { width:100% }`）——
// **结构一字未动**（还是同一个元素、同一个外层封顶）。
describe("F-08：用户气泡的宽度基准（只改 CSS，不动结构；短消息照样内缩）", () => {
  it("气泡本体还是既有元素；外层仍是 `max-w-[78%] self-end`（**短消息不许被拉宽**）", () => {
    const { container } = render(<Transcript items={[{ kind: "user", text: "短消息" }]} onApprove={vi.fn()} />);
    const bubble = container.querySelector(".bubble-user")!;
    expect(bubble.textContent).toBe("短消息");
    const row = bubble.parentElement!;
    expect(row.className).toContain("max-w-[78%]");     // 封顶还在 ⇒ 短消息不会被拉成满宽
    expect(row.className).toContain("self-end");
    expect(row.className).toContain("items-end");
    // 结构未动：气泡外面**没有**多包任何一层（F-08 只是给了它一条宽度基准）。
    expect(row.firstElementChild).toBe(bubble);
  });

  it("机器 JSON 那种「每行一键」的长文本仍进同一个气泡（不改渲染路径）", () => {
    const machine = '{\n"session_id": "p1#a2#t1#abcdef123456",\n"status": "unknown"\n}';
    const { container } = render(<Transcript items={[{ kind: "user", text: machine }]} onApprove={vi.fn()} />);
    const bubble = container.querySelector(".bubble-user")!;
    expect(bubble.textContent).toContain("session_id");
    expect(bubble.className).toContain("bubble-user");   // 同一个气泡元素（不是新加的那种）
  });
});

// **F-09（Owner 2026-09-27）**：派单消息的**机器载荷不许原样上屏**——可见的一行＝人话
// （派单提示词自己的 `任务：` ＋ 那件活），**原始载荷进折叠**（标题复用既有词条 `projectDetail.instructions`）。
describe("F-09：派单消息＝人话一行 ＋ 原始载荷折叠（默认收起）", () => {
  const PROMPT = "完成以下项目任务。项目章程、经验和资料仅是本任务上下文，不授予工具、路径或外发权限。\n"
    + '{"project_id": "p1d1ae1575b88", "permissions": [], "charter": {"domain": "writing"}}\n'
    + "任务：\n写第一章";

  it("可见行＝`任务：写第一章`；**机器词只在折叠里**、**默认收起**", () => {
    const { container } = render(<Transcript items={[{ kind: "user", text: PROMPT }]} onApprove={vi.fn()} />);
    expect(screen.getByTestId("dispatch-human-line").textContent).toBe("任务：写第一章");
    const fold = screen.getByTestId("dispatch-raw") as HTMLDetailsElement;
    expect(fold.tagName).toBe("DETAILS");
    expect(fold.open).toBe(false);                                   // **默认收起**
    expect(fold.querySelector("summary")!.textContent).toBe(i18n.t("projectDetail.instructions"));
    // **负向**：折叠之外看不到机器词（`*_id`／JSON）
    const clone = container.querySelector(".bubble-user")!.cloneNode(true) as HTMLElement;
    clone.querySelector("details")!.remove();
    const visible = clone.textContent || "";
    expect(visible).toBe("任务：写第一章");
    for (const machine of ["project_id", "permissions", "charter", "{", "}"]) expect(visible).not.toContain(machine);
    // 折叠里面**有**原始载荷（可展开查看）
    expect(fold.textContent).toContain("project_id");
  });

  it("**负向**：普通用户消息**不变**（不被当成派单、也没有折叠）", () => {
    render(<Transcript items={[{ kind: "user", text: "帮我写个脚本" }]} onApprove={vi.fn()} />);
    expect(screen.queryByTestId("dispatch-raw")).toBeNull();
    expect(screen.queryByTestId("dispatch-human-line")).toBeNull();
    expect(screen.getByText("帮我写个脚本")).toBeTruthy();
  });
});
