// **W25 可见形状（Owner 16:3x 已批 · 2026-09-27 第 69 回合）**：两处状态徽标 ＋ hover `⋮`／
// 右键的**同一个菜单** ＋ 「立即停」**二次确认**。
//
// 四条机器可判断言（派单 §② 第 3 条）：
//   ① **不新增常显按钮**——`⋮` 只在 hover／右键时出现；行内原本的常显动作**一个不多**（本文件逐个数）；
//   ② **暂停不得被读成崩溃**（逐字：徽标＝`projects.statePaused`「已暂停」；**没有** `role="alert"`）；
//   ③ **暂停不得被读成归档**（逐字：「已暂停」≠「已归档」，两个徽标互斥）；
//   ④ **「立即停」有二次确认**（第一下**不发请求**，第二下才发）。
//
// **零界面视觉结论**：这里只给结构／词条／请求的机器读数——"看起来对不对"归开窗那条线。

import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { initI18n } from "../i18n";
import { ProjectsBand } from "./ProjectsRail";
import { deriveRailView } from "../projectView";
import type { ProjectOverview, ProjectRow } from "../api";
import {
  pauseProject, pauseProjectMember, resumeProject, resumeProjectMember, stopProjectTask,
} from "../api";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    getProjectFeedback: vi.fn(async (id: string) => ({ ok: true, project_id: id, pending: [] })),
    runProjectTask: vi.fn(async () => ({ ok: true, run_once: true })),
    retryProjectTask: vi.fn(async () => ({ ok: true, run_once: false })),
    revealArtifact: vi.fn(async () => ({ ok: true })),
    pauseProject: vi.fn(async () => ({ ok: true, status: "paused" })),
    resumeProject: vi.fn(async () => ({ ok: true, status: "active" })),
    pauseProjectMember: vi.fn(async () => ({ ok: true, status: "paused" })),
    resumeProjectMember: vi.fn(async () => ({ ok: true, status: "active" })),
    stopProjectTask: vi.fn(async () => ({ ok: true, status: "interrupting" })),
  };
});

initI18n();
afterEach(() => { cleanup(); vi.clearAllMocks(); });

const member = (over: Partial<ProjectRow["members"][number]> = {}) => ({
  id: "m-a", name: "讲稿员", tenure: "project", role: "script", role_title: "讲稿",
  domain: "课程讲稿", resident_ref: "", kind: "specialist", icon: "", archived: false,
  status: "active", reports_to: "", progress: { done: 0, total: 0 }, artifacts: 0, ...over,
});

const project = (over: Partial<ProjectRow> = {}): ProjectRow => ({
  id: "p-w25", title: "课程体系：六讲", goal: "设计课程体系", status: "active", scope: "project",
  workspace: "/tmp/course", coordinator_agent_id: "m-coord", coordinator_may_add_members: true,
  created_at: 1, updated_at: 2, archived_at: null,
  members: [member({ id: "m-coord", name: "负责人", role: "coordinator", role_title: "项目负责人" })],
  archived_members: [],
  tasks: { queued: 0, running: 0, reported: 0, accepted: 0, rejected: 0 },
  queued_tasks: [],
  artifacts: 0, needs_you: [],
  ...over,
});

const overviewOf = (rows: ProjectRow[]): ProjectOverview => ({
  ok: true, readonly: true, include_archived: true, team_key: "domain", needs_you_total: 0,
  projects: rows, residents: [], team: [] as never,
} as ProjectOverview);

const show = (rows: ProjectRow[], { details = false }: { details?: boolean } = {}) => {
  const onRefresh = vi.fn();
  render(<ProjectsBand state="ready" view={deriveRailView(overviewOf(rows))}
                       onRefresh={onRefresh} details={details} />);
  return { onRefresh };
};

/** 展开项目（成员行只在展开后出现——这就是左栏的既有行为，不另开一态）。 */
const expandProject = () => fireEvent.click(screen.getByTestId("project-row-toggle"));

/** **① 不新增常显按钮**的机器读数：行里**不在 hover 容器内**的按钮数（`span.hidden` 就是那颗 `⋮` 的容器）。 */
const alwaysVisibleButtons = (testId: string) => {
  const row = screen.getByTestId(testId);
  return [...row.querySelectorAll("button")].filter((b) => !b.closest("span.hidden"));
};

describe("W25 项目级：徽标 ＋ ⋮／右键同一个菜单 ＋ 立即停二次确认", () => {
  it("① 不新增常显按钮：`⋮` 只在 hover 容器里；菜单关着时三件事在 DOM 里都不存在", () => {
    show([project({ id: "p-a", queued_tasks: [{ id: "t-1", title: "第 1 讲讲稿", assignee: "m-coord", role_id: "script" }] })]);
    // 常显动作＝原来那两个（展开钮 ＋「执行」）；那颗 ⋮ **不算常显**（在 `span.hidden` 里）。
    const visible = alwaysVisibleButtons("project-row");
    const testIds = visible.map((b) => b.getAttribute("data-testid"));
    expect(testIds).toContain("project-row-toggle");
    expect(testIds).toContain("project-run-next-p-a");
    expect(testIds.some((id) => (id || "").includes("project-menu"))).toBe(false);
    // 菜单没开 ⇒ 暂停/恢复/立即停三件事都不在屏上（不预渲染假按钮）。
    expect(screen.queryByTestId("project-menu-panel-p-a")).toBeNull();
    expect(screen.queryByTestId("project-pause-p-a")).toBeNull();
    expect(screen.queryByTestId("project-stop-p-a")).toBeNull();
  });

  it("⋮ 打开的菜单里就是那两件事；**右键打开的是同一个菜单**（同一份状态、只有一份）", () => {
    show([project()]);
    fireEvent.click(screen.getByTestId("project-menu-p-w25"));
    expect(screen.getAllByTestId(/^project-menu-panel-/)).toHaveLength(1);
    expect(screen.getByTestId("project-pause-p-w25").textContent).toContain("暂停项目");

    fireEvent.click(screen.getByTestId("project-menu-p-w25"));           // 再点那颗 ⋮ ⇒ 关掉
    expect(screen.queryByTestId("project-menu-panel-p-w25")).toBeNull();
    fireEvent.contextMenu(screen.getByTestId("project-row"));            // 右键 ＝ 同一个菜单
    expect(screen.getAllByTestId(/^project-menu-panel-/)).toHaveLength(1);
  });

  it("暂停／恢复走后端那两条路由，并且**成功后重读这一屏**（拒绝也重读）", async () => {
    const { onRefresh } = show([project()]);
    fireEvent.click(screen.getByTestId("project-menu-p-w25"));
    fireEvent.click(screen.getByTestId("project-pause-p-w25"));
    await waitFor(() => expect(vi.mocked(pauseProject)).toHaveBeenCalledWith("p-w25"));
    await waitFor(() => expect(onRefresh).toHaveBeenCalled());

    cleanup();
    show([project({ status: "paused" })]);
    fireEvent.click(screen.getByTestId("project-menu-p-w25"));
    expect(screen.getByTestId("project-pause-p-w25").textContent).toContain("恢复项目");
    fireEvent.click(screen.getByTestId("project-pause-p-w25"));
    await waitFor(() => expect(vi.mocked(resumeProject)).toHaveBeenCalledWith("p-w25"));
  });

  it("② 暂停不得被读成崩溃：徽标写「已暂停」，**屏上没有任何报错**", () => {
    show([project({ status: "paused", paused_by: "user", paused_at: 1, paused_reason: "先开会" })]);
    expect(screen.getByTestId("project-paused-badge").textContent).toBe("已暂停");
    expect(screen.queryByRole("alert")).toBeNull();                      // 没有错误态
    expect(screen.getByTestId("project-row").textContent).not.toContain("失败");
    // **暂停的项目仍在列表里**（第 68 件那条：否则按下暂停它就从屏上消失）。
    expect(screen.getByTestId("project-row")).toBeTruthy();
  });

  it("③ 暂停不得被读成归档：两个徽标互斥、两个词不同", () => {
    show([project({ status: "paused" })]);
    expect(screen.getByTestId("project-paused-badge").textContent).toBe("已暂停");
    expect(screen.queryByTestId("project-archived-tag")).toBeNull();
    cleanup();
    show([project({ status: "archived" })]);
    fireEvent.click(screen.getByTestId("projects-include-archived"));   // 归档默认隐藏（既有行为）
    expect(screen.getByTestId("project-archived-tag").textContent).toBe("已归档");
    expect(screen.queryByTestId("project-paused-badge")).toBeNull();
  });

  it("④ 立即停有二次确认：第一下**不发请求**，第二下才发", async () => {
    show([project({ tasks: { queued: 0, running: 1, reported: 0, accepted: 0, rejected: 0 } })]);
    fireEvent.click(screen.getByTestId("project-menu-p-w25"));
    fireEvent.click(screen.getByTestId("project-stop-p-w25"));
    expect(vi.mocked(stopProjectTask)).not.toHaveBeenCalled();           // **没有**"点一下就停"
    expect(screen.queryByTestId("project-stop-p-w25")).toBeNull();
    const confirm = screen.getByTestId("project-stop-confirm-p-w25");    // 二次确认那颗出现了
    expect(confirm.textContent).toContain("立即停");
    fireEvent.click(confirm);
    await waitFor(() => expect(vi.mocked(stopProjectTask)).toHaveBeenCalledWith("p-w25"));
  });

  it("立即停**没在跑就不给这个入口**（那是后端也会拒绝的形状，界面不主动制造）", () => {
    show([project()]);
    fireEvent.click(screen.getByTestId("project-menu-p-w25"));
    expect(screen.queryByTestId("project-stop-p-w25")).toBeNull();
    expect(screen.getByTestId("project-pause-p-w25")).toBeTruthy();
  });

  it("后端拒绝 ⇒ **原样显示后端那句人话**（机器码不上屏）", async () => {
    vi.mocked(stopProjectTask).mockResolvedValueOnce({
      ok: false, code: "project_not_running", error: "这个项目现在没有在跑的活，不用停",
    });
    show([project({ tasks: { queued: 0, running: 1, reported: 0, accepted: 0, rejected: 0 } })]);
    fireEvent.click(screen.getByTestId("project-menu-p-w25"));
    fireEvent.click(screen.getByTestId("project-stop-p-w25"));
    fireEvent.click(screen.getByTestId("project-stop-confirm-p-w25"));
    await waitFor(() => expect(screen.getByTestId("project-state-error").textContent)
      .toBe("这个项目现在没有在跑的活，不用停"));
    expect(screen.getByTestId("project-state-error").textContent).not.toContain("project_not_running");
  });
});

describe("W25 员工级：徽标 ＋ ⋮／右键同一个菜单", () => {
  const withMembers = (status: string) => project({
    members: [
      member({ id: "m-coord", name: "负责人", role: "coordinator", role_title: "项目负责人" }),
      member({ id: "m-a", name: "讲稿员", status }),
      member({ id: "m-b", name: "设计", role: "design", role_title: "平面设计" }),
    ],
  });

  it("②③ 员工行暂停 ⇒ 「已暂停」徽标；**不再落进「在岗」那一支**；归档词不出现", () => {
    show([withMembers("paused")]);
    expandProject();
    const rows = screen.getAllByTestId("project-member-row");
    const pausedRow = rows.find((r) => r.getAttribute("data-member-id") === "m-a")!;
    expect(pausedRow.querySelector('[data-testid="project-member-paused-badge"]')?.textContent).toBe("已暂停");
    expect(pausedRow.querySelector('[data-testid="project-member-status"]')).toBeNull();
    expect(pausedRow.textContent).not.toContain("已归档");
    // 同一行里的**别人**照旧（暂停只影响那个人）。
    const other = rows.find((r) => r.getAttribute("data-member-id") === "m-b")!;
    expect(other.querySelector('[data-testid="project-member-paused-badge"]')).toBeNull();
    expect(other.querySelector('[data-testid="project-member-status"]')?.textContent).toBe("在岗");
  });

  it("员工行的 ⋮ 里有「恢复这个人」；暂停的那个人给的是恢复、别人给的是暂停", async () => {
    show([withMembers("paused")]);
    expandProject();
    fireEvent.click(screen.getByTestId("project-member-menu-m-a"));
    expect(screen.getByTestId("project-member-pause-m-a").textContent).toContain("恢复这个人");
    fireEvent.click(screen.getByTestId("project-member-pause-m-a"));
    await waitFor(() => expect(vi.mocked(resumeProjectMember)).toHaveBeenCalledWith("p-w25", "m-a"));

    cleanup();
    show([withMembers("active")]);
    expandProject();
    fireEvent.click(screen.getByTestId("project-member-menu-m-b"));
    fireEvent.click(screen.getByTestId("project-member-pause-m-b"));
    await waitFor(() => expect(vi.mocked(pauseProjectMember)).toHaveBeenCalledWith("p-w25", "m-b"));
  });

  it("成员行也是**右键 ＝ 同一个菜单**（同一份状态、只有一份）", () => {
    show([withMembers("active")]);
    expandProject();
    const row = screen.getAllByTestId("project-member-row")
      .find((r) => r.getAttribute("data-member-id") === "m-a")!;
    fireEvent.contextMenu(row);
    expect(screen.getAllByTestId(/^project-member-menu-panel-/)).toHaveLength(1);
    expect(screen.getByTestId("project-member-menu-panel-m-a")).toBeTruthy();
  });
});
