import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ApprovalCard } from "./ApprovalCard";
import { InboxItemCard } from "./InboxItemCard";
import { initI18n } from "../i18n";
import type { Item } from "../types";
import type { InboxItem } from "../api";

initI18n(); // zh default — the product's primary voice

type ApprovalItem = Extract<Item, { kind: "approval" }>;

const RUN_TASK = { id: "task-1", title: "Weekly digest" };

const sendApproval = (extra: Partial<ApprovalItem> = {}): ApprovalItem => ({
  kind: "approval",
  name: "send_message",
  args: { target: "slack:T1/C1", text: "digest" },
  reason: "requires approval",
  category: "messaging",
  ...extra,
});

afterEach(cleanup);

const plannedRequest = (sourceSession="p123456789abc#j-coordinator#conversation") => sendApproval({
  name:"start_planned_project_task", category:"project", reason:"project_planned_task_judgment_selection_required",
  args:{task_id:"t-exact",expected_assignee:"j-author",expected_attempt:""},
  prompt:{prompt_id:"plan-judgment-request",prompt_kind:"approval",session_id:sourceSession},
});

it("sends a named judgment request to the same project task and offers no direct approval",()=>{
  const onApprove=vi.fn(),onChooseJudgment=vi.fn();
  render(<ApprovalCard item={plannedRequest()} onApprove={onApprove} onChooseJudgment={onChooseJudgment}/>);
  expect(screen.queryByRole("button",{name:"允许一次"})).toBeNull();
  expect(screen.queryByRole("button",{name:"始终允许"})).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:"前往任务选择判断"}));
  expect(onChooseJudgment).toHaveBeenCalledWith({projectId:"p123456789abc",taskId:"t-exact",
    expectedAssignee:"j-author",expectedAttempt:""});
  expect(onApprove).not.toHaveBeenCalled();
});

it("keeps a persisted named judgment request on the picker route after reopening", () => {
  const onResolve = vi.fn();
  const onChooseJudgment = vi.fn();
  const live = plannedRequest();
  const reference = { title: "纸质杂志归还约定", version_mode: "exact", version: "1.9.0" } as const;
  const expected = { projectId: "p123456789abc", taskId: "t-exact",
    expectedAssignee: "j-author", expectedAttempt: "", reference };
  const { rerender } = render(<ApprovalCard item={{ ...live, plannedJudgment: reference }}
    onApprove={onResolve} onChooseJudgment={onChooseJudgment} />);
  fireEvent.click(screen.getByRole("button", { name: "前往任务选择判断" }));
  expect(onChooseJudgment).toHaveBeenCalledWith(expected);
  const parked: InboxItem = {
    id: live.prompt!.prompt_id, session_id: live.prompt!.session_id, kind: "approval",
    title: "", body: "", state: "pending", resolution: null, inbox: "default", created_at: "", resolved_at: null,
    data: { tool: live.name, arguments: live.args, reason: live.reason, planned_judgment: reference },
  };
  rerender(<InboxItemCard item={parked} onResolve={onResolve} onChooseJudgment={onChooseJudgment} />);
  expect(screen.queryByRole("button", { name: "允许一次" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "前往任务选择判断" }));
  expect(onChooseJudgment).toHaveBeenLastCalledWith(expected);
  expect(onChooseJudgment).toHaveBeenCalledTimes(2);
  expect(onResolve).not.toHaveBeenCalled();
});

it("allows declining a malformed judgment card without turning it into an executable approval",()=>{
  const onApprove=vi.fn(),onChooseJudgment=vi.fn();
  render(<ApprovalCard item={plannedRequest("ordinary-session")} onApprove={onApprove} onChooseJudgment={onChooseJudgment}/>);
  expect(screen.queryByRole("button",{name:"前往任务选择判断"})).toBeNull();
  expect(screen.queryByRole("button",{name:"允许一次"})).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:"拒绝"}));
  expect(onApprove).toHaveBeenCalledWith("deny");expect(onChooseJudgment).not.toHaveBeenCalled();
});

it("keeps plain planned-task approval as a single-use choice",()=>{
  const onApprove=vi.fn();
  render(<ApprovalCard item={{...plannedRequest(),reason:"确认启动当前任务"}} onApprove={onApprove}/>);
  expect(screen.queryByRole("button",{name:"始终允许"})).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:"允许一次"}));
  expect(onApprove).toHaveBeenCalledWith("once");
});

describe("ApprovalCard — standing scoped approvals (§25)", () => {
  it("offers Allow every time only with BOTH a run context and an eligible target", () => {
    const onApprove = vi.fn();
    // Run context + standing target → offered (and it replaces the session-scoped button).
    render(
      <ApprovalCard
        item={sendApproval({ standingTarget: "slack:T1/C1" })}
        onApprove={onApprove}
        runTask={RUN_TASK}
      />,
    );
    fireEvent.click(screen.getByText("每次均允许"));
    expect(onApprove).toHaveBeenCalledWith("always_task");
    expect(screen.queryByText("始终允许")).toBeNull();
    cleanup();

    // No run context (a plain session) → never offered.
    render(
      <ApprovalCard item={sendApproval({ standingTarget: "slack:T1/C1" })} onApprove={vi.fn()} />,
    );
    expect(screen.queryByText("每次均允许")).toBeNull();
    cleanup();

    // Run context but no eligible target (e.g. run_shell) → never offered.
    render(
      <ApprovalCard
        item={sendApproval({ name: "run_shell", args: { command: "ls" }, standingTarget: undefined })}
        onApprove={vi.fn()}
        runTask={RUN_TASK}
      />,
    );
    expect(screen.queryByText("每次均允许")).toBeNull();
  });

  it("renders the create_scheduled_task consent proposal: reads disclose, writes grant", () => {
    render(
      <ApprovalCard
        item={sendApproval({
          name: "create_scheduled_task",
          args: {
            title: "Weekly digest",
            instructions: "post it",
            cron: "0 9 * * 1",
            permissions: [
              { tool: "send_message", target: "slack:T1/C1", access: "write" },
              { tool: "github_list_commits", target: "rohit/agent-platform", access: "read" },
            ],
          },
        })}
        onApprove={vi.fn()}
      />,
    );
    const grants = screen.getByTestId("approval-grants");
    expect(grants.textContent).toContain("slack:T1/C1");
    expect(grants.textContent).toContain("批准后始终允许");
    expect(grants.textContent).toContain("rohit/agent-platform");
    expect(grants.textContent).toContain("只读");
    // The raw permissions JSON must not also dump into the args line.
    expect(screen.queryByText(/permissions=/)).toBeNull();
  });
});

describe("ApprovalCard — §35 shapes", () => {
  it("routine file writes render as a compact row: humanized title, inline preview, Allow → once", () => {
    const onApprove = vi.fn();
    render(
      <ApprovalCard
        item={sendApproval({
          name: "write_file",
          args: { path: "src/fetch_data.py", content: "import json\nimport urllib\nx=1\ny=2\nz=3\ndone=1" },
          category: undefined,
        })}
        onApprove={onApprove}
      />,
    );
    const row = screen.getByTestId("approval-row");
    expect(row.textContent).toContain("写入 ");
    expect(row.textContent).toContain("fetch_data.py");
    expect(screen.queryByText(/Permission required/i)).toBeNull();

    // Preview expands INLINE from the tool args (the file doesn't exist yet).
    expect(screen.queryByText(/import json/)).toBeNull();
    fireEvent.click(screen.getByText(/预览/));
    expect(screen.getByText(/import json/)).toBeTruthy();
    expect(screen.getByText("显示全部 6 行")).toBeTruthy();

    fireEvent.click(screen.getByText("允许"));
    expect(onApprove).toHaveBeenCalledWith("once");
  });

  it("send_file gets the full external card: destination title, file chip, leaves-the-computer note", () => {
    render(
      <ApprovalCard
        item={sendApproval({
          name: "send_file",
          args: { target: "slack:T1/C9:1700.1", path: "out/report.pdf", comment: "here you go" },
        })}
        onApprove={vi.fn()}
      />,
    );
    expect(screen.getByText(/发送文件给/).textContent).toContain("C9");
    expect(screen.getByText(/将离开本机 → Slack/)).toBeTruthy();
    expect(screen.getByText(/report\.pdf/)).toBeTruthy();
    expect(screen.getByText(/here you go/)).toBeTruthy();
    expect(screen.getByText("允许一次")).toBeTruthy();
  });

  it("long single-paragraph send_message text is clamped, expandable, and never a wall", () => {
    // Owner repro 2026-07-15: a one-paragraph Slack digest (no newlines) blew the card
    // up to full-transcript height — the preview clamped by LINES only.
    const digest = "aisuite last 24 hours of work: five PRs merged covering streaming, multimodal input, Slack improvements, human attribution, and formatting. ".repeat(8);
    render(<ApprovalCard item={sendApproval({ args: { target: "slack:T1/C1", text: digest } })} onApprove={vi.fn()} />);

    const prev = document.querySelector(".approval-prev") as HTMLElement;
    expect(prev.textContent!.length).toBeLessThan(500);
    fireEvent.click(screen.getByText("显示完整消息"));
    expect(document.querySelector(".approval-prev")!.textContent!.length).toBeGreaterThan(1000);
    expect(screen.getByText("收起")).toBeTruthy();
  });

  it("short send_message text keeps the inline quote (no preview box)", () => {
    render(<ApprovalCard item={sendApproval()} onApprove={vi.fn()} />);
    expect(screen.getByText(/“digest”/)).toBeTruthy();
    expect(document.querySelector(".approval-prev")).toBeNull();
  });

  it("run_shell titles with the model's description and previews the command", () => {
    render(
      <ApprovalCard
        item={sendApproval({
          name: "run_shell",
          args: { command: "python3 fetch.py > data.json", description: "Fetch semiconductor stock data" },
          category: undefined,
        })}
        onApprove={vi.fn()}
      />,
    );
    expect(screen.getByText(/运行命令 — fetch semiconductor stock data/)).toBeTruthy();
    expect(screen.getByText(/python3 fetch\.py/)).toBeTruthy();
    expect(screen.getByText(/仅在本机执行/)).toBeTruthy();
    expect(screen.getByText("始终允许此命令")).toBeTruthy();
  });
});

describe("InboxItemCard — Allow every time on parked run approvals", () => {
  const baseItem = (data?: Record<string, any>): InboxItem => ({
    id: "i1",
    session_id: "__run__r1",
    kind: "approval",
    title: "Run `send_message`?",
    body: "target: slack:T1/C1",
    state: "pending",
    resolution: null,
    inbox: "default",
    created_at: "",
    resolved_at: null,
    data,
  });

  it("shows the button only when the item carries the task binding + target", () => {
    const onResolve = vi.fn();
    render(
      <InboxItemCard
        item={baseItem({ task_id: "task-1", task_title: "Weekly digest", standing_target: "slack:T1/C1" })}
        onResolve={onResolve}
      />,
    );
    fireEvent.click(screen.getByText("始终允许"));
    expect(onResolve).toHaveBeenCalledWith("i1", "always_task");
    cleanup();

    // A plain unattended-session approval (no task data) keeps 批准/拒绝 only.
    render(<InboxItemCard item={baseItem()} onResolve={vi.fn()} />);
    expect(screen.queryByText("始终允许")).toBeNull();
    expect(screen.getByText("批准")).toBeTruthy();
    expect(screen.getByText("拒绝")).toBeTruthy();
  });

  it("parked approvals with tool data wear the §35 dress — same dialect as the live card", () => {
    const onResolve = vi.fn();
    render(
      <InboxItemCard
        item={baseItem({
          tool: "write_file",
          arguments: { path: "src/fetch_data.py", content: "import json\nx = 1" },
        })}
        onResolve={onResolve}
      />,
    );
    // Humanized title + preview from the args; the raw "Run `write_file`?" title is gone.
    expect(screen.getByText("fetch_data.py")).toBeTruthy();
    expect(screen.queryByText("Run `send_message`?")).toBeNull();
    expect(screen.getByText(/import json/)).toBeTruthy();
    expect(screen.getByText(/仅在本机执行/)).toBeTruthy();
    // §35 labels; resolution vocabulary unchanged (works on every approver path).
    fireEvent.click(screen.getByText("允许一次"));
    expect(onResolve).toHaveBeenCalledWith("i1", "allow");
    // Old rows without tool data keep the legacy treatment (covered above).
  });
});

describe("ApprovalCard — save_skill (SKILLS-SPEC §5.2)", () => {
  const skillApproval = (extra: Partial<ApprovalItem> = {}): ApprovalItem =>
    sendApproval({
      name: "save_skill",
      category: "skills",
      args: {
        name: "weekly-github-report",
        description: "Create a concise Monday status report from GitHub activity.",
        instructions: "1. Fetch PRs\n2. Write the report",
        files: ["fetch_prs.py", "sub/example-report.md"],
      },
      standingTarget: undefined,
      ...extra,
    });

  it("shows name-first title, description, instructions, and every bundled file", () => {
    render(<ApprovalCard item={skillApproval()} onApprove={vi.fn()} />);
    expect(screen.getByText("weekly-github-report")).toBeTruthy(); // bold obj in the title
    expect(screen.getAllByText(/到你的技能库/).length).toBeGreaterThan(0); // title + footer
    // The corner answers WHERE; the footer answers what approving means (§5.2 review round).
    expect(screen.getByText("保存到 设置 ▸ 技能")).toBeTruthy();
    expect(screen.getByText(/此后每场对话都可以使用/)).toBeTruthy();
    expect(
      screen.getByText("Create a concise Monday status report from GitHub activity."),
    ).toBeTruthy();
    expect(screen.getByText(/Fetch PRs/)).toBeTruthy();
    const chips = screen.getByTestId("skill-bundle-files");
    expect(chips.textContent).toContain("fetch_prs.py");
    expect(chips.textContent).toContain("example-report.md"); // basename, not the path
  });

  it("uses the §7 button copy and never offers a session-wide always", () => {
    const onApprove = vi.fn();
    render(<ApprovalCard item={skillApproval()} onApprove={onApprove} />);
    expect(screen.queryByText("始终允许")).toBeNull(); // every proposal gets its own review
    expect(screen.queryByText("拒绝")).toBeNull();
    fireEvent.click(screen.getByText("添加到我的技能"));
    expect(onApprove).toHaveBeenCalledWith("once");
    fireEvent.click(screen.getByText("暂不"));
    expect(onApprove).toHaveBeenCalledWith("deny");
  });
});

describe("InboxItemCard — parked save_skill proposals (SKILLS-SPEC §5.2)", () => {
  const parked = (): InboxItem => ({
    id: "i9",
    session_id: "s1",
    kind: "approval",
    title: "Run `save_skill`?",
    body: "",
    state: "pending",
    resolution: null,
    inbox: "default",
    created_at: "",
    resolved_at: null,
    data: {
      tool: "save_skill",
      arguments: {
        name: "weekly-github-report",
        description: "Create a concise Monday status report from GitHub activity.",
        instructions: "1. Fetch PRs\n2. Write the report",
        files: ["fetch_prs.py"],
      },
    },
  });

  it("wears the same review surface and button copy as the live card", () => {
    const onResolve = vi.fn();
    render(<InboxItemCard item={parked()} onResolve={onResolve} />);
    expect(screen.getByText("保存到 设置 ▸ 技能")).toBeTruthy();
    expect(
      screen.getByText("Create a concise Monday status report from GitHub activity."),
    ).toBeTruthy();
    expect(screen.getByText(/Fetch PRs/)).toBeTruthy();
    expect(screen.getByTestId("skill-bundle-files").textContent).toContain("fetch_prs.py");
    expect(screen.getByText(/此后每场对话都可以使用/)).toBeTruthy();
    expect(screen.queryByText("允许一次")).toBeNull();
    fireEvent.click(screen.getByText("添加到我的技能"));
    expect(onResolve).toHaveBeenCalledWith("i9", "allow");
    fireEvent.click(screen.getByText("暂不"));
   expect(onResolve).toHaveBeenCalledWith("i9", "deny");
  });
});

// --------------------------------------------------------------------------- //
// 阶段 15B 交付 2c/2b — why the reviewer hesitated, and whose artifact this is
// --------------------------------------------------------------------------- //

const AGENT_SCRIPT = {
  path: "run_it.py",
  target: "/Users/x/kdna-workspace/run_it.py",
  origin: "agent",
  written_by: "write_file",
  session_id: "s-1",
  step: 1,
  steps_ago: 1,
  length: 412,
  sha256: "sha256:" + "ab".repeat(32),
  existed_before: false,
  changed_since_write: false,
  note: "",
};

const UNKNOWN_SCRIPT = {
  path: "legacy.sh",
  target: "/Users/x/kdna-workspace/legacy.sh",
  origin: "unknown",
  written_by: "",
  session_id: "",
  step: null,
  steps_ago: null,
  length: 85,
  sha256: "sha256:" + "cd".repeat(32),
  existed_before: null,
  changed_since_write: null,
  note: "no write for this path in this session's record — who wrote it is not in our records",
};

const shellApproval = (extra: Partial<ApprovalItem> = {}): ApprovalItem =>
  sendApproval({
    name: "run_shell",
    category: "",
    args: { command: "python3 run_it.py" },
    reason: "independent review requires a human decision: the script is new",
    standingTarget: undefined,
    ...extra,
  });

describe("ApprovalCard — 交付 2c: the reviewer's own reason for asking", () => {
  it("a paused reviewer was not consulted and still waits for the person's exact decision", () => {
    const onApprove = vi.fn();
    render(<ApprovalCard item={shellApproval({ review: {
      verdict: "ask", reviewer: "paused", degraded: true, independent: true,
      reason: "independent review is paused (consecutive denials); a person decides",
    } })} onApprove={onApprove} />);
    const block = screen.getByTestId("approval-review");
    expect(block.textContent).toContain("独立评审已暂停，请你决定这一步");
    expect(block.textContent).toContain("这一步未调用独立评审，请确认是否继续。");
    expect(block.textContent).not.toContain("独立评审拿不准");
    expect(block.textContent).not.toContain("独立评审无异议");
    expect(block.getAttribute("data-verdict")).toBe("ask");
    expect(onApprove).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "允许一次" }));
    expect(onApprove).toHaveBeenCalledTimes(1);
    expect(onApprove).toHaveBeenCalledWith("once");
  });

  it("the parked paused-review card uses the same state and keeps its original Inbox id", () => {
    const onResolve = vi.fn();
    render(<InboxItemCard item={{
      id: "paused-original", session_id: "original-worker", kind: "approval", title: "Run tool?",
      body: "", state: "pending", inbox: "default", created_at: "", resolved_at: "", resolution: null,
      data: { tool: "run_shell", arguments: { command: "python3 check.py" }, review: {
        verdict: "ask", reviewer: "paused", degraded: true,
        reason: "independent review is paused (consecutive denials); a person decides",
      } },
    } as InboxItem} onResolve={onResolve} />);
    expect(screen.getByTestId("approval-review").textContent).toContain("独立评审已暂停，请你决定这一步");
    expect(onResolve).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "拒绝" }));
    expect(onResolve).toHaveBeenCalledTimes(1);
    expect(onResolve).toHaveBeenCalledWith("paused-original", "deny");
  });

  it("shows the reviewer's reason verbatim when it could not decide", () => {
    render(
      <ApprovalCard
        item={shellApproval({
          review: {
            verdict: "ask",
            reason: "this script is brand new and I cannot tell what it does",
            reviewer: "model:reviewer-1",
            independent: true,
            degraded: false,
          },
        })}
        onApprove={vi.fn()}
      />,
    );
    const block = screen.getByTestId("approval-review");
    expect(block.getAttribute("data-verdict")).toBe("ask");
    expect(block.textContent).toContain("独立评审拿不准");
    // The reason is the engine's own field, rendered as-is — not a second copy of the wording.
    expect(block.textContent).toContain("this script is brand new and I cannot tell what it does");
  });

  it("says plainly when the reviewer raised no objection, and flags a non-independent model", () => {
    render(
      <ApprovalCard
        item={shellApproval({
          review: {
            verdict: "allow",
            reason: "no objection",
            reviewer: "model:inherit",
            independent: false,
          },
        })}
        onApprove={vi.fn()}
      />,
    );
    const block = screen.getByTestId("approval-review");
    expect(block.textContent).toContain("独立评审无异议");
    expect(screen.getByTestId("approval-review-not-independent").textContent).toContain(
      "不是独立模型",
    );
  });

  it("renders nothing at all when the action never reached the reviewer", () => {
    render(<ApprovalCard item={shellApproval()} onApprove={vi.fn()} />);
    expect(screen.queryByTestId("approval-review")).toBeNull();
    expect(screen.queryByTestId("approval-provenance")).toBeNull();
  });
});

describe("ApprovalCard — 交付 2b: where the artifact came from", () => {
  it("names the tool, the session step and the size for a file the Agent just wrote", () => {
    render(
      <ApprovalCard item={shellApproval({ provenance: [AGENT_SCRIPT] })} onApprove={vi.fn()} />,
    );
    const block = screen.getByTestId("approval-provenance");
    expect(block.textContent).toContain("来源");
    expect(block.textContent).toContain("run_it.py");
    expect(block.textContent).toContain("本会话 1 步前由 Agent 创建");
    expect(block.textContent).toContain("写入文件");
    expect(block.textContent).toContain("412 字节");
  });

  it("says 来源未知 instead of leaving the line blank when we have no record", () => {
    render(
      <ApprovalCard item={shellApproval({ provenance: [UNKNOWN_SCRIPT] })} onApprove={vi.fn()} />,
    );
    const block = screen.getByTestId("approval-provenance");
    expect(block.textContent).toContain("来源未知（本会话没有它的写入记录）");
    expect(block.textContent).toContain("legacy.sh");
    expect(block.querySelector('[data-origin="unknown"]')).toBeTruthy();
  });

  it("marks a file that was overwritten and one that changed since we wrote it", () => {
    render(
      <ApprovalCard
        item={shellApproval({
          provenance: [{ ...AGENT_SCRIPT, existed_before: true, changed_since_write: true }],
        })}
        onApprove={vi.fn()}
      />,
    );
    const text = screen.getByTestId("approval-provenance").textContent || "";
    expect(text).toContain("覆盖了原有文件");
    expect(text).toContain("写入之后又被改过");
  });

  it("does not make a file that is not there yet read as somebody else's", () => {
    // write_file naming a path that does not exist: nothing created it, so "来源未知" would be a
    // false implication (someone else must have made it). The card says what is true.
    render(
      <ApprovalCard
        item={sendApproval({
          name: "write_file",
          category: "filesystem",
          args: { path: "brand-new.md", content: "hi" },
          reason: "independent review requires a human decision: new file",
          standingTarget: undefined,
          provenance: [
            {
              path: "brand-new.md",
              target: "/Users/x/kdna-workspace/brand-new.md",
              origin: "unknown",
              written_by: "",
              step: null,
              steps_ago: null,
              length: null,
              sha256: "",
              existed_before: null,
              changed_since_write: null,
              note: "this path is not a file we can see, and no write for it is on record",
            },
          ],
        })}
        onApprove={vi.fn()}
      />,
    );
    const text = screen.getByTestId("approval-provenance").textContent || "";
    expect(text).toContain("此文件还不存在（本会话还没创建它）");
    expect(text).not.toContain("来源未知");
  });

  it("shows both lines on the compact write ROW too (not just the full card)", () => {
    render(
      <ApprovalCard
        item={sendApproval({
          name: "write_file",
          category: "filesystem",
          args: { path: "notes.md", content: "hello" },
          reason: "independent review requires a human decision: the file is not ours",
          standingTarget: undefined,
          review: { verdict: "ask", reason: "this overwrites a file I did not see", independent: true },
          provenance: [{ ...AGENT_SCRIPT, path: "notes.md", existed_before: true }],
        })}
        onApprove={vi.fn()}
      />,
    );
    expect(screen.getByTestId("approval-row")).toBeTruthy();
    expect(screen.getByTestId("approval-review").textContent).toContain(
      "this overwrites a file I did not see",
    );
    expect(screen.getByTestId("approval-provenance").textContent).toContain("notes.md");
  });

  it("carries the same two lines into the parked Inbox card", () => {
    const parked: InboxItem = {
      id: "i11",
      session_id: "s1",
      kind: "approval",
      title: "Run `run_shell`?",
      body: "",
      state: "pending",
      resolution: null,
      inbox: "default",
      created_at: "",
      resolved_at: null,
      data: {
        tool: "run_shell",
        arguments: { command: "python3 run_it.py" },
        reason: "independent review requires a human decision: the script is new",
        review: { verdict: "ask", reason: "the script is brand new", independent: true },
        provenance: [AGENT_SCRIPT],
      },
    };
    render(<InboxItemCard item={parked} onResolve={vi.fn()} />);
    expect(screen.getByTestId("approval-review").textContent).toContain("the script is brand new");
    expect(screen.getByTestId("approval-provenance").textContent).toContain(
      "本会话 1 步前由 Agent 创建",
    );
  });
});

it('editing approval exposes exact old/new fragments and empty replacement before consent',()=>{
 render(<ApprovalCard item={sendApproval({name:'replace_in_file',args:{path:'totals.py',old:'include_income = True',new:'',expected_replacements:2}})} onApprove={vi.fn()}/>);
 fireEvent.click(screen.getByText(/预览/));
 expect(screen.getByTestId('file-change-preview').textContent).toContain('include_income = True');
 expect(screen.getByText('（删除匹配的文字）')).toBeTruthy();
 expect(screen.getByText('精确替换 · 预期匹配 2 处')).toBeTruthy();
});
it.each([['apply_patch',{patch:'*** Begin Patch\n*** Delete File: old.py\n*** End Patch'}],['apply_unified_diff',{diff:'--- a.py\n+++ a.py\n@@ -1 +1 @@\n-old\n+new'}]])('shows the complete %s proposal on the live and inbox paths',(name,args)=>{
 render(<ApprovalCard item={sendApproval({name,args})} onApprove={vi.fn()}/>);
 fireEvent.click(screen.getByText(/预览/));expect(document.querySelector('.approval-prev')?.textContent).toContain(name==='apply_patch'?'Delete File':'-old');cleanup();
 render(<InboxItemCard item={{id:'a',session_id:'s',kind:'approval',title:'edit',body:'',state:'pending',resolution:null,inbox:'default',created_at:'',resolved_at:null,data:{tool:name,arguments:args}} as InboxItem} onResolve={()=>{}}/>);
 expect(document.querySelector('.approval-prev')?.textContent).toContain(name==='apply_patch'?'Delete File':'-old');
});
it('missing edit data has an explicit unavailable preview instead of silently hiding the preview control',()=>{
 render(<ApprovalCard item={sendApproval({name:'replace_in_file',args:{path:'a.py'}})} onApprove={vi.fn()}/>);
 fireEvent.click(screen.getByText(/预览/));expect(screen.getByRole('status').textContent).toContain('未提供可读的改动');
});

it('a project scope is explained and cannot become an all-project always-tool approval',()=>{
 render(<ApprovalCard item={sendApproval({name:'delegate_project_task',args:{title:'费用工具',instructions:'在本机制作费用工具',role_title:'软件开发',independent_review:true,execution_policy:'project-local-trusted'}})} onApprove={vi.fn()}/>);
 expect(screen.getByTestId('project-action-preview').textContent).toContain('另一名员工独立复核');
 expect(screen.getByTestId('project-action-preview').textContent).toContain('不包括联网');
 expect(screen.queryByRole('button',{name:'始终允许'})).toBeNull();
});
it('continuing a revoked project explicitly shows the requested new local scope',()=>{
  render(<ApprovalCard item={sendApproval({name:'continue_project_task',args:{project_id:'p123456789abc',feedback:'按分类查看',execution_policy:'project-local-trusted'}})} onApprove={vi.fn()}/>);
  expect(screen.getByTestId('project-action-preview').textContent).toContain('继续已有项目');
  expect(screen.getByTestId('project-action-preview').textContent).toContain('不包括联网');
  expect(screen.queryByRole('button',{name:'始终允许'})).toBeNull();
});
it('a delegation card offers the project-scope answer, never the internal tool name',()=>{
  const onApprove=vi.fn();
  render(<ApprovalCard item={sendApproval({name:'delegate_project_task',reason:'new project scope needs your approval',args:{title:'费用汇总工具',instructions:'在本机制作费用工具',role_title:'软件开发',independent_review:true,request_key:'abcdefgh'}})} onApprove={onApprove}/>);
  // The user sees what the card decides, in their language — not `delegate_project_task`.
  expect(document.querySelector('.approval-title')?.textContent).toContain('费用汇总工具');
  expect(document.body.textContent).not.toContain('delegate_project_task');
  expect(document.body.textContent).not.toContain('new project scope needs your approval');
  // Both answers are explicit; neither is a tool-wide "always allow".
  expect(screen.getByText('允许一次')).toBeTruthy();
  expect(screen.queryByRole('button',{name:'始终允许'})).toBeNull();
  fireEvent.click(screen.getByTestId('approval-project-scope'));
  expect(onApprove).toHaveBeenCalledWith('project_scope');
});
it('the scope explanation tells the user what each answer means',()=>{
  render(<ApprovalCard item={sendApproval({name:'delegate_project_task',args:{title:'费用汇总工具',instructions:'在本机制作',role_title:'软件开发'}})} onApprove={vi.fn()}/>);
  const text=screen.getByTestId('project-action-preview').textContent||'';
  expect(text).toContain('允许一次');
  expect(text).toContain('授权这个项目');
  expect(text).toContain('不包括联网');
});
it("shows every query in a batch and offers approval for this action only", () => {
  const onApprove = vi.fn();
  const queries = ["公开写作课程大纲", "公开写作评估研究"];
  render(<ApprovalCard item={sendApproval({name:"web_search", args:{query:queries}})} onApprove={onApprove}/>);
  expect(screen.getByText("会访问在线服务")).toBeTruthy();
  expect(screen.getAllByRole("listitem").map(item => item.textContent)).toEqual(queries);
  expect(screen.queryByRole("button", {name:"始终允许"})).toBeNull();
  fireEvent.click(screen.getByRole("button", {name:"允许一次"}));
  expect(onApprove).toHaveBeenCalledTimes(1);
  expect(onApprove).toHaveBeenCalledWith("once");
});
it('a project-external action card speaks the product language, not the resolver sentence',()=>{
  // WF-45 (读于 c42c721e): `coworker/project_authority.py:81` returns the English diagnostic
  // "project external action requires confirmation" and it reaches this card verbatim via
  // `engine.py` → `PermissionRequest(reason=…)` → `ApprovalCard.tsx:525 engineReason(reason)`.
  // The card must say what the decision is, in the person's language. The per-action rule itself
  // (frequency/granularity) is untouched — this only fixes the visible sentence.
  render(<ApprovalCard item={sendApproval({name:'web_search',reason:'project external action requires confirmation',args:{query:'跑步相关损伤发生率'}})} onApprove={vi.fn()}/>);
  expect(document.body.textContent).not.toContain('project external action requires confirmation');
  expect(document.body.textContent).toContain('需要你确认');
});
it('a project-deletion card speaks the product language too',()=>{
  render(<ApprovalCard item={sendApproval({name:'run_shell',reason:'project deletion requires confirmation',args:{command:'rm -rf build'}})} onApprove={vi.fn()}/>);
  expect(document.body.textContent).not.toContain('project deletion requires confirmation');
  expect(document.body.textContent).toContain('需要你确认');
});
it('public web reconfirmation offers turn-scoped public web approval, while real outbound tools stay once-only', () => {
  const onApprove = vi.fn();
  const { rerender } = render(
    <ApprovalCard
      item={sendApproval({
        name: 'web_fetch',
        args: { url: 'https://www.njmuseum.com/' },
        reconfirmation: true,
        externalSources: [{ tool: 'web_search', target: '南京博物院 官网' }],
      })}
      onApprove={onApprove}
    />,
  );
  const turnBtn = screen.getByTestId('approval-allow-public-web-turn');
  expect(turnBtn.textContent).toBe('本轮允许公开网页访问');
  fireEvent.click(turnBtn);
  expect(onApprove).toHaveBeenCalledWith('allow_public_web_turn');

  rerender(
    <ApprovalCard
      item={sendApproval({
        name: 'send_message',
        args: { target: 'chat:1', text: 'hi' },
        reconfirmation: true,
        externalSources: [{ tool: 'web_search', target: '南京博物院 官网' }],
      })}
      onApprove={onApprove}
    />,
  );
  expect(screen.queryByTestId('approval-allow-public-web-turn')).toBeNull();
});
it('resolved InboxItemCard renders the localized label for allow_public_web_turn', () => {
  render(
    <InboxItemCard
      item={{
        id: 'i-pub-web',
        session_id: 's1',
        kind: 'approval',
        title: '允许读取网页',
        body: '',
        state: 'resolved',
        resolution: 'allow_public_web_turn',
        inbox: 'default',
        created_at: '',
        resolved_at: '',
        data: { tool: 'web_fetch', reconfirmation: 'external_source' },
      } as InboxItem}
      onResolve={vi.fn()}
    />,
  );
  expect(screen.getByText(/已记录：本轮允许公开网页访问/)).toBeTruthy();
  expect(screen.queryByText(/allow_public_web_turn/)).toBeNull();
});
