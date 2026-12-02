// B3 / P2 —— 左栏「项目 / 我的团队」带的界面契约。
//
// 判据（来自 B3 的派单，逐条对应一个用例）：
//   ① 左栏一级是**项目**，展开是成员，成员行带**角色徽标 / 状态 / 进度 / 产物数**；
//   ② 跨项目的「需要你」聚合成一个数字，挂在带标题上（两个视图都在场）；
//   ③ 「我的团队」= 常驻员工 + 项目员工历史；**同类项目员工聚合成一行**；
//   ④ **两个视图读同一份数据**：改一处 → 两处同时变（这是 negative control 的正向形式）；
//   ⑤ 归档默认隐藏，可切到「含归档」；**不删**；
//   ⑥ 术语按 R24：常驻员工 / 项目员工 / 含归档 …；界面上一律不出现
//      雇佣 / 解雇 / 临时工 / 外包 / 花名册 / 会话 / 子员工；
//   ⑦ 取不到就说取不到，**不假装是空的**（空列表与失败是两件事）。

import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import { ProjectsBand } from "./ProjectsRail";
import { deriveRailView } from "../projectView";
import type { ProjectOverview, ProjectRow } from "../api";
import { runProjectTask, retryProjectTask, revealArtifact } from "../api";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    getProjectFeedback: vi.fn(async (id: string) => ({ ok: true, project_id: id, pending: [] })),
    runProjectTask: vi.fn(async () => ({ ok: true, run_once: true, status: "reported" })),
    retryProjectTask: vi.fn(async () => ({ ok: true, run_once: false })),
    revealArtifact: vi.fn(async () => ({ ok: true })),
  };
});

initI18n();

afterEach(cleanup);

const member = (over: Partial<ProjectRow["members"][number]> = {}) => ({
  id: "j-a",
  name: "讲稿员",
  tenure: "project",
  role: "script",
  role_title: "讲稿",
  domain: "课程讲稿",
  resident_ref: "",
  kind: "specialist",
  icon: "",
  archived: false,
  status: "active",
  reports_to: "",
  progress: { done: 0, total: 0 },
  artifacts: 0,
  ...over,
});

const PAYLOAD: ProjectOverview = {
  ok: true,
  readonly: true,
  include_archived: true,
  team_key: "domain",
  needs_you_total: 2,
  projects: [
    {
      id: "pf17a9fa0df44",
      title: "课程体系：六讲",
      goal: "设计课程体系并做 PPT",
      status: "active",
      scope: "project",
      workspace: "/tmp/course",
      coordinator_agent_id: "j-coord",
      coordinator_may_add_members: true,
      created_at: 1,
      updated_at: 2,
      archived_at: null,
      members: [
        member({ id: "j-script", name: "讲稿员", progress: { done: 1, total: 2 }, artifacts: 2 }),
        member({ id: "j-script-b", name: "讲稿员B" }),
        member({
          id: "j-design",
          name: "设计",
          role: "design",
          role_title: "平面设计",
          domain: "平面设计",
          resident_ref: "r-design-lead",
          status: "queued",
          progress: { done: 1, total: 1 },
          artifacts: 1,
        }),
      ],
      archived_members: [
        member({ id: "j-old", name: "旧讲稿员", archived: true, status: "ended" }),
      ],
      tasks: { queued: 1, running: 0, reported: 1, accepted: 1, rejected: 0 },
      queued_tasks: [
        { id: "t-1", title: "第 1 讲讲稿", assignee: "j-script", role_id: "script" },
      ],
      artifacts: 3,
      needs_you: [
        { kind: "promotion-proposal", id: "pr-1", text: "平面设计在 3 个项目里出现过" },
        { kind: "promotion-proposal", id: "pr-2", text: "课程讲稿在 3 个项目里出现过" },
      ],
    },
    {
      id: "pf17a9fa0df45",
      title: "去年那期课程",
      goal: "",
      status: "archived",
      scope: "project",
      workspace: "/tmp/course-2025",
      coordinator_agent_id: "j-coord-old",
      coordinator_may_add_members: true,
      created_at: 1,
      updated_at: 1,
      archived_at: 9,
      members: [],
      archived_members: [member({ id: "j-gone", name: "老讲稿员", archived: true, status: "ended" })],
      tasks: {},
      artifacts: 0,
      needs_you: [],
    },
  ],
  residents: [
    {
      id: "r-design-lead",
      name: "设计负责人",
      role: "design",
      domain: "平面设计",
      archived: false,
      instances: 1,
      projects: ["pf17a9fa0df44"],
    },
    {
      id: "r-old",
      name: "退休的审校",
      role: "review",
      domain: "课程审校",
      archived: true,
      instances: 0,
      projects: [],
    },
  ],
  team: [
    { key: "project:课程讲稿", tenure: "project", label: "课程讲稿", count: 3, archived: 1, domains: ["课程讲稿"], projects: ["pf17a9fa0df44", "pf17a9fa0df45"] },
    { key: "project:平面设计", tenure: "project", label: "平面设计", count: 1, archived: 0, domains: ["平面设计"], projects: ["pf17a9fa0df44"] },
    { key: "project:已归档答疑", tenure: "project", label: "已归档答疑", count: 2, archived: 2, domains: ["已归档答疑"], projects: ["pf17a9fa0df45"] },
  ],
};

const renderBand = (payload: ProjectOverview = PAYLOAD, state: "ready" | "loading" | "error" = "ready") => {
  const onRefresh = vi.fn();
  const utils = render(
    <ProjectsBand
      state={state}
      view={state === "ready" ? deriveRailView(payload) : null}
      onRefresh={onRefresh}
    />,
  );
  return { ...utils, onRefresh };
};

describe("左栏的项目带（B3）", () => {
  it("一级是项目：默认列出项目，归档项目默认隐藏", () => {
    renderBand();
    const rows = screen.getAllByTestId("project-row");
    expect(rows).toHaveLength(1);
    expect(within(rows[0]).getByText("课程体系：六讲")).toBeTruthy();
    // 归档项目**在数据里**（view 里有 2 个），只是默认不显示——归档不删。
    expect(deriveRailView(PAYLOAD).projects).toHaveLength(2);
    expect(screen.queryByText("去年那期课程")).toBeNull();
  });

  it("展开项目 → 成员行带角色徽标 / 状态 / 进度 / 产物数", () => {
    renderBand();
    fireEvent.click(screen.getByTestId("project-row-toggle"));
    const rows = screen.getAllByTestId("project-member-row");
    expect(rows).toHaveLength(3);

    const script = rows.find((r) => r.getAttribute("data-member-id") === "j-script")!;
    expect(within(script).getByTestId("project-member-role").textContent).toBe("讲稿");
    expect(within(script).getByTestId("project-member-tenure").textContent).toBe("项目员工");
    expect(within(script).getByTestId("project-member-status").textContent).toBe("在岗");
    expect(within(script).getByTestId("project-member-progress").textContent).toBe("1/2");
    expect(within(script).getByTestId("project-member-artifacts").textContent).toBe("2 产物");

    const design = rows.find((r) => r.getAttribute("data-member-id") === "j-design")!;
    expect(design.getAttribute("data-resident-instance")).toBe("1");
    expect(within(design).getByTestId("project-member-status").textContent).toBe("排队");
  });

  it("跨项目的「需要你」聚合成一个数字，挂在带标题上，两个视图都在场", () => {
    renderBand();
    expect(screen.getByTestId("projects-needs-you").textContent).toBe("2");
    fireEvent.click(screen.getByTestId("projects-tab-team"));
    expect(screen.getByTestId("projects-needs-you").textContent).toBe("2");
  });

  it("我的团队：常驻员工 + 项目员工历史，同类项目员工聚合成一行", () => {
    renderBand();
    fireEvent.click(screen.getByTestId("projects-tab-team"));
    expect(within(screen.getByTestId("team-view")).getByText("设计负责人")).toBeTruthy();
    const rows = screen.getAllByTestId("team-row");
    // 3 个聚合桶里，整行都归档的那个默认不出现 → 2 行
    expect(rows).toHaveLength(2);
    const script = rows.find((r) => r.getAttribute("data-team-key") === "project:课程讲稿")!;
    expect(script.getAttribute("data-count")).toBe("3");
    // 默认只数在岗的（3 − 1 归档 = 2）
    expect(within(script).getByTestId("team-row-count").textContent).toBe("×2");
    expect(within(script).getByTestId("team-row-projects").textContent).toBe("2 个项目");
    // 归档的常驻员工默认不出现
    expect(screen.queryByText("退休的审校")).toBeNull();
  });

  it("含归档：归档项目 / 归档成员 / 归档团队行 / 归档常驻员工都回来看得到（不删）", () => {
    renderBand();
    fireEvent.click(screen.getByTestId("projects-include-archived"));
    expect(screen.getByText("去年那期课程")).toBeTruthy();
    // 展开活动项目：归档成员行也在（标着"已归档"）
    const active = screen
      .getAllByTestId("project-row")
      .find((r) => r.getAttribute("data-project-id") === "pf17a9fa0df44")!;
    fireEvent.click(within(active).getByTestId("project-row-toggle"));
    expect(within(active).getByText("旧讲稿员")).toBeTruthy();
    expect(within(active).getByTestId("project-member-archived").textContent).toBe("已归档");

    fireEvent.click(screen.getByTestId("projects-tab-team"));
    expect(screen.getByText("退休的审校")).toBeTruthy();
    const archivedBucket = screen
      .getAllByTestId("team-row")
      .find((r) => r.getAttribute("data-team-key") === "project:已归档答疑")!;
    expect(within(archivedBucket).getByTestId("team-row-archived").textContent).toBe("（含归档 2）");
  });

  it("两个视图读同一份数据：改一处 → 两处同时变", () => {
    const { rerender } = renderBand();
    // 「按项目」：课程讲稿域 2 个成员行
    fireEvent.click(screen.getByTestId("project-row-toggle"));
    expect(
      screen
        .getAllByTestId("project-member-row")
        .filter((r) => r.getAttribute("data-member-id")?.startsWith("j-script")).length,
    ).toBe(2);
    fireEvent.click(screen.getByTestId("projects-tab-team"));
    expect(screen.getAllByTestId("team-row").find((r) => r.getAttribute("data-team-key") === "project:课程讲稿")!.getAttribute("data-count")).toBe("3");

    // 数据源改一处：那个第二讲稿员换了工作域（服务端会同时改成员行与聚合行）
    const moved: ProjectOverview = {
      ...PAYLOAD,
      projects: [
        {
          ...PAYLOAD.projects[0],
          members: PAYLOAD.projects[0].members.map((m) =>
            m.id === "j-script-b" ? { ...m, role: "research", role_title: "资料", domain: "资料收集" } : m,
          ),
        },
        PAYLOAD.projects[1],
      ],
      team: [
        { key: "project:课程讲稿", tenure: "project", label: "课程讲稿", count: 2, archived: 1, domains: ["课程讲稿"], projects: ["pf17a9fa0df44", "pf17a9fa0df45"] },
        { key: "project:资料收集", tenure: "project", label: "资料收集", count: 1, archived: 0, domains: ["资料收集"], projects: ["pf17a9fa0df44"] },
        { key: "project:平面设计", tenure: "project", label: "平面设计", count: 1, archived: 0, domains: ["平面设计"], projects: ["pf17a9fa0df44"] },
        { key: "project:已归档答疑", tenure: "project", label: "已归档答疑", count: 2, archived: 2, domains: ["已归档答疑"], projects: ["pf17a9fa0df45"] },
      ],
    };
    rerender(<ProjectsBand state="ready" view={deriveRailView(moved)} onRefresh={() => {}} />);

    // 两处都变了，而且是**同一次改动**的结果：团队那行少了 1，多出一个新域的行
    const teamKeys = screen.getAllByTestId("team-row").map((r) => r.getAttribute("data-team-key"));
    expect(teamKeys).toContain("project:资料收集");
    expect(
      screen.getAllByTestId("team-row").find((r) => r.getAttribute("data-team-key") === "project:课程讲稿")!.getAttribute("data-count"),
    ).toBe("2");
    // 切回「按项目」，成员行也变了（同一个载荷）
    fireEvent.click(screen.getByTestId("projects-tab-projects"));
    const roles = screen
      .getAllByTestId("project-member-row")
      .map((r) => within(r).getByTestId("project-member-role").textContent);
    expect(roles).toContain("资料");
  });

  it("术语按 R24：界面用常驻员工/项目员工，禁用词一个都不出现", () => {
    renderBand();
    fireEvent.click(screen.getByTestId("project-row-toggle"));
    fireEvent.click(screen.getByTestId("projects-tab-team"));
    fireEvent.click(screen.getByTestId("projects-tab-projects"));
    const text = document.body.textContent || "";
    for (const bad of ["雇佣", "解雇", "临时工", "外包", "花名册", "会话", "子员工", "员工管理"]) {
      expect(text, `禁用词出现在界面上：${bad}`).not.toContain(bad);
    }
    expect(text).toContain("项目员工");
    expect(text).toContain("含归档");
    expect(i18n.t("projects.tabTeam")).toBe("我的团队");
  });

  it("取不到就说取不到——不假装是空的项目列表", () => {
    renderBand(PAYLOAD, "error");
    expect(screen.getByTestId("projects-load-failed")).toBeTruthy();
    expect(screen.queryByTestId("project-row")).toBeNull();
    expect(screen.queryByTestId("projects-empty-hint")).toBeNull();
  });

  it("真的没有项目时，给的是「还没有项目」的引导，而不是错误", () => {
    renderBand({ ...PAYLOAD, projects: [], team: [], residents: [], needs_you_total: 0 });
    expect(screen.getByTestId("projects-empty-hint")).toBeTruthy();
    expect(screen.queryByTestId("projects-load-failed")).toBeNull();
  });

  it("M1-3 桌面入口：有排队任务的项目给「执行」按钮，点击调用真实执行器并刷新", async () => {
    const { onRefresh } = renderBand();
    const btn = screen.getByTestId("project-run-next-pf17a9fa0df44");
    expect(btn.textContent).toBe("执行");
    fireEvent.click(btn);

    expect(runProjectTask).toHaveBeenCalledWith("pf17a9fa0df44", "t-1", undefined);
    // runProjectTask 的 mock 是异步成功的；执行结束后组件刷新（mock 的 fn 触发 onRefresh）
    await vi.waitFor(() => expect(onRefresh).toHaveBeenCalled());
  });

  it("M1-3 桌面入口：执行失败把原因具名显示（alert），不吞错误", async () => {
    const { onRefresh } = renderBand();
    vi.mocked(runProjectTask).mockRejectedValueOnce(new Error("模型不可用"));
    fireEvent.click(screen.getByTestId("project-run-next-pf17a9fa0df44"));
    await vi.waitFor(() => expect(screen.getByTestId("project-run-error")).toBeTruthy());
    expect(screen.getByTestId("project-run-error").textContent).toContain("模型不可用");
    expect(onRefresh).toHaveBeenCalled();
  });

  it("M1-3 桌面入口：没有排队任务的项目不出现执行按钮", () => {
    const noQueued: ProjectOverview = {
      ...PAYLOAD,
      projects: [
        {
          ...PAYLOAD.projects[0],
          tasks: { queued: 0, running: 0, reported: 1, accepted: 1, rejected: 0 },
          queued_tasks: [],
        },
        PAYLOAD.projects[1],
      ],
    };
    renderBand(noQueued);
    expect(screen.queryByTestId("project-run-next-pf17a9fa0df44")).toBeNull();
  });

  // ── P-恢复：中断任务显式恢复入口 ─────────────────────────────────────────
  // 后端 /retry 与 interrupted_tasks 已就绪（4c42ce3 基线）；这里只接 GUI 入口，
  // 不重写后端的 attempt / 独占文件名规则。

  const interruptedTask = (over: Record<string, unknown> = {}) => ({
    id: "t-i1",
    project_id: "pf17a9fa0df44",
    title: "第 1 讲讲稿",
    assignee: "j-script",
    role_id: "script",
    status: "interrupted",
    runs: [
      {
        session_id: "s-died",
        status: "interrupted",
        started_at: 1,
        ended_at: 2,
        reason: "执行进程已退出；外部动作结果可能未知",
        artifact: "/tmp/course/.project-artifacts/pf17a9fa0df44/t-i1-v1.md",
      },
    ],
    ...over,
  });

  const INTERRUPTED: ProjectOverview = {
    ...PAYLOAD,
    needs_you_total: 3,
    projects: [
      {
        ...PAYLOAD.projects[0],
        queued_tasks: [],
        tasks: { queued: 0, running: 0, interrupted: 1, reported: 1, accepted: 1, rejected: 0 },
        interrupted_tasks: [interruptedTask()],
        needs_you: [
          { kind: "task-interrupted", id: "t-i1", text: "「第 1 讲讲稿」执行中断；请检查已有结果后确认重新执行" },
          ...PAYLOAD.projects[0].needs_you,
        ],
      },
      PAYLOAD.projects[1],
    ],
  };

  it("中断任务：在正确的项目/任务上显示具名中断状态（原因 + 已保留产物 + 尝试数）", () => {
    renderBand(INTERRUPTED);
    // 只有带 interrupted_tasks 的项目行有中断徽标；归档的第二个项目没有。
    const badges = screen.getAllByTestId("project-interrupted-badge");
    expect(badges).toHaveLength(1);
    expect(badges[0].closest("[data-project-id]")?.getAttribute("data-project-id")).toBe("pf17a9fa0df44");
    expect(badges[0].textContent).toBe("中断");
    // 展开：具名任务 + 原因 + 已保留产物的文件名 + 尝试数
    fireEvent.click(screen.getByTestId("project-row-toggle"));
    const block = screen.getByTestId("project-interrupted-task");
    expect(block.getAttribute("data-project-id")).toBe("pf17a9fa0df44");
    expect(block.getAttribute("data-task-id")).toBe("t-i1");
    expect(within(block).getByText("「第 1 讲讲稿」执行中断（第 1 次尝试）")).toBeTruthy();
    expect(screen.getByTestId("project-interrupted-reason").textContent).toContain("执行进程已退出");
    expect(screen.getByTestId("project-interrupted-artifact").textContent).toContain("t-i1-v1.md");
  });

  it("中断任务：点击前不自动重放——渲染/展开都不发 retry", () => {
    renderBand(INTERRUPTED);
    fireEvent.click(screen.getByTestId("project-row-toggle"));
    expect(retryProjectTask).not.toHaveBeenCalled();
  });

  it("重试：确认被拒 → 不发请求，中断状态与产物原样保留", async () => {
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(false);
    const { onRefresh } = renderBand(INTERRUPTED);
    fireEvent.click(screen.getByTestId("project-row-toggle"));
    fireEvent.click(screen.getByTestId("project-retry-t-i1"));
    expect(confirmSpy).toHaveBeenCalledTimes(1);
    expect(retryProjectTask).not.toHaveBeenCalled();
    expect(onRefresh).not.toHaveBeenCalled();
    // 状态没动：中断块仍显示原因与产物。
    expect(screen.getByTestId("project-interrupted-task")).toBeTruthy();
    expect(screen.getByTestId("project-interrupted-reason").textContent).toContain("执行进程已退出");
    confirmSpy.mockRestore();
  });

  it("重试：确认后只发一次对应 retry（acknowledge=true），成功后刷新", async () => {
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    vi.mocked(retryProjectTask).mockClear();
    const { onRefresh } = renderBand(INTERRUPTED);
    fireEvent.click(screen.getByTestId("project-row-toggle"));
    fireEvent.click(screen.getByTestId("project-retry-t-i1"));
    expect(retryProjectTask).toHaveBeenCalledTimes(1);
    expect(retryProjectTask).toHaveBeenCalledWith("pf17a9fa0df44", "t-i1", true, { attemptSessionId: "s-died", assignee: "j-script" });
    await vi.waitFor(() => expect(onRefresh).toHaveBeenCalled());
    confirmSpy.mockRestore();
  });

  it("重试绑定最新执行记录，打开保留文件仍绑定旧稿所属执行记录", async () => {
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    vi.mocked(retryProjectTask).mockClear();vi.mocked(revealArtifact).mockClear();vi.mocked(runProjectTask).mockClear();
    const value = structuredClone(INTERRUPTED);
    value.projects[0].interrupted_tasks![0].runs!.push({ session_id: "s-newer", status: "interrupted" });
    renderBand(value);fireEvent.click(screen.getByTestId("project-row-toggle"));
    fireEvent.click(screen.getByTestId("project-retry-t-i1"));
    expect(retryProjectTask).toHaveBeenCalledWith("pf17a9fa0df44", "t-i1", true, { attemptSessionId: "s-newer", assignee: "j-script" });
    expect(runProjectTask).not.toHaveBeenCalled();
    await vi.waitFor(() => expect(screen.getByTestId("project-retry-t-i1").textContent).not.toBe("重试中…"));
    fireEvent.click(screen.getByTestId("project-open-artifact-t-i1"));
    expect(revealArtifact).toHaveBeenCalledWith("s-died", "/tmp/course/.project-artifacts/pf17a9fa0df44/t-i1-v1.md", "open");
    confirmSpy.mockRestore();
  });

  it.each([undefined, ""])("接手人未知时不发确认：%s", async assignee => {
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    vi.mocked(retryProjectTask).mockClear();
    const value = structuredClone(INTERRUPTED);value.projects[0].interrupted_tasks![0].assignee = assignee;
    renderBand(value);fireEvent.click(screen.getByTestId("project-row-toggle"));
    const button = screen.getByTestId("project-retry-t-i1");
    expect((button as HTMLButtonElement).disabled).toBe(true);fireEvent.click(button);
    expect(confirmSpy).not.toHaveBeenCalled();expect(retryProjectTask).not.toHaveBeenCalled();
    confirmSpy.mockRestore();
  });

  it("重试：处理中防重复点击——在飞的请求只发一次", async () => {
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    let resolve!: (v: unknown) => void;
    vi.mocked(retryProjectTask).mockClear();
    vi.mocked(retryProjectTask).mockReturnValueOnce(new Promise((r) => { resolve = r; }) as any);
    renderBand(INTERRUPTED);
    fireEvent.click(screen.getByTestId("project-row-toggle"));
    const btn = screen.getByTestId("project-retry-t-i1");
    fireEvent.click(btn);
    // 第一次点击后按钮进入「重试中…」并禁用；再点也无效。
    fireEvent.click(btn);
    expect(retryProjectTask).toHaveBeenCalledTimes(1);
    expect((btn as HTMLButtonElement).disabled).toBe(true);
    expect(btn.textContent).toBe("重试中…");
    resolve({ ok: true, run_once: false });
    await vi.waitFor(() => expect(btn.textContent).not.toBe("重试中…"));
    confirmSpy.mockRestore();
  });

  it("重试：后端拒绝诚实显示，原中断状态与产物保留，不洗绿", async () => {
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    vi.mocked(retryProjectTask).mockRejectedValueOnce(new Error("只有已中断的任务可以确认重新执行"));
    renderBand(INTERRUPTED);
    fireEvent.click(screen.getByTestId("project-row-toggle"));
    fireEvent.click(screen.getByTestId("project-retry-t-i1"));
    await vi.waitFor(() => expect(screen.getByTestId("project-retry-error-t-i1")).toBeTruthy());
    expect(screen.getByTestId("project-retry-error-t-i1").textContent).toContain("只有已中断的任务可以确认重新执行");
    // 中断状态与产物还在（失败不回写、不假装完成）。
    expect(screen.getByTestId("project-interrupted-task")).toBeTruthy();
    expect(screen.getByTestId("project-interrupted-reason").textContent).toContain("执行进程已退出");
    expect(screen.getByTestId("project-interrupted-artifact").textContent).toContain("t-i1-v1.md");
    confirmSpy.mockRestore();
  });

  it("重试：网络错误如实显示，不吞", async () => {
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    vi.mocked(retryProjectTask).mockRejectedValueOnce(new Error("fetch failed"));
    renderBand(INTERRUPTED);
    fireEvent.click(screen.getByTestId("project-row-toggle"));
    fireEvent.click(screen.getByTestId("project-retry-t-i1"));
    await vi.waitFor(() => expect(screen.getByTestId("project-retry-error-t-i1")).toBeTruthy());
    expect(screen.getByTestId("project-retry-error-t-i1").textContent).toContain("fetch failed");
    confirmSpy.mockRestore();
  });

  it("重试：归档项目不提供重试入口（后端也会拒绝，界面不绕过）", () => {
    const archived: ProjectOverview = {
      ...PAYLOAD,
      projects: [
        {
          ...PAYLOAD.projects[1],
          interrupted_tasks: [interruptedTask({ id: "t-old" })],
          tasks: { interrupted: 1, queued: 0, running: 0, reported: 0, accepted: 0, rejected: 0 },
          needs_you: [{ kind: "task-interrupted", id: "t-old", text: "「旧任务」执行中断" }],
        },
      ],
    };
    renderBand(archived);
    fireEvent.click(screen.getByTestId("projects-include-archived"));
    const row = screen.getAllByTestId("project-row").find((r) => r.getAttribute("data-project-id") === "pf17a9fa0df45")!;
    fireEvent.click(within(row).getByTestId("project-row-toggle"));
    expect(within(row).getByTestId("project-interrupted-task")).toBeTruthy();
    expect(within(row).queryByTestId("project-retry-t-old")).toBeNull();
  });

  it("重试：刷新/切项目不串对象——错误只出现在属于它的项目/任务上", async () => {
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    // 两个活动项目都有同 id 的中断任务 t-i1：一个失败、另一个不能跟着显示错误。
    vi.mocked(retryProjectTask).mockRejectedValueOnce(new Error("项目 A 拒绝"));
    renderBand({
      ...PAYLOAD,
      needs_you_total: 2,
      projects: [
        { ...INTERRUPTED.projects[0] },
        {
          ...PAYLOAD.projects[0],
          id: "pf-other",
          title: "另一个项目",
          queued_tasks: [],
          tasks: { interrupted: 1, queued: 0, running: 0, reported: 0, accepted: 0, rejected: 0 },
          interrupted_tasks: [interruptedTask({ id: "t-i1", runs: [] })],
          needs_you: [{ kind: "task-interrupted", id: "t-i1", text: "「第 1 讲讲稿」执行中断" }],
        },
      ],
    });
    // 展开两个项目
    const rows = screen.getAllByTestId("project-row");
    for (const r of rows) fireEvent.click(within(r).getByTestId("project-row-toggle"));
    const rowA = screen.getAllByTestId("project-row").find((r) => r.getAttribute("data-project-id") === "pf17a9fa0df44")!;
    // 点第一个（A）——B 也有同 id 的按钮，用行内查找避免串对象
    fireEvent.click(within(rowA).getByTestId("project-retry-t-i1"));
    await vi.waitFor(() => expect(screen.getByTestId("project-retry-error-t-i1")).toBeTruthy());
    const blocks = screen.getAllByTestId("project-interrupted-task");
    const withError = blocks.find((b) => b.querySelector("[role=alert]"));
    expect(withError?.getAttribute("data-project-id")).toBe("pf17a9fa0df44");
    const other = blocks.find((b) => b.getAttribute("data-project-id") === "pf-other")!;
    expect(within(other).queryByTestId("project-retry-error-t-i1")).toBeNull();
    confirmSpy.mockRestore();
  });

  it("重试成功恢复后：任务回到排队，中断块消失、执行按钮出现", () => {
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    // 服务端恢复后重取（同一份 derivation）：interrupted_tasks 清空，queued_tasks 出现。
    const recovered: ProjectOverview = {
      ...INTERRUPTED,
      projects: [
        {
          ...INTERRUPTED.projects[0],
          interrupted_tasks: [],
          needs_you: [],
          queued_tasks: [{ id: "t-i1", title: "第 1 讲讲稿", assignee: "j-script", role_id: "script" }],
          tasks: { queued: 1, running: 0, interrupted: 0, reported: 1, accepted: 1, rejected: 0 },
        },
        PAYLOAD.projects[1],
      ],
    };
    renderBand(recovered);
    fireEvent.click(screen.getByTestId("project-row-toggle"));
    expect(screen.queryByTestId("project-interrupted-task")).toBeNull();
    expect(screen.getByTestId("project-run-next-pf17a9fa0df44")).toBeTruthy();
    confirmSpy.mockRestore();
  });

  it("查看保留产物：复用既有入口——打开调用 revealArtifact(会话, 精确路径, open)，并标注来源尝试", async () => {
    vi.mocked(revealArtifact).mockClear();
    renderBand(INTERRUPTED);
    fireEvent.click(screen.getByTestId("project-row-toggle"));
    // 产物行带精确路径提示（title）与来源尝试号
    const artifactLine = screen.getByTestId("project-interrupted-artifact");
    expect(artifactLine.getAttribute("title")).toBe("/tmp/course/.project-artifacts/pf17a9fa0df44/t-i1-v1.md");
    expect(artifactLine.textContent).toContain("t-i1-v1.md");
    expect(artifactLine.textContent).toContain("来自第 1 次尝试");
    fireEvent.click(screen.getByTestId("project-open-artifact-t-i1"));
    expect(revealArtifact).toHaveBeenCalledTimes(1);
    expect(revealArtifact).toHaveBeenCalledWith(
      "s-died",
      "/tmp/course/.project-artifacts/pf17a9fa0df44/t-i1-v1.md",
      "open",
    );
  });

  it("查看保留产物：真实接口形态——后端 HTTP200 + {ok:false,error} 业务拒绝也要显示原因（前次 mockRejected 是理想化错误模型）", async () => {
    vi.mocked(revealArtifact).mockResolvedValueOnce({
      ok: false,
      error: "This isn't in the conversation's folder anymore — it may have been moved or deleted.",
    });
    vi.mocked(retryProjectTask).mockClear();
    renderBand(INTERRUPTED);
    fireEvent.click(screen.getByTestId("project-row-toggle"));
    fireEvent.click(screen.getByTestId("project-open-artifact-t-i1"));
    await vi.waitFor(() => expect(screen.getByTestId("project-open-artifact-error-t-i1")).toBeTruthy());
    expect(screen.getByTestId("project-open-artifact-error-t-i1").textContent).toContain(
      "This isn't in the conversation's folder anymore",
    );
    // 业务拒绝只影响打开动作：不触发 retry，产物与中断状态原样保留。
    expect(retryProjectTask).not.toHaveBeenCalled();
    expect(screen.getByTestId("project-interrupted-artifact").textContent).toContain("t-i1-v1.md");
  });

  it("查看保留产物：断网/异常仍如实显示（异常路径保留）", async () => {
    vi.mocked(revealArtifact).mockRejectedValueOnce(new Error("fetch failed"));
    renderBand(INTERRUPTED);
    fireEvent.click(screen.getByTestId("project-row-toggle"));
    fireEvent.click(screen.getByTestId("project-open-artifact-t-i1"));
    await vi.waitFor(() => expect(screen.getByTestId("project-open-artifact-error-t-i1")).toBeTruthy());
    expect(screen.getByTestId("project-open-artifact-error-t-i1").textContent).toContain("fetch failed");
    // 产物行还在（打开失败不隐藏已保留文件）。
    expect(screen.getByTestId("project-interrupted-artifact").textContent).toContain("t-i1-v1.md");
  });

  it("查看保留产物：这次尝试没有登记产物的中断任务不出现打开按钮", () => {
    const noArtifact: ProjectOverview = {
      ...INTERRUPTED,
      projects: [
        {
          ...INTERRUPTED.projects[0],
          interrupted_tasks: [
            { id: "t-i1", title: "第 1 讲讲稿", assignee: "j-script", role_id: "script", status: "interrupted", runs: [{ session_id: "s-x", status: "interrupted", reason: "没写完就崩了" }] },
          ],
        },
        PAYLOAD.projects[1],
      ],
    };
    renderBand(noArtifact);
    fireEvent.click(screen.getByTestId("project-row-toggle"));
    expect(screen.queryByTestId("project-open-artifact-t-i1")).toBeNull();
    expect(screen.getByTestId("project-interrupted-artifact").textContent).toContain("没有保留产物文件");
  });
});


it("opens feedback for the clicked project and returns focus to its entry on Escape", async () => {
  renderBand();
  fireEvent.click(screen.getByTestId("project-row-toggle"));
  const entry = screen.getByTestId("project-feedback-pf17a9fa0df44");
  fireEvent.click(entry);
  await screen.findByText("这个项目还没有待处理意见。");
  expect(screen.getByRole("dialog", { name: "作品意见 · 课程体系：六讲" })).toBeTruthy();
  fireEvent.keyDown(window, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(entry);
});
